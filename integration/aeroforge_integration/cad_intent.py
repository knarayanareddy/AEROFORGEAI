"""Deterministic natural-language parser for typed CAD requests.

This module never calls an LLM, never executes generated code, and never
invokes a shell. It recognises a small, documented grammar for the three
supported CAD templates and fails closed on unsupported, ambiguous, or unsafe
prompts. ``cad_contract.validate_cad_request`` performs the final schema and
range validation after parsing.

Metric thread tokens (for example ``M10 holes``) are clearance holes only.
The parser uses the documented ISO 273 medium clearance-hole table below and
records that assumption in ``defaults``. Tapped or threaded holes are not
supported and are rejected.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from typing import Any

SCHEMA = "aeroforge.cad-intent.v1"
MAX_PROMPT_CHARS = 1000

_UNIT_FACTORS = {
    "mm": 0.001,
    "millimeter": 0.001,
    "millimeters": 0.001,
    "millimetre": 0.001,
    "millimetres": 0.001,
    "cm": 0.01,
    "centimeter": 0.01,
    "centimeters": 0.01,
    "centimetre": 0.01,
    "centimetres": 0.01,
    "m": 1.0,
    "meter": 1.0,
    "meters": 1.0,
    "metre": 1.0,
    "metres": 1.0,
}

_NUM = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_NUM_GROUP = rf"(?P<value>{_NUM})"
_UNIT_GROUP = r"(?P<unit>[a-zA-Z]+)"
_ANGLE_UNIT_GROUP = r"(?P<unit>°|deg(?:ree)?s?)"

_DISALLOWED_PATTERNS = (
    r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?",
    r"\brm\s+-rf\b",
    r"\bsubprocess\b",
    r"\bos\.system\b",
    r"__import__",
    r"\beval\s*\(",
    r"\bexec\s*\(",
    r"\bsystem\s*\(",
    r"`",
    r"\$\(",
    r"\b(?:curl|wget|powershell)\b",
    r"\bfile://",
    r"\.\.[/\\]",
    r"(?:^|\s)/(?:etc|proc|home|root|tmp|var|usr)/",
    r"\b[a-zA-Z]:\\",
)
_NONFINITE_PATTERN = r"\b(?:nan|inf|infinity)\b"
_WEDGE_UNSUPPORTED_ANGLE_UNIT = re.compile(
    rf"(?<![A-Za-z0-9.]){_NUM}\s*(?:%|rad(?:ian)?s?\b|grad(?:ian)?s?\b|gon\b)",
    re.IGNORECASE,
)

_WEDGE_FIELD_PATTERNS = (
    rf"\b(?:theta(?:_deg)?|ramp\s+angle|wedge\s+angle|angle)\s*(?:=|:|is|of)?\s*"
    rf"{_NUM_GROUP}\s*{_ANGLE_UNIT_GROUP}(?![a-zA-Z])",
    rf"{_NUM_GROUP}\s*{_ANGLE_UNIT_GROUP}(?![a-zA-Z])\s*(?:ramp|wedge|angle)\b",
    rf"{_NUM_GROUP}\s*{_ANGLE_UNIT_GROUP}(?![a-zA-Z])",
)
_BARE_WEDGE_ANGLE = re.compile(
    rf"\b(?:theta(?:_deg)?|ramp\s+angle|wedge\s+angle|angle)\s*(?:=|:|is|of)?\s*"
    rf"(?:{_NUM})(?![\d.])(?!\s*(?:°|deg(?:ree)?s?)(?![a-zA-Z]))",
    re.IGNORECASE,
)
_WEDGE_WORD = re.compile(r"\bwedge\b", re.IGNORECASE)
_BRACKET_WORD = re.compile(r"\b(?:mounting\s+)?bracket\b", re.IGNORECASE)
_FLANGE_WORD = re.compile(r"\bflange\b", re.IGNORECASE)
_WEDGE_BRACKET_PARAMETER = re.compile(
    r"\b(?:bracket|hole|holes|inset|thickness|thick|width|wide|length|long|"
    r"corner\s+radius|fillet)\b",
    re.IGNORECASE,
)
_BRACKET_WEDGE_PARAMETER = re.compile(r"\b(?:wedge|ramp|theta)\b", re.IGNORECASE)
_FLANGE_NON_FLANGE_PARAMETER = re.compile(
    r"\b(?:wedge|ramp|theta|bracket|length|width|long|wide|inset|"
    r"corner\s+radius|fillet)\b",
    re.IGNORECASE,
)

_DIMENSION_SEPARATOR = r"(?:[x×]|\bby\b)"
_POSITIONAL_DIMENSIONS = re.compile(
    rf"(?<![a-zA-Z0-9])(?P<v1>{_NUM})\s*(?P<u1>[a-zA-Z]+)\s*{_DIMENSION_SEPARATOR}\s*"
    rf"(?P<v2>{_NUM})\s*(?P<u2>[a-zA-Z]+)\s*{_DIMENSION_SEPARATOR}\s*"
    rf"(?P<v3>{_NUM})\s*(?P<u3>[a-zA-Z]+)\b",
    re.IGNORECASE,
)
_POSITIONAL_DIMENSIONS_SHARED_UNIT = re.compile(
    rf"(?<![a-zA-Z0-9])(?P<v1>{_NUM})\s*{_DIMENSION_SEPARATOR}\s*"
    rf"(?P<v2>{_NUM})\s*{_DIMENSION_SEPARATOR}\s*"
    rf"(?P<v3>{_NUM})\s*(?P<unit>[a-zA-Z]+)\b",
    re.IGNORECASE,
)


def _bracket_field_patterns(field: str) -> tuple[str, ...]:
    labels = {
        "length_m": r"(?:length|l)",
        "width_m": r"(?:width|w)",
        "thickness_m": r"(?:thickness|thick|t)",
        "hole_diameter_m": r"(?:hole\s+diameter|hole\s+size|holes?|d)",
        "hole_inset_m": r"(?:hole\s+inset|inset|edge\s+distance|margin)",
        "corner_radius_m": r"(?:corner\s+radius|fillet\s+radius|fillet|radius|corner\s+r)",
    }
    suffixes = {
        "length_m": r"(?:long|in\s+length|length)",
        "width_m": r"(?:wide|in\s+width|width)",
        "thickness_m": r"(?:thick|thickness)",
        "hole_diameter_m": r"(?:(?:hole\s+)?diameter(?:\s+holes?)?|holes?)",
        "hole_inset_m": r"(?:inset|from\s+(?:the\s+)?edge|edge\s+distance)",
        "corner_radius_m": r"(?:corner\s+radius|fillet(?:\s+radius)?|radius)",
    }
    patterns = [
        rf"\b{labels[field]}\s*(?:=|:|is|of)?\s*{_NUM_GROUP}\s*{_UNIT_GROUP}\b",
        rf"(?<![A-Za-z0-9.]){_NUM_GROUP}\s*{_UNIT_GROUP}\s+{suffixes[field]}\b(?!\s*(?:=|:))",
    ]
    if field == "hole_diameter_m":
        patterns.append(
            rf"(?<![A-Za-z0-9.]){_NUM_GROUP}\s*{_UNIT_GROUP}\s+(?:hole\s+)?diameter(?:\s+holes?)?\b(?!\s*(?:=|:))"
        )
    return tuple(patterns)


_BRACKET_FIELDS = (
    "length_m",
    "width_m",
    "thickness_m",
    "hole_diameter_m",
    "hole_inset_m",
    "corner_radius_m",
)
_BRACKET_PATTERNS = {
    field: _bracket_field_patterns(field) for field in _BRACKET_FIELDS
}
_BRACKET_DEFAULTS = {
    "hole_diameter_m": (0.008, "default 8 mm mounting hole diameter for a mounting bracket prompt with no hole size"),
    "hole_inset_m": (0.012, "default 12 mm hole inset for a mounting bracket prompt with no inset"),
    "corner_radius_m": (0.004, "default 4 mm corner radius for a mounting bracket prompt with no corner radius"),
}


def _flange_field_patterns(field: str) -> tuple[str, ...]:
    labels = {
        "outer_diameter_m": r"(?:outer\s+diameter|outside\s+diameter|flange\s+diameter|outer\s+dia|od)",
        "thickness_m": r"(?:thickness|thick|t)",
        "bore_diameter_m": r"(?:center\s+bore(?:\s+diameter)?|centre\s+bore(?:\s+diameter)?|bore(?:\s+diameter)?|bore\s+dia)",
        "bolt_circle_diameter_m": r"(?:bolt\s+circle(?:\s+diameter)?|bolt\s+circle\s+dia|pcd|bcd)",
        "bolt_hole_diameter_m": r"(?:bolt\s+hole\s+diameter|bolt\s+holes?\s+diameter|bolt\s+hole\s+dia|bolt\s+holes?|hole\s+diameter)",
    }
    suffixes = {
        "outer_diameter_m": r"(?:outer\s+diameter|outside\s+diameter|flange\s+diameter|diameter|od)",
        "thickness_m": r"(?:thick|thickness)",
        "bore_diameter_m": r"(?:center\s+bore|centre\s+bore|bore)",
        "bolt_circle_diameter_m": r"(?:bolt\s+circle(?:\s+diameter)?|pcd)",
        "bolt_hole_diameter_m": r"(?:bolt\s+hole(?:\s+diameter)?|bolt\s+holes?)",
    }
    patterns = [
        rf"\b{labels[field]}\s*(?:=|:|is|of)?\s*{_NUM_GROUP}\s*{_UNIT_GROUP}\b",
        rf"(?<![A-Za-z0-9.]){_NUM_GROUP}\s*{_UNIT_GROUP}\s+{suffixes[field]}\b(?!\s*(?:=|:))",
    ]
    if field == "outer_diameter_m":
        patterns.append(
            rf"(?<![A-Za-z0-9.]){_NUM_GROUP}\s*{_UNIT_GROUP}\s+(?:od|o\.d\.?)(?![\w])"
        )
    return tuple(patterns)


_FLANGE_FIELDS = (
    "outer_diameter_m",
    "thickness_m",
    "bore_diameter_m",
    "bolt_circle_diameter_m",
    "bolt_hole_diameter_m",
)
_FLANGE_PATTERNS = {
    field: _flange_field_patterns(field) for field in _FLANGE_FIELDS
}
_FLANGE_COUNT_PATTERNS = (
    rf"\b(?:bolt\s+hole\s+count|number\s+of\s+bolt\s+holes?|hole\s+count|bolt\s+holes?)\s*(?:=|:|is|of)?\s*(?P<value>\d+(?:\.\d+)?)(?![\d.])(?!\s*(?:mm|cm|m|millimet(?:er|re)s?|inch(?:es)?|in)\b)",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*(?:x\s+)?(?:bolt\s+holes?|holes?\s+(?:on|around)\s+(?:the\s+)?bolt\s+circle)\b",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*[x×]\s*(?:M?\d+(?:\.\d+)?\s*(?:(?:mm|cm|m|inch(?:es)?|in)\s*)?)?bolt\s+holes?\b",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*(?:x\s*)?[Mm]\s*\d+(?:\.\d+)?\s*(?:clearance\s+|mounting\s+|corner\s+|bolt\s+)*holes?\b",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*(?:x\s*)?(?:clearance\s+|mounting\s+|corner\s+|bolt\s+)*holes?\s*(?:[Mm]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:mm|cm|m)\b)",
)
_FLANGE_PROPORTIONAL_DEFAULTS = (
    ("bore_diameter_m", 0.4, "bore diameter"),
    ("bolt_circle_diameter_m", 0.75, "bolt circle diameter"),
    ("bolt_hole_diameter_m", 0.08, "bolt hole diameter"),
)
# ISO 273 medium clearance-hole diameters in millimetres. Tapped holes are
# intentionally not supported by this parser.
_METRIC_CLEARANCE_MM = {
    2.0: 2.4,
    2.5: 2.9,
    3.0: 3.4,
    4.0: 4.5,
    5.0: 5.5,
    6.0: 6.6,
    8.0: 9.0,
    10.0: 11.0,
    12.0: 13.5,
    16.0: 17.5,
    20.0: 22.0,
}
_METRIC_THREAD_PATTERN = re.compile(
    r"\b[Mm]\s*(?P<size>\d+(?:\.\d+)?)(?![\d.])"
)
_BRACKET_COUNT_PATTERNS = (
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*(?:x\s*)?[Mm]\s*\d+(?:\.\d+)?\s*(?:clearance\s+|mounting\s+|corner\s+|bolt\s+)*holes?\b",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*[x×]\s*(?:[Mm]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:mm|cm|m)\b)\s*(?:clearance\s+|mounting\s+|corner\s+|bolt\s+)*holes?\b",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*(?:x\s*)?(?:clearance\s+|mounting\s+|corner\s+|bolt\s+)*holes?\s*(?:[Mm]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:mm|cm|m)\b)",
    r"(?<![A-Za-z0-9.])(?P<value>\d+(?:\.\d+)?)\s*(?:x\s*)?(?:clearance\s+|mounting\s+|corner\s+|bolt\s+)*holes?\b",
    r"\b(?:number\s+of\s+)?holes?\s*(?:=|:|is|of)?\s*(?P<value>\d+(?:\.\d+)?)\b",
)
_SUPPORTED_METRIC_SIZES = ", ".join(f"M{size:g}" for size in _METRIC_CLEARANCE_MM)
_UNSUPPORTED_PROMPT_PATTERNS = (
    (
        r"\b(?:no|without|zero|not|never|exclude|excluding|omit|omitting)\b[^,.;\n]{0,40}\b(?:bolt\s+)?holes?\b",
        "negated hole request is not supported; the parser never adds holes when holes are refused",
    ),
    (
        r"\b(?:remove|delete|update|resize|move|edit|undo|modify|change|set|erase|relocate)\b",
        "edit or removal directives are not supported; provide a complete new part prompt",
    ),
    (
        r"\bmake\s+the\s+(?:plate|part|block|holes?|bore|pocket|slot|thickness|diameter|wall)\b",
        "edit directives are not supported; provide a complete new part prompt",
    ),
    (
        r"\b[LlUuTtZz](?:[- ]?shaped|[- ]?bracket)\b",
        "unsupported shape modifier; only a rectangular mounting bracket, round flange, or wedge is supported",
    ),
    (
        r"\b(?:counter\s?bore[ds]?|counter\s?sink|countersunk|c'?sink|c'?bore[ds]?|slots?|slotted|chamfers?|chamfered|bevels?|beveled|keyways?|grooves?|pockets?|boss(?:es)?|recess(?:es)?|cutouts?)\b",
        "unsupported feature modifier; only simple holes and the fixed template shapes are supported",
    ),
    (
        r"\b(?:tap|taps|tapped|tapping|threaded|threads?)\b",
        "tapped or threaded holes are not supported; use a metric clearance hole token such as M6",
    ),
    (
        r"\b(?:stainless(?:\s+steel)?|steel|mild\s+steel|alumin(?:i)?um|alu|brass|copper|bronze|titanium|ti6al4v|inconel|monel|plastic|delrin|acetal|pom|nylon|abs|pla|petg|hdpe|ptfe|pvc|wood|oak|pine|mdf|ceramic|glass|fiberglass|rubber|foam|ss304)\b",
        "material selection is not supported in this prompt grammar; remove material tokens",
    ),
)


def _number(raw: str) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid number {raw!r}") from exc
    if not math.isfinite(value):
        raise ValueError("values must be finite")
    return value


def _length_factor(unit: str) -> float:
    factor = _UNIT_FACTORS.get(unit.lower())
    if factor is None:
        raise ValueError(f"unsupported unit {unit!r}; use mm, cm, or m")
    return factor


def _angle_value(raw: str, unit: str) -> float:
    # Every supported angle token is already degrees (deg/degree/°).
    _ = unit
    return _number(raw)


def _collect_field(
    patterns: tuple[str, ...],
    prompt: str,
    *,
    is_angle: bool = False,
    field_label: str = "",
) -> tuple[float | None, str, list[tuple[int, int]]]:
    """Return the consistent value, evidence text, and consumed source spans.

    Every pattern is scanned so a value stated with a trailing word (for
    example ``120 mm long``) still conflicts with an explicit label value
    (for example ``length 150 mm``). A lower-precedence match that overlaps a
    higher-precedence match is discarded: for example the trailing word in
    ``W=8cm thickness=6mm`` belongs to the next field label, not to width.
    Duplicate evidence for the same value is harmless and the longest match
    becomes the recorded evidence.
    """
    found: list[tuple[float, str]] = []
    accepted_spans: list[tuple[int, int]] = []
    for pattern in patterns:
        for match in re.finditer(pattern, prompt, re.IGNORECASE):
            start, end = match.span()
            if any(not (end <= left or start >= right) for left, right in accepted_spans):
                continue
            raw = match.group("value")
            unit = match.group("unit")
            value = _angle_value(raw, unit) if is_angle else _length_factor(unit) * _number(raw)
            accepted_spans.append((start, end))
            found.append((value, match.group(0).strip()))
    if not found:
        return None, "", []
    distinct = {round(value, 12) for value, _ in found}
    if len(distinct) > 1:
        values = ", ".join(f"{value:g}" for value, _ in found)
        raise ValueError(f"conflicting values for {field_label or 'parameter'}: {values}")
    # Prefer the longest matched phrase as evidence (e.g. "theta 8 deg" over "8 deg").
    evidence = max((text for _, text in found), key=len)
    return found[0][0], evidence, accepted_spans


def _reject_unsupported_prompt(prompt: str) -> None:
    for pattern, reason in _UNSUPPORTED_PROMPT_PATTERNS:
        if re.search(pattern, prompt, re.IGNORECASE):
            raise ValueError(reason)


def _validate_prompt(prompt: Any) -> str:
    if not isinstance(prompt, str):
        raise ValueError("prompt must be a string")
    text = prompt.strip()
    if not text:
        raise ValueError("prompt must not be empty")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"prompt exceeds {MAX_PROMPT_CHARS} characters")
    if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in prompt) or "\x00" in prompt:
        raise ValueError("prompt contains control characters")
    if re.search(_NONFINITE_PATTERN, prompt, re.IGNORECASE):
        raise ValueError("values must be finite")
    for pattern in _DISALLOWED_PATTERNS:
        if re.search(pattern, prompt, re.IGNORECASE):
            raise ValueError("prompt contains disallowed control text")
    _reject_unsupported_prompt(prompt)
    return prompt


def _metric_clearance_hole(size: float) -> float:
    for nominal, clearance in _METRIC_CLEARANCE_MM.items():
        if abs(size - nominal) < 1e-9:
            return clearance
    raise ValueError(
        f"unsupported metric thread size M{size:g}; supported clearance sizes: "
        f"{_SUPPORTED_METRIC_SIZES}"
    )


def _collect_metric_thread(
    prompt: str, field_label: str = "hole_diameter_m"
) -> tuple[float | None, str, list[tuple[int, int]], list[str]]:
    """Convert one consistent metric thread token to an ISO 273 clearance hole."""
    found: list[tuple[float, str, tuple[int, int], float]] = []
    for match in _METRIC_THREAD_PATTERN.finditer(prompt):
        size = _number(match.group("size"))
        clearance_mm = _metric_clearance_hole(size)
        found.append(
            (
                clearance_mm / 1000.0,
                match.group(0).strip(),
                match.span(),
                size,
            )
        )
    if not found:
        return None, "", [], []
    distinct = {round(value, 12) for value, _, _, _ in found}
    if len(distinct) > 1:
        values = ", ".join(f"M{size:g}" for _, _, _, size in found)
        raise ValueError(f"conflicting values for {field_label}: {values}")
    evidence = max((text for _, text, _, _ in found), key=len)
    spans = [span for _, _, span, _ in found]
    assumption = "; ".join(
        dict.fromkeys(
            f"metric thread M{size:g} uses {value * 1000:g} mm clearance hole "
            "from the ISO 273 medium clearance table (clearance assumed; tapped holes are not supported)"
            for value, _, _, size in found
        )
    )
    return found[0][0], evidence, spans, [assumption]


def _merge_hole_diameter(
    values: dict[str, float | None],
    evidence: dict[str, str],
    defaults: dict[str, str],
    spans: list[tuple[int, int]],
    prompt: str,
    field_label: str,
) -> None:
    """Merge a metric thread token with an explicitly stated hole diameter."""
    thread_value, thread_evidence, thread_spans, thread_assumptions = _collect_metric_thread(
        prompt, field_label
    )
    if thread_value is None:
        return
    spans.extend(thread_spans)
    existing = values.get(field_label)
    if existing is not None and round(existing, 12) != round(thread_value, 12):
        raise ValueError(
            f"conflicting values for {field_label}: {existing:g} and {thread_value:g}"
        )
    if existing is None:
        values[field_label] = thread_value
        evidence[field_label] = thread_evidence
    else:
        evidence[field_label] = max(evidence[field_label], thread_evidence, key=len)
    defaults[field_label] = thread_assumptions[0]


def _reject_unmatched_dimension_tokens(
    prompt: str,
    spans: list[tuple[int, int]],
    *,
    template_is_wedge: bool = False,
) -> None:
    """Reject leftover numeric tokens such as a bare material ``304``.

    Spans cover every dimension, count, positional group, and metric thread
    consumed by the active template parser. Any other digit is ambiguous and
    must not be silently ignored.
    """
    mask = [False] * len(prompt)
    for start, end in spans:
        for index in range(max(0, start), min(len(prompt), end)):
            mask[index] = True
    residual = "".join(" " if mask[index] else char for index, char in enumerate(prompt))
    if template_is_wedge:
        residual = re.sub(r"\b2d\b", " ", residual, flags=re.IGNORECASE)
    else:
        residual = re.sub(r"\b3d\b", " ", residual, flags=re.IGNORECASE)
    match = re.search(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", residual)
    if match is not None:
        raise ValueError(
            f"prompt contains an unmatched or unsupported number {match.group(0)!r}; "
            "use only documented dimensions"
        )


def _parse_wedge(prompt: str) -> dict[str, Any]:
    if _WEDGE_BRACKET_PARAMETER.search(prompt):
        raise ValueError("wedge prompt contains bracket-only fields; use the mounting bracket template")
    if _WEDGE_UNSUPPORTED_ANGLE_UNIT.search(prompt):
        raise ValueError("angle must be in degrees (use deg or °, not percentages or radians)")
    if _BARE_WEDGE_ANGLE.search(prompt):
        raise ValueError("angle must include degrees, deg, or °")
    theta, theta_evidence, spans = _collect_field(
        _WEDGE_FIELD_PATTERNS,
        prompt,
        is_angle=True,
        field_label="theta_deg",
    )
    defaults: dict[str, str] = {}
    evidence: dict[str, str] = {"theta_deg": theta_evidence}
    if theta is None:
        theta = 10.0
        evidence["theta_deg"] = ""
        defaults["theta_deg"] = "default 10 degree wedge ramp for a wedge prompt with no angle"
    _reject_unmatched_dimension_tokens(prompt, spans, template_is_wedge=True)
    request = {
        "schema": "aeroforge.cad-request.v1",
        "template": "wedge-2d",
        "units": "m",
        "parameters": {"theta_deg": theta},
    }
    return {
        "schema": SCHEMA,
        "prompt": prompt,
        "request": request,
        "evidence": evidence,
        "defaults": defaults,
        "rejected": [],
    }


def _collect_bracket_count(prompt: str) -> tuple[int | None, str, list[tuple[int, int]]]:
    found: list[tuple[float, str, tuple[int, int]]] = []
    for pattern in _BRACKET_COUNT_PATTERNS:
        for match in re.finditer(pattern, prompt, re.IGNORECASE):
            found.append(
                (float(match.group("value")), match.group(0).strip(), match.span())
            )
    if not found:
        return None, "", []
    for value, _, _ in found:
        if not value.is_integer():
            raise ValueError("hole count must be a whole number")
    distinct = {int(value) for value, _, _ in found}
    if len(distinct) > 1:
        values = ", ".join(str(int(value)) for value, _, _ in found)
        raise ValueError(f"conflicting values for hole count: {values}")
    evidence = max((text for _, text, _ in found), key=len)
    return int(found[0][0]), evidence, [span for _, _, span in found]


def _parse_bracket(prompt: str) -> dict[str, Any]:
    if _BRACKET_WEDGE_PARAMETER.search(prompt):
        raise ValueError("bracket prompt contains wedge-only fields; use the wedge template")
    values: dict[str, float | None] = {}
    evidence: dict[str, str] = {}
    spans: list[tuple[int, int]] = []
    defaults: dict[str, str] = {}
    for field in _BRACKET_FIELDS:
        value, matched, field_spans = _collect_field(
            _BRACKET_PATTERNS[field], prompt, field_label=field
        )
        values[field] = value
        evidence[field] = matched
        spans.extend(field_spans)
    _merge_hole_diameter(values, evidence, defaults, spans, prompt, "hole_diameter_m")

    # Positional dimensions: "bracket 12cm x 8cm x 6mm", "bracket 120 by 80 by 6 mm".
    positional = list(_POSITIONAL_DIMENSIONS.finditer(prompt))
    if positional:
        if len(positional) > 1:
            raise ValueError("multiple positional dimension groups are ambiguous")
        match = positional[0]
        spans.append(match.span())
        positional_values = (
            ("length_m", match.group("v1"), match.group("u1")),
            ("width_m", match.group("v2"), match.group("u2")),
            ("thickness_m", match.group("v3"), match.group("u3")),
        )
        positional_evidence = match.group(0).strip()
    else:
        shared = list(_POSITIONAL_DIMENSIONS_SHARED_UNIT.finditer(prompt))
        if len(shared) > 1:
            raise ValueError("multiple positional dimension groups are ambiguous")
        match = shared[0] if shared else None
        positional_values = ()
        if match is not None:
            spans.append(match.span())
            positional_values = (
                ("length_m", match.group("v1"), match.group("unit")),
                ("width_m", match.group("v2"), match.group("unit")),
                ("thickness_m", match.group("v3"), match.group("unit")),
            )
            positional_evidence = match.group(0).strip()
        else:
            positional_evidence = ""
    if positional_values:
        for field, raw, unit in positional_values:
            parsed = _length_factor(unit) * _number(raw)
            existing = values[field]
            if existing is not None and round(existing, 12) != round(parsed, 12):
                raise ValueError(f"conflicting values for {field}: {existing:g} and {parsed:g}")
            if existing is None:
                values[field] = parsed
                evidence[field] = positional_evidence
            else:
                evidence[field] = max(evidence[field], positional_evidence, key=len)

    count, count_evidence, count_spans = _collect_bracket_count(prompt)
    spans.extend(count_spans)
    _ = count_evidence
    if count is not None and count != 4:
        raise ValueError(
            f"mounting bracket template supports exactly 4 corner holes; {count} requested"
        )

    for field in ("length_m", "width_m", "thickness_m"):
        if values[field] is None:
            raise ValueError(
                f"missing required mounting bracket dimension: {field.removesuffix('_m')}"
            )

    for field, (default_value, reason) in _BRACKET_DEFAULTS.items():
        if values[field] is None:
            values[field] = default_value
            evidence[field] = ""
            defaults[field] = reason

    _reject_unmatched_dimension_tokens(prompt, spans)
    parameters = {field: float(values[field]) for field in _BRACKET_FIELDS}
    request = {
        "schema": "aeroforge.cad-request.v1",
        "template": "mounting-bracket-3d",
        "units": "m",
        "parameters": parameters,
    }
    return {
        "schema": SCHEMA,
        "prompt": prompt,
        "request": request,
        "evidence": {field: evidence[field] for field in _BRACKET_FIELDS},
        "defaults": defaults,
        "rejected": [],
    }


def _collect_flange_count(prompt: str) -> tuple[int | None, str, list[tuple[int, int]]]:
    raw_found: list[tuple[float, str, tuple[int, int]]] = []
    for pattern in _FLANGE_COUNT_PATTERNS:
        for match in re.finditer(pattern, prompt, re.IGNORECASE):
            raw_found.append(
                (float(match.group("value")), match.group(0).strip(), match.span())
            )
    if not raw_found:
        return None, "", []
    for value, _, _ in raw_found:
        if not value.is_integer():
            raise ValueError("bolt_hole_count must be a whole number")
    distinct = {int(value) for value, _, _ in raw_found}
    if len(distinct) > 1:
        values = ", ".join(str(int(value)) for value, _, _ in raw_found)
        raise ValueError(f"conflicting values for bolt_hole_count: {values}")
    evidence = max((text for _, text, _ in raw_found), key=len)
    return int(raw_found[0][0]), evidence, [span for _, _, span in raw_found]


def _parse_flange(prompt: str) -> dict[str, Any]:
    if _FLANGE_NON_FLANGE_PARAMETER.search(prompt):
        raise ValueError("flange prompt contains non-flange fields; use the matching CAD template")
    values: dict[str, float | None] = {}
    evidence: dict[str, str] = {}
    defaults: dict[str, str] = {}
    spans: list[tuple[int, int]] = []
    for field in _FLANGE_FIELDS:
        value, matched, field_spans = _collect_field(
            _FLANGE_PATTERNS[field], prompt, field_label=field
        )
        values[field] = value
        evidence[field] = matched
        spans.extend(field_spans)
    _merge_hole_diameter(
        values, evidence, defaults, spans, prompt, "bolt_hole_diameter_m"
    )
    for field in ("outer_diameter_m", "thickness_m"):
        if values[field] is None:
            raise ValueError(
                f"missing required flange dimension: {field.removesuffix('_m')}"
            )

    outer_diameter = float(values["outer_diameter_m"])
    for field, fraction, label in _FLANGE_PROPORTIONAL_DEFAULTS:
        if values[field] is None:
            computed = round(outer_diameter * fraction, 12)
            values[field] = computed
            evidence[field] = ""
            defaults[field] = (
                f"default {computed * 1000:g} mm {label} = {int(fraction * 100)}% of outer diameter "
                f"for a flange prompt with no {label}"
            )

    count, count_evidence, count_spans = _collect_flange_count(prompt)
    spans.extend(count_spans)
    if count is None:
        count = 6
        count_evidence = ""
        defaults["bolt_hole_count"] = "default 6 bolt holes for a flange prompt with no bolt hole count"
    evidence["bolt_hole_count"] = count_evidence
    _reject_unmatched_dimension_tokens(prompt, spans)

    parameters: dict[str, Any] = {
        "outer_diameter_m": float(outer_diameter),
        "thickness_m": float(values["thickness_m"]),
        "bore_diameter_m": float(values["bore_diameter_m"]),
        "bolt_circle_diameter_m": float(values["bolt_circle_diameter_m"]),
        "bolt_hole_diameter_m": float(values["bolt_hole_diameter_m"]),
        "bolt_hole_count": int(count),
    }
    request = {
        "schema": "aeroforge.cad-request.v1",
        "template": "flange-3d",
        "units": "m",
        "parameters": parameters,
    }
    return {
        "schema": SCHEMA,
        "prompt": prompt,
        "request": request,
        "evidence": {key: evidence[key] for key in (*_FLANGE_FIELDS, "bolt_hole_count")},
        "defaults": defaults,
        "rejected": [],
    }


def parse_cad_prompt(prompt: str) -> dict[str, Any]:
    """Parse a natural-language prompt into a validated typed CAD request."""
    original = _validate_prompt(prompt)
    has_wedge = bool(_WEDGE_WORD.search(original))
    has_bracket = bool(_BRACKET_WORD.search(original))
    has_flange = bool(_FLANGE_WORD.search(original))
    if has_wedge and has_bracket:
        raise ValueError("prompt names both a wedge and a bracket; choose one CAD template")
    if sum((has_wedge, has_bracket, has_flange)) > 1:
        raise ValueError("prompt names more than one CAD template; choose one CAD template")
    if not (has_wedge or has_bracket or has_flange):
        raise ValueError("unsupported CAD prompt; name a wedge, a mounting bracket, or a flange")
    if has_wedge:
        result = _parse_wedge(original)
    elif has_bracket:
        result = _parse_bracket(original)
    else:
        result = _parse_flange(original)

    # Final authoritative validation is the shared CAD contract, not this parser.
    from .cad_contract import validate_cad_request

    result["request"] = validate_cad_request(result["request"])
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="?")
    parser.add_argument("--prompt", dest="prompt_option")
    args = parser.parse_args(argv)
    prompt = args.prompt if args.prompt is not None else args.prompt_option
    if prompt is None:
        print("error: a CAD prompt is required", file=sys.stderr)
        return 2
    try:
        result = parse_cad_prompt(prompt)
    except (TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
