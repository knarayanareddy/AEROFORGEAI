"""Shared STEP length-unit parsing and OpenCASCADE unit-static locking.

OpenCASCADE's ``write.step.unit`` and ``xstep.cascade.unit`` settings are
process-global statics. All AeroForge code that reads or writes STEP files must
hold ``STEP_IO_LOCK`` while changing those settings so concurrent CAD, QA,
drawing, and Gmsh work cannot interleave units. This module is original
AeroForge code.
"""
from __future__ import annotations

from contextlib import contextmanager
import re
import threading
from typing import Iterator

STEP_IO_LOCK = threading.RLock()

_SI_UNIT_RE = re.compile(r"SI_UNIT\s*\(\s*([^,()]*?)\s*,\s*([^()]*?)\s*\)", re.IGNORECASE)
_CONVERSION_UNIT_RE = re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'((?:''|[^'])*)'", re.IGNORECASE)
_GLOBAL_UNIT_CONTEXT_RE = re.compile(
    r"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(([^)]*)\)\s*\)",
    re.IGNORECASE | re.DOTALL,
)
_ENTITY_REF_RE = re.compile(r"#(\d+)")
_STEP_LENGTH_UNIT_MM: dict[str, float] = {
    "$": 1000.0,
    ".MILLI.": 1.0,
    ".CENTI.": 10.0,
    ".DECI.": 100.0,
    ".MICRO.": 0.001,
    ".KILO.": 1_000_000.0,
    "INCH": 25.4,
}


def _scan_step_statements(data_text: str) -> list[str]:
    """Split a STEP DATA body into semicolon-terminated statements.

    Semicolons inside single-quoted STEP strings, escaped quote pairs (``''``),
    and ``/* ... */`` comments must not terminate an entity. Dropping comments
    while preserving quoted strings makes the parser resilient to comments or
    descriptions that contain text that looks like an entity declaration.
    """
    statements: list[str] = []
    current: list[str] = []
    index = 0
    length = len(data_text)
    in_string = False
    in_comment = False
    while index < length:
        char = data_text[index]
        following = data_text[index + 1] if index + 1 < length else ""
        if in_comment:
            if char == "*" and following == "/":
                in_comment = False
                current.append(" ")
                index += 2
            else:
                index += 1
            continue
        if in_string:
            current.append(char)
            if char == "'":
                if following == "'":
                    current.append(following)
                    index += 2
                    continue
                in_string = False
            index += 1
            continue
        if char == "/" and following == "*":
            in_comment = True
            index += 2
            continue
        if char == "'":
            in_string = True
            current.append(char)
            index += 1
            continue
        if char == ";":
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    if in_string or in_comment:
        raise ValueError("STEP DATA section has an unterminated string or comment")
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def _strip_step_comments_and_strings(text: str) -> str:
    """Return ``text`` with comments removed and string contents emptied.

    Syntax needed for entity matching (parentheses, commas, commas, ``#``
    references, and keyword names) is preserved, while text inside strings or
    comments cannot impersonate a LENGTH_UNIT or GLOBAL_UNIT_ASSIGNED_CONTEXT.
    """
    output: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    in_comment = False
    while index < length:
        char = text[index]
        following = text[index + 1] if index + 1 < length else ""
        if in_comment:
            if char == "*" and following == "/":
                in_comment = False
                output.append(" ")
                index += 2
            else:
                index += 1
            continue
        if in_string:
            if char == "'":
                if following == "'":
                    index += 2
                    continue
                in_string = False
                output.append("''")
            index += 1
            continue
        if char == "/" and following == "*":
            in_comment = True
            index += 2
            continue
        if char == "'":
            in_string = True
            index += 1
            continue
        output.append(char)
        index += 1
    if in_string or in_comment:
        raise ValueError("STEP entity has an unterminated string or comment")
    return "".join(output)


def _step_entity_map(data_text: str) -> dict[int, str]:
    entities: dict[int, str] = {}
    for statement in _scan_step_statements(data_text):
        match = re.match(r"^#(\d+)\s*=\s*(.*)$", statement, re.DOTALL)
        if match is None:
            continue
        entity_id = int(match.group(1))
        if entity_id in entities:
            raise ValueError(f"STEP entity #{entity_id} is defined more than once")
        entities[entity_id] = match.group(2).strip()
    return entities


def _step_entity_body(entities: dict[int, str], entity_id: int) -> str | None:
    return entities.get(entity_id)


