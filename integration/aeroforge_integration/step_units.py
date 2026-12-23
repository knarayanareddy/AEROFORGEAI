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


def _step_entity_body(data_text: str, entity_id: int) -> str | None:
    match = re.search(
        rf"#{entity_id}\s*=\s*(.*?);", data_text, re.IGNORECASE | re.DOTALL
    )
    return match.group(1) if match else None


def _step_length_unit_factor_from_body(body: str) -> float:
    si_units = _SI_UNIT_RE.findall(body)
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
    contexts = list(_GLOBAL_UNIT_CONTEXT_RE.finditer(data_text))
    bodies: list[str] = []
    if contexts:
        referenced_ids: set[int] = set()
        for context in contexts:
            referenced_ids.update(
                int(value) for value in _ENTITY_REF_RE.findall(context.group(1))
            )
        for entity_id in sorted(referenced_ids):
            body = _step_entity_body(data_text, entity_id)
            if body is not None and re.search(r"\bLENGTH_UNIT\b", body, re.IGNORECASE):
                bodies.append(body)
        if not bodies:
            raise ValueError(
                "STEP length unit declaration is missing from the global unit context"
            )
    else:
        for match in re.finditer(r"#\d+\s*=\s*(.*?);", data_text, re.DOTALL):
            body = match.group(1)
            if re.search(r"\bLENGTH_UNIT\b", body, re.IGNORECASE):
                bodies.append(body)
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