def _step_length_unit_factor_from_body(body: str) -> float:
    sanitized = _strip_step_comments_and_strings(body)
    si_units = _SI_UNIT_RE.findall(sanitized)
    conversion_units = _CONVERSION_UNIT_RE.findall(body)
    if si_units and conversion_units:
        raise ValueError("STEP length unit declaration is malformed")
    if len(si_units) > 1 or len(conversion_units) > 1:
        raise ValueError("STEP length unit declaration is ambiguous")
    if len(si_units) == 1:
        prefix, unit = (part.strip().upper() for part in si_units[0])
        if unit != ".METRE.":
            raise ValueError(f"unsupported STEP length unit {unit}")
        factor = _STEP_LENGTH_UNIT_MM.get(prefix)
        if factor is None:
            raise ValueError(f"unsupported STEP length unit prefix {prefix}")
        return factor
    if len(conversion_units) == 1:
        name = conversion_units[0].replace("''", "'").strip().upper()
        factor = _STEP_LENGTH_UNIT_MM.get(name)
        if factor is None:
            raise ValueError(f"unsupported STEP conversion length unit {name!r}")
        return factor
    raise ValueError("STEP length unit declaration is missing or malformed")


def parse_step_length_unit_factor(raw: bytes) -> float:
    """Return millimetres per STEP file unit from the declared length unit.

    Reads the actual GLOBAL_UNIT_ASSIGNED_CONTEXT length unit instead of
    guessing from model size. Supports metre, millimetre, centimetre, deci,
    micro, kilo, and inch declarations; ambiguous or unrecognized declarations
    fail closed with ``ValueError``.
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("STEP payload must be bytes")
    text = bytes(raw).decode("latin-1")
    data_match = re.search(r"\bDATA\s*;(.*?)\bENDSEC\s*;", text, re.IGNORECASE | re.DOTALL)
    if data_match is None:
        raise ValueError("STEP file has no DATA section for length-unit inspection")
    data_text = data_match.group(1)
    entities = _step_entity_map(data_text)
    sanitized_bodies = {
        entity_id: _strip_step_comments_and_strings(body)
        for entity_id, body in entities.items()
    }
    referenced_ids: set[int] = set()
    saw_context = False
    for sanitized in sanitized_bodies.values():
        for context in _GLOBAL_UNIT_CONTEXT_RE.finditer(sanitized):
            saw_context = True
            referenced_ids.update(
                int(value) for value in _ENTITY_REF_RE.findall(context.group(1))
            )
    bodies: list[str] = []
    if saw_context:
        for entity_id in sorted(referenced_ids):
            sanitized = sanitized_bodies.get(entity_id)
            if sanitized is not None and re.search(
                r"\bLENGTH_UNIT\b", sanitized, re.IGNORECASE
            ):
                bodies.append(entities[entity_id])
        if not bodies:
            raise ValueError(
                "STEP length unit declaration is missing from the global unit context"
            )
    else:
        for entity_id in sorted(entities):
            if re.search(
                r"\bLENGTH_UNIT\b", sanitized_bodies[entity_id], re.IGNORECASE
            ):
                bodies.append(entities[entity_id])
    if not bodies:
        raise ValueError("STEP length unit declaration is missing")
    factors = {_step_length_unit_factor_from_body(body) for body in bodies}
    if len(factors) != 1:
        raise ValueError("STEP length unit declaration is ambiguous")
    return factors.pop()


@contextmanager
def step_import_unit(unit: str) -> Iterator[None]:
    """Set ``xstep.cascade.unit`` to ``M`` or ``MM`` under the shared lock."""
    normalized = unit.upper()
    if normalized not in {"M", "MM"}:
        raise ValueError("STEP import unit must be 'M' or 'MM'")
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Reader

    with STEP_IO_LOCK:
        # Constructing a reader initializes the STEP static interface.
        STEPControl_Reader()
        previous_unit = Interface_Static.CVal_s("xstep.cascade.unit")
        if not Interface_Static.SetCVal_s("xstep.cascade.unit", normalized):
            raise ValueError(f"could not set STEP import unit to {normalized}")
        try:
            yield
        finally:
            restore_unit = previous_unit if previous_unit else "MM"
            if restore_unit.upper() != normalized:
                Interface_Static.SetCVal_s("xstep.cascade.unit", restore_unit)


@contextmanager
def step_export_writer(unit: str = "M") -> Iterator[object]:
    """Yield a STEP writer configured with the declared unit under the shared lock."""
    from OCP.IFSelect import IFSelect_RetDone  # noqa: F401 - import check
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Writer

    normalized = unit.upper()
    if normalized not in {"M", "MM"}:
        raise ValueError("STEP export unit must be 'M' or 'MM'")
    with STEP_IO_LOCK:
        # Construct the writer first so the STEP static interface is initialized.
        writer = STEPControl_Writer()
        previous_unit = Interface_Static.CVal_s("write.step.unit")
        if not Interface_Static.SetCVal_s("write.step.unit", normalized):
            raise ValueError(f"could not set STEP export unit to {normalized}")
        try:
            yield writer
        finally:
            restore_unit = previous_unit if previous_unit else "MM"
            if restore_unit.upper() != normalized:
                Interface_Static.SetCVal_s("write.step.unit", restore_unit)
