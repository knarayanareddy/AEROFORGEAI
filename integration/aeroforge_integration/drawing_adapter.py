"""Deterministic engineering drawing generation from a 3-D STEP file.

The adapter imports a STEP shape with CadQuery/OpenCASCADE, projects real
visible and hidden edges into front/top/right orthographic views plus an
isometric view using OpenCASCADE's hidden-line-removal (HLR) algorithm, lays
the views out on an A0, A1, A2, A3, or A4 landscape sheet with a title block,
and writes SVG, DXF R2018, PDF, and a JSON manifest. The DXF includes a
paper-space layout named ``Sheet`` with the selected paper size and a viewport
to the model-space sheet geometry.

It is original AeroForge code. It uses no new dependency beyond the pinned
CadQuery/OCP and ezdxf packages already present in the integration runtime.
DWG output is optional and delegated to an operator-installed, licensed
external converter (ODA File Converter, OpenCADStudio, or GNU LibreDWG). No
converter is bundled. When no converter is configured or available,
``export_dwg`` fails closed and drawing generation reports
``dwg.supported=false`` without creating a DWG file.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable

from .cad_contract import validate_drawing_config
from .step_units import (
    parse_step_length_unit_factor as _shared_parse_step_length_unit_factor,
    step_import_unit,
)

DRAWING_SCHEMA = "aeroforge.drawing.v1"
PAPER_SPACE_LAYOUT = "Sheet"
_SHEET_SPECS: dict[str, dict[str, Any]] = {
    "A0": {
        "sheet_size": "A0",
        "width": 1189.0,
        "height": 841.0,
        "border": 10.0,
        "title_x0": 959.0,
        "title_y0": 10.0,
        "title_x1": 1179.0,
        "title_y1": 64.0,
        "title_label_x": 1023.0,
        "fit_width": 404.0,
        "fit_height": 210.0,
        "slot_centers": {
            "front": (314.5, 310.0),
            "top": (314.5, 640.0),
            "right": (874.5, 310.0),
            "isometric": (874.5, 640.0),
        },
    },
    "A1": {
        "sheet_size": "A1",
        "width": 841.0,
        "height": 594.0,
        "border": 10.0,
        "title_x0": 621.0,
        "title_y0": 10.0,
        "title_x1": 831.0,
        "title_y1": 62.0,
        "title_label_x": 681.0,
        "fit_width": 286.0,
        "fit_height": 149.0,
        "slot_centers": {
            "front": (222.5, 215.0),
            "top": (222.5, 455.0),
            "right": (618.5, 215.0),
            "isometric": (618.5, 455.0),
        },
    },
    "A2": {
        "sheet_size": "A2",
        "width": 594.0,
        "height": 420.0,
        "border": 10.0,
        "title_x0": 389.0,
        "title_y0": 10.0,
        "title_x1": 584.0,
        "title_y1": 60.0,
        "title_label_x": 445.0,
        "fit_width": 202.0,
        "fit_height": 105.0,
        "slot_centers": {
            "front": (157.0, 150.0),
            "top": (157.0, 320.0),
            "right": (437.0, 150.0),
            "isometric": (437.0, 320.0),
        },
    },
    "A3": {
        "sheet_size": "A3",
        "width": 420.0,
        "height": 297.0,
        "border": 10.0,
        "title_x0": 230.0,
        "title_y0": 10.0,
        "title_x1": 410.0,
        "title_y1": 58.0,
        "title_label_x": 280.0,
        "fit_width": 142.0,
        "fit_height": 75.0,
        "slot_centers": {
            "front": (111.0, 108.5),
            "top": (111.0, 227.5),
            "right": (309.0, 108.5),
            "isometric": (309.0, 227.5),
        },
    },
    "A4": {
        "sheet_size": "A4",
        "width": 297.0,
        "height": 210.0,
        "border": 10.0,
        "title_x0": 142.0,
        "title_y0": 10.0,
        "title_x1": 287.0,
        "title_y1": 52.0,
        "title_label_x": 184.0,
        "fit_width": 104.0,
        "fit_height": 50.0,
        "slot_centers": {
            "front": (82.0, 88.0),
            "top": (82.0, 158.0),
            "right": (215.0, 88.0),
            "isometric": (215.0, 158.0),
        },
    },
}
DRAWING_DATE_ENV = "AEROFORGE_DRAWING_DATE"
GENERAL_TOLERANCE_NOTE = "ISO 2768-m UNLESS OTHERWISE STATED"
DEFAULT_PROJECT = "AEROFORGE"
DEFAULT_APPROVED_BY = "NOT APPROVED"
DEFAULT_NOTES = "NONE"
MAX_STEP_BYTES = 25 * 1024 * 1024
PT_PER_MM = 72.0 / 25.4
DWG_MEDIA_TYPE = "application/acad"
DWG_CONVERTER_ENV = "AEROFORGE_DWG_CONVERTER"
_DWG_HEADER_RE = re.compile(rb"AC10\d{2}")
_DWG_MAGIC_BY_VERSION = {"R2018": b"AC1032", "R2000": b"AC1015"}
_DWG_MIN_BYTES = 64
_OPENCADSTUDIO_NAMES = (
    "OpenCADStudio",
    "OpenCADStudio.AppImage",
    "opencadstudio",
    "opencadstudio.AppImage",
)
_DXF_ROUNDTRIP_ENTITY_TYPES = (
    "LINE",
    "LWPOLYLINE",
    "POLYLINE",
    "CIRCLE",
    "ARC",
    "TEXT",
    "MTEXT",
    "DIMENSION",
)
_DXF_ROUNDTRIP_IGNORED_LAYERS = {"DEFPOINTS", "VIEWPORTS"}

# Orthographic view directions. gp_Ax2 normal is the projection direction; the
# x direction fixes paper-right, and OpenCASCADE derives paper-up from them.
_VIEW_DEFS: tuple[tuple[str, str, tuple[float, float, float], tuple[float, float, float]], ...] = (
    ("front", "FRONT VIEW", (0.0, -1.0, 0.0), (1.0, 0.0, 0.0)),
    ("top", "TOP VIEW", (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    ("right", "RIGHT VIEW", (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    ("isometric", "ISOMETRIC VIEW", (1.0, -1.0, 1.0), (1.0, 1.0, 0.0)),
)

_SCALE_CANDIDATES = (
    200.0,
    100.0,
    50.0,
    20.0,
    10.0,
    5.0,
    4.0,
    2.5,
    2.0,
    1.5,
    1.0,
    0.8,
    0.5,
    0.4,
    0.25,
    0.2,
    0.1,
    0.05,
    0.04,
    0.025,
    0.02,
    0.01,
)


class DrawingError(ValueError):
    """Fail-closed drawing generation error."""


@dataclass(frozen=True)
class _DwgBackend:
    kind: str
    label: str
    version: str
    executable: str | None = None
    callback: Callable[[Path, Path], Any] | None = None


def _locate_executable(candidate: str) -> str | None:
    expanded = os.path.expanduser(candidate)
    path = Path(expanded)
    if path.is_file():
        return str(path)
    return shutil.which(expanded)


def _oda_backend(executable: str) -> _DwgBackend:
    return _DwgBackend(
        kind="oda",
        label="ODA File Converter",
        version="R2018",
        executable=executable,
    )


def _libredwg_backend(executable: str) -> _DwgBackend:
    return _DwgBackend(
        kind="libredwg",
        label=f"LibreDWG {Path(executable).name}",
        version="R2000",
        executable=executable,
    )


def _opencadstudio_backend(executable: str) -> _DwgBackend:
    return _DwgBackend(
        kind="opencadstudio",
        label=f"OpenCADStudio {Path(executable).name}",
        version="R2018",
        executable=executable,
    )


def _find_opencadstudio() -> str | None:
    for name in _OPENCADSTUDIO_NAMES:
        executable = shutil.which(name)
        if executable:
            return executable
    return None


def _resolve_dwg_converter(
    converter: str | os.PathLike[str] | Callable[[Path, Path], Any] | _DwgBackend | None = None,
) -> _DwgBackend | None:
    if isinstance(converter, _DwgBackend):
        return converter
    configured: Any = (
        converter if converter is not None else os.getenv(DWG_CONVERTER_ENV, "").strip()
    )
    if callable(configured):
        return _DwgBackend(
            kind="custom",
            label="custom callable",
            version="DWG",
            callback=configured,
        )
    if isinstance(configured, os.PathLike):
        configured = os.fspath(configured)
    if not isinstance(configured, str):
        raise DrawingError("converter must be a callable, executable path, or backend name")
    text = configured.strip()
    if not text:
        return None
    normalized = text.lower()
    if normalized in {"none", "off", "0", "false", "disabled"}:
        return None
    if normalized == "auto":
        oda = shutil.which("ODAFileConverter")
        if oda:
            return _oda_backend(oda)
        opencadstudio = _find_opencadstudio()
        if opencadstudio:
            return _opencadstudio_backend(opencadstudio)
        libre = shutil.which("dxf2dwg") or shutil.which("dwgwrite")
        if libre:
            return _libredwg_backend(libre)
        return None
    if normalized == "oda":
        executable = shutil.which("ODAFileConverter")
        if not executable:
            raise DrawingError(
                "ODA File Converter was not found in PATH. Install it from "
                "https://www.opendesign.com/guestfiles/oda_file_converter or set "
                "AEROFORGE_DWG_CONVERTER to the executable path."
            )
        return _oda_backend(executable)
    if normalized == "libredwg":
        executable = shutil.which("dxf2dwg") or shutil.which("dwgwrite")
        if not executable:
            raise DrawingError(
                "LibreDWG dxf2dwg was not found in PATH. Install GNU LibreDWG or "
                "set AEROFORGE_DWG_CONVERTER to the executable path."
            )
        return _libredwg_backend(executable)
    if normalized == "opencadstudio":
        executable = _find_opencadstudio()
        if not executable:
            raise DrawingError(
                "OpenCADStudio was not found in PATH. Install OpenCADStudio and add "
                "OpenCADStudio or OpenCADStudio.AppImage to PATH, or set "
                "AEROFORGE_DWG_CONVERTER to the executable path."
            )
        return _opencadstudio_backend(executable)
    executable = _locate_executable(text)
    if not executable:
        raise DrawingError(f"DWG converter executable was not found: {text}")
    base = Path(executable).name.lower()
    resolved_base = Path(executable).resolve().name.lower()
    if "odafileconverter" in base:
        return _oda_backend(executable)
    if "opencadstudio" in base or "opencadstudio" in resolved_base:
        return _opencadstudio_backend(executable)
    if base.startswith(("dxf2dwg", "dwgwrite")):
        return _libredwg_backend(executable)
    return _DwgBackend(
        kind="custom",
        label="external command",
        version="DWG",
        executable=executable,
    )


def _validate_dwg_file(path: Path, *, expected_magic: bytes | None = None) -> None:
    if path.is_symlink():
        raise DrawingError("DWG output must not be a symlink")
    if not path.is_file():
        raise DrawingError("DWG converter produced no DWG output")
    size = path.stat().st_size
    if size < _DWG_MIN_BYTES:
        raise DrawingError("DWG converter produced an invalid DWG file (too small)")
    try:
        with path.open("rb") as stream:
            header = stream.read(6)
    except OSError as exc:
        raise DrawingError(f"could not read DWG output: {exc}") from exc
    if _DWG_HEADER_RE.fullmatch(header) is None:
        raise DrawingError("DWG converter produced an invalid DWG header")
    if expected_magic is not None and header != expected_magic:
        raise DrawingError(
            f"DWG converter produced header {header.decode('ascii', errors='replace')}, "
            f"expected {expected_magic.decode('ascii')}"
        )


def _run_dwg_command(
    command: list[str], *, timeout: int, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise DrawingError(f"DWG converter timed out after {timeout} seconds") from exc
    except OSError as exc:
        raise DrawingError(f"could not start DWG converter: {exc}") from exc


def _converter_detail(completed: subprocess.CompletedProcess[str]) -> str:
    parts = [part.strip() for part in (completed.stderr or "", completed.stdout or "") if part and part.strip()]
    return "\n".join(parts)[-500:]


def _appimage_env(executable: str) -> dict[str, str]:
    env = os.environ.copy()
    # AppImages need FUSE by default. Extraction-and-run keeps headless workers
    # and containers working when FUSE is unavailable.
    if Path(executable).name.lower().endswith(".appimage"):
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    return env


def _headless_oda_command(command: list[str]) -> list[str]:
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        xvfb_run = shutil.which("xvfb-run")
        if xvfb_run:
            return [xvfb_run, "-a", *command]
        if not os.environ.get("QT_QPA_PLATFORM"):
            raise DrawingError(
                "ODA File Converter needs an X display on Linux; install xvfb-run "
                "or set DISPLAY before running DWG export"
            )
    return command


def _convert_with_oda(backend: _DwgBackend, source: Path, output: Path) -> None:
    executable = backend.executable
    if not executable:
        raise DrawingError("ODA File Converter executable is not configured")
    with tempfile.TemporaryDirectory(prefix="aeroforge-oda-") as tmp:
        root = Path(tmp)
        in_dir = root / "in"
        out_dir = root / "out"
        in_dir.mkdir()
        out_dir.mkdir()
        temp_dxf = in_dir / "drawing.dxf"
        try:
            shutil.copyfile(source, temp_dxf)
        except OSError as exc:
            raise DrawingError(f"could not stage DXF for DWG conversion: {exc}") from exc
        command = [executable, str(in_dir), str(out_dir), "ACAD2018", "DWG", "0", "1", "*.dxf"]
        completed = _run_dwg_command(
            _headless_oda_command(command),
            timeout=120,
            env=_appimage_env(executable),
        )
        converted = out_dir / "drawing.dwg"
        if not converted.is_file():
            matches = sorted(
                path for path in out_dir.iterdir() if path.is_file() and path.suffix.lower() == ".dwg"
            )
            if len(matches) == 1:
                converted = matches[0]
        if not converted.is_file() or converted.stat().st_size <= 0:
            detail = _converter_detail(completed)
            message = f"ODA File Converter produced no DWG output (exit status {completed.returncode})"
            if detail:
                message = f"{message}: {detail}"
            raise DrawingError(message)
        _validate_dwg_file(converted, expected_magic=_DWG_MAGIC_BY_VERSION.get(backend.version))
        shutil.copyfile(converted, output)


def _convert_with_libredwg(backend: _DwgBackend, source: Path, output: Path) -> None:
    executable = backend.executable
    if not executable:
        raise DrawingError("LibreDWG executable is not configured")
    base = Path(executable).name.lower()
    with tempfile.TemporaryDirectory(prefix="aeroforge-libredwg-") as tmp:
        root = Path(tmp)
        temp_dxf = root / "drawing.dxf"
        temp_dwg = root / "drawing.dwg"
        try:
            shutil.copyfile(source, temp_dxf)
        except OSError as exc:
            raise DrawingError(f"could not stage DXF for DWG conversion: {exc}") from exc
        if base.startswith("dwgwrite"):
            command = [executable, "--as", "r2000", "-I", "DXF", "-o", str(temp_dwg), str(temp_dxf)]
        else:
            command = [executable, "--as", "r2000", "-o", str(temp_dwg), str(temp_dxf)]
        completed = _run_dwg_command(command, timeout=120)
        if completed.returncode != 0:
            detail = _converter_detail(completed)
            message = f"LibreDWG failed with exit status {completed.returncode}"
            if detail:
                message = f"{message}: {detail}"
            raise DrawingError(message)
        if not temp_dwg.is_file() or temp_dwg.stat().st_size <= 0:
            raise DrawingError("LibreDWG produced no DWG output")
        _validate_dwg_file(temp_dwg, expected_magic=_DWG_MAGIC_BY_VERSION.get(backend.version))
        shutil.copyfile(temp_dwg, output)


def _dxf_roundtrip_signature(path: Path) -> dict[str, Any]:
    """Return the drawing semantics that a DWG round trip must preserve."""
    try:
        import ezdxf
    except ImportError as exc:  # pragma: no cover - depends on runtime packages
        raise DrawingError("ezdxf is unavailable; DWG round-trip validation cannot run") from exc
    try:
        document = ezdxf.readfile(str(path))
    except Exception as exc:  # noqa: BLE001 - converter output fails closed
        raise DrawingError(f"could not read DXF for DWG round-trip validation: {exc}") from exc
    modelspace = document.modelspace()
    dimension_counts: Counter[tuple[str, float | None]] = Counter()
    for entity in modelspace.query("DIMENSION"):
        try:
            value = float(entity.get_measurement())
            measurement = round(value, 4) if math.isfinite(value) else None
        except Exception:  # noqa: BLE001 - malformed dimensions are a mismatch
            measurement = None
        dimension_counts[(str(entity.dxf.get("layer", "0")).upper(), measurement)] += 1
    texts = Counter(str(entity.dxf.text) for entity in modelspace.query("TEXT"))
    entity_counts = {
        kind: sum(1 for entity in modelspace if entity.dxftype() == kind)
        for kind in _DXF_ROUNDTRIP_ENTITY_TYPES
    }
    layers = {
        str(layer.dxf.name).upper() for layer in document.layers
    } - _DXF_ROUNDTRIP_IGNORED_LAYERS
    layouts = {str(name).upper() for name in document.layouts.names()}
    return {
        "dxf_version": str(document.dxfversion),
        "dimensions": dimension_counts,
        "texts": texts,
        "entity_counts": entity_counts,
        "layers": layers,
        "layouts": layouts,
    }


def _roundtrip_result(
    source_signature: dict[str, Any],
    roundtrip_signature: dict[str, Any],
    *,
    method: str,
    label: str,
) -> dict[str, Any]:
    mismatches = [
        field
        for field in ("dimensions", "texts", "entity_counts", "layers", "layouts")
        if source_signature[field] != roundtrip_signature[field]
    ]
    if mismatches:
        raise DrawingError(
            f"{label} DWG round-trip changed drawing content: " + ", ".join(mismatches)
        )
    return {
        "verified": True,
        "method": method,
        "dxf_version": roundtrip_signature["dxf_version"],
        "dimensions": sum(source_signature["dimensions"].values()),
        "texts": sum(source_signature["texts"].values()),
        "layers": len(source_signature["layers"]),
        "layouts": len(source_signature["layouts"]),
    }


def _verify_opencadstudio_roundtrip(
    backend: _DwgBackend, source: Path, dwg_path: Path
) -> dict[str, Any]:
    """Read a generated DWG back through OpenCADStudio and compare contents."""
    executable = backend.executable
    if not executable:
        raise DrawingError("OpenCADStudio executable is not configured")
    with tempfile.TemporaryDirectory(prefix="aeroforge-opencadstudio-roundtrip-") as tmp:
        roundtrip_dxf = Path(tmp) / "roundtrip.dxf"
        command = [
            executable,
            "--export",
            str(dwg_path),
            str(roundtrip_dxf),
            "--target-version",
            "2018",
        ]
        completed = _run_dwg_command(
            command,
            timeout=120,
            env=_appimage_env(executable),
        )
        if completed.returncode != 0 or not roundtrip_dxf.is_file():
            detail = _converter_detail(completed)
            message = (
                "OpenCADStudio round-trip DWG to DXF conversion failed "
                f"(exit status {completed.returncode})"
            )
            if detail:
                message = f"{message}: {detail}"
            raise DrawingError(message)
        source_signature = _dxf_roundtrip_signature(source)
        roundtrip_signature = _dxf_roundtrip_signature(roundtrip_dxf)
    return _roundtrip_result(
        source_signature,
        roundtrip_signature,
        method="opencadstudio_dwg_to_dxf",
        label="OpenCADStudio",
    )


def _verify_oda_roundtrip(
    backend: _DwgBackend, source: Path, dwg_path: Path
) -> dict[str, Any]:
    """Read a generated DWG back through ODA File Converter and compare contents."""
    executable = backend.executable
    if not executable:
        raise DrawingError("ODA File Converter executable is not configured")
    with tempfile.TemporaryDirectory(prefix="aeroforge-oda-roundtrip-") as tmp:
        root = Path(tmp)
        in_dir = root / "in"
        out_dir = root / "out"
        in_dir.mkdir()
        out_dir.mkdir()
        try:
            shutil.copyfile(dwg_path, in_dir / "drawing.dwg")
        except OSError as exc:
            raise DrawingError(f"could not stage DWG for round-trip validation: {exc}") from exc
        command = [executable, str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1", "*.dwg"]
        completed = _run_dwg_command(
            _headless_oda_command(command),
            timeout=120,
            env=_appimage_env(executable),
        )
        roundtrip_dxf = out_dir / "drawing.dxf"
        if not roundtrip_dxf.is_file():
            matches = sorted(
                path for path in out_dir.iterdir() if path.is_file() and path.suffix.lower() == ".dxf"
            )
            if len(matches) == 1:
                roundtrip_dxf = matches[0]
        if not roundtrip_dxf.is_file() or roundtrip_dxf.stat().st_size <= 0:
            detail = _converter_detail(completed)
            message = (
                "ODA File Converter produced no DXF readback output "
                f"(exit status {completed.returncode})"
            )
            if detail:
                message = f"{message}: {detail}"
            raise DrawingError(message)
        source_signature = _dxf_roundtrip_signature(source)
        roundtrip_signature = _dxf_roundtrip_signature(roundtrip_dxf)
    return _roundtrip_result(
        source_signature,
        roundtrip_signature,
        method="oda_dwg_to_dxf",
        label="ODA File Converter",
    )


def _convert_with_opencadstudio(backend: _DwgBackend, source: Path, output: Path) -> None:
    executable = backend.executable
    if not executable:
        raise DrawingError("OpenCADStudio executable is not configured")
    with tempfile.TemporaryDirectory(prefix="aeroforge-opencadstudio-") as tmp:
        root = Path(tmp)
        temp_dxf = root / "drawing.dxf"
        temp_dwg = root / "drawing.dwg"
        try:
            shutil.copyfile(source, temp_dxf)
        except OSError as exc:
            raise DrawingError(f"could not stage DXF for DWG conversion: {exc}") from exc
        command = [
            executable,
            "--export",
            str(temp_dxf),
            str(temp_dwg),
            "--target-version",
            "2018",
        ]
        completed = _run_dwg_command(
            command,
            timeout=120,
            env=_appimage_env(executable),
        )
        if completed.returncode != 0:
            detail = _converter_detail(completed)
            message = f"OpenCADStudio failed with exit status {completed.returncode}"
            if detail:
                message = f"{message}: {detail}"
            raise DrawingError(message)
        if not temp_dwg.is_file() or temp_dwg.stat().st_size <= 0:
            detail = _converter_detail(completed)
            message = "OpenCADStudio produced no DWG output"
            if detail:
                message = f"{message}: {detail}"
            raise DrawingError(message)
        _validate_dwg_file(
            temp_dwg, expected_magic=_DWG_MAGIC_BY_VERSION.get(backend.version)
        )
        shutil.copyfile(temp_dwg, output)


def _convert_with_custom(backend: _DwgBackend, source: Path, output: Path) -> None:
    if backend.callback is not None:
        try:
            result = backend.callback(source, output)
        except DrawingError:
            raise
        except Exception as exc:  # noqa: BLE001 - converter errors fail closed
            raise DrawingError(f"external DWG conversion failed: {exc}") from exc
        if result is False:
            raise DrawingError("external DWG converter reported failure")
        return
    if not backend.executable:
        raise DrawingError("DWG converter command is not configured")
    completed = _run_dwg_command([backend.executable, str(source), str(output)], timeout=60)
    if completed.returncode != 0:
        detail = _converter_detail(completed)
        message = f"external DWG converter failed with exit status {completed.returncode}"
        if detail:
            message = f"{message}: {detail}"
        raise DrawingError(message)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_record(path: Path, *, media_type: str | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "path": path.name,
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }
    if media_type is not None:
        record["media_type"] = media_type
    return record


def _validate_title_block(
    title: str,
    drawing_number: str,
    revision: str,
    material: str,
    project: str = DEFAULT_PROJECT,
    approved_by: str = DEFAULT_APPROVED_BY,
    notes: str = DEFAULT_NOTES,
) -> dict[str, str]:
    try:
        return validate_drawing_config(
            {
                "title": title,
                "drawing_number": drawing_number,
                "revision": revision,
                "material": material,
                "project": project,
                "approved_by": approved_by,
                "notes": notes,
            }
        )
    except ValueError as exc:
        raise DrawingError(str(exc)) from exc


def _validate_sheet_size(sheet_size: Any) -> str:
    if not isinstance(sheet_size, str):
        raise DrawingError("sheet_size must be a string")
    if sheet_size not in _SHEET_SPECS:
        raise DrawingError("sheet_size must be one of 'A0', 'A1', 'A2', 'A3', or 'A4'")
    return sheet_size


def _sheet_spec(sheet_size: str) -> dict[str, Any]:
    try:
        return _SHEET_SPECS[sheet_size]
    except KeyError as exc:
        raise DrawingError("sheet_size must be one of 'A0', 'A1', 'A2', 'A3', or 'A4'") from exc


def _resolve_drawing_date(value: Any = None) -> str:
    """Return the drawing date, using an operator/test override when supplied."""
    if value is None:
        value = os.getenv(DRAWING_DATE_ENV)
    if value is None:
        return date.today().isoformat()
    if not isinstance(value, str):
        raise DrawingError("drawing_date must be a YYYY-MM-DD string")
    if value != value.strip():
        raise DrawingError("drawing_date must not have leading or trailing whitespace")
    text = value
    if not text:
        return date.today().isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) is None:
        raise DrawingError("drawing_date must use YYYY-MM-DD format")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise DrawingError("drawing_date must be a valid calendar date") from exc


def _normalise_dimension_tolerances(raw: Any) -> dict[str, str]:
    """Validate per-dimension tolerance overrides keyed by dimension label."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise DrawingError("dimension_tolerances must be a mapping of label to tolerance")
    normalised: dict[str, str] = {}
    for label, value in raw.items():
        if not isinstance(label, str) or not label.strip():
            raise DrawingError("dimension tolerance labels must be non-empty strings")
        if not isinstance(value, str):
            raise DrawingError("dimension tolerance values must be strings")
        tolerance = value.strip()
        if not tolerance:
            raise DrawingError("dimension tolerance values must not be empty")
        if len(tolerance) > 20:
            raise DrawingError("dimension tolerance values must be at most 20 characters")
        if re.fullmatch(r"[A-Za-z0-9+./ -]+", tolerance) is None:
            raise DrawingError(
                "dimension tolerance values must use printable ASCII letters, digits, +, -, ., / or spaces"
            )
        if label in normalised:
            raise DrawingError(f"duplicate dimension tolerance label: {label}")
        normalised[label] = tolerance
    return normalised


def _normalise(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(sum(component * component for component in vector))
    if length <= 1e-15 or not math.isfinite(length):
        raise DrawingError("projection direction must be finite and non-zero")
    return (vector[0] / length, vector[1] / length, vector[2] / length)


def _parse_step_length_unit_factor(raw: bytes) -> float:
    """Return the millimetres-per-STEP-unit factor from a STEP file.

    Uses the shared fail-closed parser and re-raises ``ValueError`` as
    ``DrawingError`` for drawing callers.
    """
    try:
        return _shared_parse_step_length_unit_factor(raw)
    except ValueError as exc:
        raise DrawingError(str(exc)) from exc


def _load_step_shape(step_path: Path) -> tuple[Any, float]:
    try:
        path = Path(step_path)
    except TypeError as exc:
        raise DrawingError("step_path must be a filesystem path") from exc
    if not path.is_file():
        raise DrawingError(f"STEP file does not exist: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise DrawingError("STEP file is empty")
    if size > MAX_STEP_BYTES:
        raise DrawingError("STEP file is too large")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise DrawingError(f"could not read STEP file: {exc}") from exc
    head = raw[:4096].decode("ascii", errors="ignore")
    tail = raw[-4096:].decode("ascii", errors="ignore")
    if "ISO-10303-21;" not in head or "END-ISO-10303-21;" not in tail:
        raise DrawingError("file is not an ISO-10303-21 STEP file")
    # Validate the declared unit fail-closed before importing. CadQuery imports
    # with the OpenCASCADE cascade unit set to millimetres below, so projected
    # coordinates are already millimetres regardless of the source unit.
    _parse_step_length_unit_factor(raw)

    try:
        import cadquery as cq
    except ImportError as exc:  # pragma: no cover - depends on runtime packages
        raise DrawingError("CadQuery is unavailable; STEP import cannot run") from exc
    # Shared lock serializes OpenCASCADE unit-static changes with QA, export,
    # and general STEP import. Force the target unit to mm so projected
    # coordinates are millimetres regardless of the declared source unit.
    with step_import_unit("MM"):
        try:
            result = cq.importers.importStep(str(path))
        except Exception as exc:  # noqa: BLE001 - kernel errors become ValueError
            raise DrawingError(f"STEP import failed: {exc}") from exc
    shape = result.val() if hasattr(result, "val") else result
    if shape is None:
        raise DrawingError("STEP import produced no shape")
    try:
        if hasattr(shape, "isValid") and not shape.isValid():
            raise DrawingError("STEP import produced an invalid shape")
        if len(shape.Faces()) == 0 or len(shape.Edges()) == 0:
            raise DrawingError("STEP file has no projectable faces or edges")
    except DrawingError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DrawingError(f"STEP shape inspection failed: {exc}") from exc
    return shape, 1.0


def _headless_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for point in points:
        if not (math.isfinite(point[0]) and math.isfinite(point[1])):
            raise DrawingError("projection produced a non-finite point")
        if not cleaned or math.hypot(point[0] - cleaned[-1][0], point[1] - cleaned[-1][1]) > 1e-12:
            cleaned.append(point)
    return cleaned


def _component_polylines(component: Any, deflection: float) -> list[list[tuple[float, float]]]:
    if component is None:
        return []
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    polylines: list[list[tuple[float, float]]] = []
    explorer = TopExp_Explorer(component, TopAbs_EDGE)
    while explorer.More():
        edge = TopoDS.Edge_s(explorer.Current())
        try:
            curve = BRepAdaptor_Curve(edge)
            discretizer = GCPnts_QuasiUniformDeflection(curve, deflection)
            if discretizer.IsDone():
                points: list[tuple[float, float]] = []
                for index in range(1, discretizer.NbPoints() + 1):
                    point = discretizer.Value(index)
                    points.append((float(point.X()), float(point.Y())))
                points = _headless_points(points)
                if len(points) >= 2:
                    polylines.append(points)
        except Exception as exc:  # noqa: BLE001 - skip a single degenerate edge
            if "non-finite" in str(exc):
                raise
        explorer.Next()
    return polylines


def _polyline_key(points: list[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    forward = tuple((round(x, 8), round(y, 8)) for x, y in points)
    reverse = tuple(reversed(forward))
    return min(forward, reverse)


def _project_view(
    shape: Any,
    normal: tuple[float, float, float],
    x_direction: tuple[float, float, float],
    deflection: float,
) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]:
    from OCP.HLRAlgo import HLRAlgo_Projector
    from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    axis = gp_Ax2(
        gp_Pnt(0.0, 0.0, 0.0),
        gp_Dir(*_normalise(normal)),
        gp_Dir(*_normalise(x_direction)),
    )
    algorithm = HLRBRep_Algo()
    algorithm.Add(shape.wrapped)
    algorithm.Projector(HLRAlgo_Projector(axis))
    algorithm.Update()
    algorithm.Hide()
    projected = HLRBRep_HLRToShape(algorithm)

    def compound(method: str) -> Any:
        getter = getattr(projected, method, None)
        if getter is None:
            return None
        try:
            return getter()
        except Exception:  # noqa: BLE001 - empty result sets raise in OCC
            return None

    visible: list[list[tuple[float, float]]] = []
    hidden: list[list[tuple[float, float]]] = []
    seen_visible: set[tuple[tuple[float, float], ...]] = set()
    seen_hidden: set[tuple[tuple[float, float], ...]] = set()
    for method in ("VCompound", "OutLineVCompound", "Rg1LineVCompound"):
        for polyline in _component_polylines(compound(method), deflection):
            key = _polyline_key(polyline)
            if key not in seen_visible:
                seen_visible.add(key)
                visible.append(polyline)
    for method in ("HCompound", "OutLineHCompound", "Rg1LineHCompound"):
        for polyline in _component_polylines(compound(method), deflection):
            key = _polyline_key(polyline)
            if key in seen_visible or key in seen_hidden:
                continue
            seen_hidden.add(key)
            hidden.append(polyline)
    return visible, hidden


def _project_views(shape: Any) -> dict[str, dict[str, Any]]:
    raw: dict[str, dict[str, Any]] = {}
    for name, label, normal, x_direction in _VIEW_DEFS:
        # Use a small deflection relative to the source shape span. The result
        # is deterministic for a given STEP file.
        box = shape.BoundingBox()
        span = max(box.xlen, box.ylen, box.zlen, 1e-6)
        deflection = max(span * 1e-3, 1e-7)
        visible, hidden = _project_view(shape, normal, x_direction, deflection)
        if not visible:
            raise DrawingError(f"no projectable geometry for {label.lower()}")
        raw[name] = {"label": label, "visible": visible, "hidden": hidden}
    return raw


def _dot(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    return left[0] * right[0] + left[1] * right[1] + left[2] * right[2]


def _cross(
    left: tuple[float, float, float], right: tuple[float, float, float]
) -> tuple[float, float, float]:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _view_basis(
    normal: tuple[float, float, float], x_direction: tuple[float, float, float]
) -> tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]:
    """Return normal, paper-right, and paper-up unit vectors for a view."""
    n = _normalise(normal)
    x = _normalise(x_direction)
    overlap = _dot(x, n)
    x_ortho = (x[0] - overlap * n[0], x[1] - overlap * n[1], x[2] - overlap * n[2])
    x_ortho = _normalise(x_ortho)
    y = _cross(n, x_ortho)
    return n, x_ortho, y


def _exact_view_bounds(shape: Any) -> dict[str, dict[str, list[float]]]:
    """Return exact B-rep extents for the orthographic views in shape units.

    HLR polylines are discretised and can undershoot curved silhouettes (for
    example a 150 mm flange can measure 149.70 mm). Overall dimensions must use
    the exact B-rep bounding box instead. Isometric extents remain projection
    based because that view is not used for overall dimensions.
    """
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib

        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape.wrapped, box, False, False)
        xmin, ymin, zmin, xmax, ymax, zmax = (float(value) for value in box.Get())
    except Exception:  # noqa: BLE001 - fall back to CadQuery bounding box
        try:
            bbox = shape.BoundingBox()
            xmin, ymin, zmin = float(bbox.xmin), float(bbox.ymin), float(bbox.zmin)
            xmax, ymax, zmax = float(bbox.xmax), float(bbox.ymax), float(bbox.zmax)
        except Exception as exc:  # noqa: BLE001
            raise DrawingError(f"STEP shape bounding box failed: {exc}") from exc
    values = (xmin, ymin, zmin, xmax, ymax, zmax)
    if not all(math.isfinite(value) for value in values):
        raise DrawingError("STEP shape has a non-finite bounding box")
    if xmax < xmin or ymax < ymin or zmax < zmin:
        raise DrawingError("STEP shape has an invalid bounding box")
    corners = [
        (x, y, z)
        for x in (xmin, xmax)
        for y in (ymin, ymax)
        for z in (zmin, zmax)
    ]
    bounds: dict[str, dict[str, list[float]]] = {}
    for name, _label, normal, x_direction in _VIEW_DEFS:
        if name == "isometric":
            continue
        _normal, x_axis, y_axis = _view_basis(normal, x_direction)
        xs = [_dot(corner, x_axis) for corner in corners]
        ys = [_dot(corner, y_axis) for corner in corners]
        bounds[name] = {
            "x": [min(xs), max(xs)],
            "y": [min(ys), max(ys)],
        }
    return bounds


def _detect_full_circles(shape: Any) -> list[dict[str, Any]]:
    """Detect unique full circular edges in a CadQuery/OCP STEP shape.

    Partial arcs (such as corner fillets) are ignored. Top and bottom edges of
    a through-hole are both present in the B-rep; they are kept separate here
    because they lie in different planes, then deduplicated per projected view.
    Returned coordinates are in the imported shape's current length unit.
    """
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        from OCP.GeomAbs import GeomAbs_Circle
    except ImportError as exc:  # pragma: no cover - depends on OCP runtime
        raise DrawingError("OpenCASCADE circular-edge detection is unavailable") from exc

    circles: list[dict[str, Any]] = []
    seen: set[tuple[float, ...]] = set()
    try:
        edges = list(shape.Edges())
    except Exception as exc:  # noqa: BLE001 - shape inspection fails closed
        raise DrawingError(f"STEP shape edge inspection failed: {exc}") from exc
    for edge in edges:
        try:
            curve = BRepAdaptor_Curve(edge.wrapped)
            if curve.GetType() != GeomAbs_Circle:
                continue
            first_parameter = float(curve.FirstParameter())
            last_parameter = float(curve.LastParameter())
            span = abs(last_parameter - first_parameter)
            closed = bool(edge.IsClosed()) if hasattr(edge, "IsClosed") else False
            if not closed and span < 2.0 * math.pi - 1e-3:
                continue
            circle = curve.Circle()
            radius = float(circle.Radius())
            if not math.isfinite(radius) or radius <= 0.0:
                continue
            location = circle.Location()
            direction = circle.Axis().Direction()
            center = (
                float(location.X()),
                float(location.Y()),
                float(location.Z()),
            )
            axis = (
                float(direction.X()),
                float(direction.Y()),
                float(direction.Z()),
            )
            if not all(math.isfinite(value) for value in (*center, *axis)):
                continue
            axis_length = math.sqrt(_dot(axis, axis))
            if axis_length <= 1e-15:
                continue
            axis = (axis[0] / axis_length, axis[1] / axis_length, axis[2] / axis_length)
            # Canonicalise the axis sign so the same geometric circle from a
            # reversed top/bottom face deduplicates consistently.
            for component in axis:
                if abs(component) > 1e-9:
                    if component < 0.0:
                        axis = (-axis[0], -axis[1], -axis[2])
                    break
            key = (
                round(center[0], 5),
                round(center[1], 5),
                round(center[2], 5),
                round(radius, 5),
                round(axis[0], 4),
                round(axis[1], 4),
                round(axis[2], 4),
            )
            if key in seen:
                continue
            seen.add(key)
            circles.append({"center": center, "radius": radius, "axis": axis})
        except DrawingError:
            raise
        except Exception:  # noqa: BLE001 - a degenerate edge is skipped
            continue
    circles.sort(
        key=lambda item: (
            round(item["center"][0], 5),
            round(item["center"][1], 5),
            round(item["center"][2], 5),
            round(item["radius"], 5),
        )
    )
    return circles


def _project_circular_features(
    circles: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Map full circles into orthographic views where they appear face-on."""
    projected: dict[str, list[dict[str, Any]]] = {
        "front": [],
        "top": [],
        "right": [],
    }
    for name, _label, normal, x_direction in _VIEW_DEFS:
        if name not in projected:
            continue
        n, x_axis, y_axis = _view_basis(normal, x_direction)
        seen: set[tuple[float, float, float]] = set()
        for circle in circles:
            if abs(_dot(circle["axis"], n)) < 0.999:
                continue
            px = _dot(circle["center"], x_axis)
            py = _dot(circle["center"], y_axis)
            radius = float(circle["radius"])
            key = (round(px, 5), round(py, 5), round(radius, 5))
            if key in seen:
                continue
            seen.add(key)
            projected[name].append({"center_raw": [px, py], "radius_raw": radius})
        projected[name].sort(
            key=lambda item: (
                round(item["center_raw"][0], 5),
                round(item["center_raw"][1], 5),
                round(item["radius_raw"], 5),
            )
        )
    return projected


def _format_scale(scale: float) -> str:
    if scale >= 1.0:
        return f"{scale:g}:1"
    reciprocal = 1.0 / scale
    return f"1:{reciprocal:g}"


def _choose_scale(
    raw_views: dict[str, dict[str, Any]],
    factor: float,
    spec: dict[str, Any],
    exact_model_bounds: dict[str, dict[str, list[float]]] | None = None,
) -> float:
    max_width = 0.0
    max_height = 0.0
    for name, view in raw_views.items():
        if exact_model_bounds is not None and name in exact_model_bounds:
            exact = exact_model_bounds[name]
            width = (exact["x"][1] - exact["x"][0]) * factor
            height = (exact["y"][1] - exact["y"][0]) * factor
        else:
            xs = [x for line in [*view["visible"], *view["hidden"]] for x, _ in line]
            ys = [y for line in [*view["visible"], *view["hidden"]] for _, y in line]
            width = (max(xs) - min(xs)) * factor
            height = (max(ys) - min(ys)) * factor
        max_width = max(max_width, width)
        max_height = max(max_height, height)
    limit = min(
        float(spec["fit_width"]) / max(max_width, 1e-9),
        float(spec["fit_height"]) / max(max_height, 1e-9),
    )
    for candidate in _SCALE_CANDIDATES:
        if candidate <= limit + 1e-12:
            return candidate
    return max(limit, 1e-6)


def _layout_views(
    raw_views: dict[str, dict[str, Any]],
    factor: float,
    scale: float,
    spec: dict[str, Any],
    projected_circular_features: dict[str, list[dict[str, Any]]] | None = None,
    exact_model_bounds: dict[str, dict[str, list[float]]] | None = None,
) -> list[dict[str, Any]]:
    views: list[dict[str, Any]] = []
    projected_circular_features = projected_circular_features or {}
    for name, _label, _normal, _x_direction in _VIEW_DEFS:
        view = raw_views[name]
        lines = [*view["visible"], *view["hidden"]]
        all_x = [x * factor for line in lines for x, _ in line]
        all_y = [y * factor for line in lines for _, y in line]
        mid_x = (min(all_x) + max(all_x)) / 2.0
        mid_y = (min(all_y) + max(all_y)) / 2.0
        center_x, center_y = spec["slot_centers"][name]

        def transform(polyline: list[tuple[float, float]]) -> list[tuple[float, float]]:
            return [
                (center_x + (x * factor - mid_x) * scale, center_y + (y * factor - mid_y) * scale)
                for x, y in polyline
            ]

        outline = [transform(line) for line in view["visible"]]
        hidden = [transform(line) for line in view["hidden"]]
        if exact_model_bounds is not None and name in exact_model_bounds:
            exact = exact_model_bounds[name]
            exact_x = [value * factor for value in exact["x"]]
            exact_y = [value * factor for value in exact["y"]]
            bounds = {
                "x": [
                    round(center_x + (exact_x[0] - mid_x) * scale, 4),
                    round(center_x + (exact_x[1] - mid_x) * scale, 4),
                ],
                "y": [
                    round(center_y + (exact_y[0] - mid_y) * scale, 4),
                    round(center_y + (exact_y[1] - mid_y) * scale, 4),
                ],
            }
            model_bounds = {
                "x": [round(exact_x[0], 4), round(exact_x[1], 4)],
                "y": [round(exact_y[0], 4), round(exact_y[1], 4)],
            }
        else:
            sheet_x = [x for line in [*outline, *hidden] for x, _ in line]
            sheet_y = [y for line in [*outline, *hidden] for _, y in line]
            bounds = {
                "x": [round(min(sheet_x), 4), round(max(sheet_x), 4)],
                "y": [round(min(sheet_y), 4), round(max(sheet_y), 4)],
            }
            model_bounds = {
                "x": [round(min(all_x), 4), round(max(all_x), 4)],
                "y": [round(min(all_y), 4), round(max(all_y), 4)],
            }
        circular_groups: list[dict[str, Any]] = []
        for feature in projected_circular_features.get(name, []):
            center_sheet_x = center_x + (feature["center_raw"][0] * factor - mid_x) * scale
            center_sheet_y = center_y + (feature["center_raw"][1] * factor - mid_y) * scale
            radius_sheet = float(feature["radius_raw"]) * factor * scale
            diameter_mm = 2.0 * float(feature["radius_raw"]) * factor
            if (
                not math.isfinite(center_sheet_x)
                or not math.isfinite(center_sheet_y)
                or not math.isfinite(radius_sheet)
                or not math.isfinite(diameter_mm)
                or radius_sheet <= 1e-9
                or diameter_mm <= 1e-9
            ):
                continue
            group = next(
                (
                    item
                    for item in circular_groups
                    if abs(item["radius_sheet_mm"] - radius_sheet)
                    <= max(1e-6, radius_sheet * 1e-4)
                ),
                None,
            )
            if group is None:
                group = {
                    "diameter_mm": round(diameter_mm, 4),
                    "radius_sheet_mm": round(radius_sheet, 6),
                    "centers_sheet": [],
                    "centers_model_mm": [],
                    "count": 0,
                }
                circular_groups.append(group)
            group["centers_sheet"].append(
                [round(center_sheet_x, 4), round(center_sheet_y, 4)]
            )
            group["centers_model_mm"].append(
                [
                    round(float(feature["center_raw"][0]) * factor, 4),
                    round(float(feature["center_raw"][1]) * factor, 4),
                ]
            )
            group["count"] += 1
        for group in circular_groups:
            group["centers_sheet"].sort()
            group["centers_model_mm"].sort()
            group["representative_sheet"] = group["centers_sheet"][0]
        circular_groups.sort(key=lambda item: (-item["diameter_mm"], item["representative_sheet"]))
        views.append(
            {
                "name": name,
                "label": view["label"],
                "bounds_mm": bounds,
                "model_bounds_mm": model_bounds,
                "outline": outline,
                "hidden": hidden,
                "primitives": {"outline": len(outline), "hidden": len(hidden)},
                "circular_features": circular_groups,
            }
        )
    return views


def _title_block_rows(title_block: dict[str, str]) -> list[tuple[str, str]]:
    return [
        ("TITLE", title_block["title"]),
        ("DRAWING NO", title_block["drawing_number"]),
        ("REVISION", title_block["revision"]),
        ("SCALE", title_block["scale"]),
        ("UNITS", title_block["units"]),
        ("MATERIAL", title_block["material"]),
        ("PROJECT", title_block["project"]),
        ("APPROVED BY", title_block["approved_by"]),
        ("NOTES", title_block["notes"]),
        ("GENERAL TOL", title_block.get("general_tolerance", GENERAL_TOLERANCE_NOTE)),
        ("SHEET", title_block["sheet"]),
        ("SHEET SIZE", title_block["sheet_size"]),
        ("PROJECTION", title_block["projection"]),
        ("DATE", title_block["date"]),
    ]


def _fit_text_height(text: str, max_width_mm: float, base_height: float = 2.25) -> float:
    if not text:
        return base_height
    # DXF fallback font metrics are roughly one text height per character, so
    # use that conservative width for all three renderers to prevent overflow.
    available = max_width_mm / max(len(text), 1)
    return max(0.9, min(base_height, available))


def _callout_display_text(callout: dict[str, Any]) -> str:
    tolerance = callout.get("tolerance")
    return f"{callout['label']} {tolerance}" if tolerance else str(callout["label"])


def _circle_is_outline(
    diameter_mm: float, count: int, width_mm: float, height_mm: float
) -> bool:
    if count != 1:
        return False
    tolerance = max(1e-3, max(width_mm, height_mm) * 1e-5)
    return (
        abs(diameter_mm - width_mm) <= tolerance
        or abs(diameter_mm - height_mm) <= tolerance
    )


def _detect_bolt_circle(
    centers: list[list[float]], diameter_mm: float
) -> dict[str, Any] | None:
    count = len(centers)
    if count < 3:
        return None
    cx = sum(point[0] for point in centers) / count
    cy = sum(point[1] for point in centers) / count
    radii = [math.hypot(point[0] - cx, point[1] - cy) for point in centers]
    mean_radius = sum(radii) / count
    if mean_radius <= 1e-6:
        return None
    radius_tolerance = max(1e-4, mean_radius * 1e-3)
    if max(abs(radius - mean_radius) for radius in radii) > radius_tolerance:
        return None
    angles = sorted(
        math.atan2(point[1] - cy, point[0] - cx) % (2.0 * math.pi)
        for point in centers
    )
    gaps = [
        (angles[(index + 1) % count] - angles[index]) % (2.0 * math.pi)
        for index in range(count)
    ]
    expected_gap = 2.0 * math.pi / count
    gap_tolerance = max(1e-4, expected_gap * 1e-3)
    if any(abs(gap - expected_gap) > gap_tolerance for gap in gaps):
        return None
    return {
        "pcd_mm": round(2.0 * mean_radius, 4),
        "count": count,
        "hole_diameter_mm": round(diameter_mm, 4),
        "center_model_mm": [round(cx, 4), round(cy, 4)],
    }


def _build_hole_data(
    views: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[tuple[dict[str, Any], dict[str, Any] | None]]]:
    """Build hole-centre data and optional bolt-circle (PCD) metadata."""
    top = next(view for view in views if view["name"] == "top")
    top_model = top["model_bounds_mm"]
    x_min, x_max = float(top_model["x"][0]), float(top_model["x"][1])
    y_min, y_max = float(top_model["y"][0]), float(top_model["y"][1])
    width = x_max - x_min
    height = y_max - y_min
    hole_data: dict[str, Any] = {
        "datum": "LOWER-LEFT",
        "origin_mm": [round(x_min, 4), round(y_min, 4)],
        "holes": [],
        "groups": [],
        "pcd": [],
    }
    render_groups: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for group in top.get("circular_features", []):
        diameter = round(float(group["diameter_mm"]), 4)
        count = int(group["count"])
        centers_model = [
            [float(item[0]), float(item[1])]
            for item in group.get("centers_model_mm", [])
        ]
        if len(centers_model) != count:
            raise DrawingError("circular feature centre data does not match its count")
        if _circle_is_outline(diameter, count, width, height):
            continue
        sorted_centers = sorted(centers_model)
        pcd = _detect_bolt_circle(sorted_centers, diameter)
        pcd_entry: dict[str, Any] | None = None
        if pcd is not None:
            centers_sheet = [
                [float(item[0]), float(item[1])]
                for item in group.get("centers_sheet", [])
            ]
            if len(centers_sheet) == count:
                center_sheet_x = sum(item[0] for item in centers_sheet) / count
                center_sheet_y = sum(item[1] for item in centers_sheet) / count
                radius_sheet = (
                    sum(
                        math.hypot(item[0] - center_sheet_x, item[1] - center_sheet_y)
                        for item in centers_sheet
                    )
                    / count
                )
            else:
                center_sheet_x = 0.0
                center_sheet_y = 0.0
                radius_sheet = 0.0
            pcd_entry = {
                **pcd,
                "label": f"PCD DIA {pcd['pcd_mm']:.2f}",
                "center_datum_mm": [
                    round(pcd["center_model_mm"][0] - x_min, 4),
                    round(pcd["center_model_mm"][1] - y_min, 4),
                ],
                "center_sheet": [round(center_sheet_x, 4), round(center_sheet_y, 4)],
                "radius_sheet_mm": round(radius_sheet, 6),
            }
            hole_data["pcd"].append(pcd_entry)
        group_entry: dict[str, Any] = {
            "diameter_mm": diameter,
            "count": count,
        }
        if pcd_entry is not None:
            group_entry["pcd_mm"] = pcd_entry["pcd_mm"]
        hole_data["groups"].append(group_entry)
        for point in sorted_centers:
            hole_data["holes"].append(
                {
                    "tag": f"H{len(hole_data['holes']) + 1}",
                    "x_mm": round(point[0] - x_min, 4),
                    "y_mm": round(point[1] - y_min, 4),
                    "diameter_mm": diameter,
                }
            )
        render_groups.append((group, pcd_entry))
    return hole_data, render_groups


def _hole_center_lines(
    render_groups: list[tuple[dict[str, Any], dict[str, Any] | None]],
    *,
    width: float,
    height: float,
    border: float,
) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    low_x = border + 0.5
    high_x = width - border - 0.5
    low_y = border + 0.5
    high_y = height - border - 0.5
    for group, pcd_entry in render_groups:
        radius = float(group["radius_sheet_mm"])
        half = max(radius + 1.2, 2.2)
        for center in group.get("centers_sheet", []):
            cx, cy = float(center[0]), float(center[1])
            lines.append(
                {
                    "layer": "CENTER",
                    "closed": False,
                    "points": [
                        (max(low_x, cx - half), cy),
                        (min(high_x, cx + half), cy),
                    ],
                }
            )
            lines.append(
                {
                    "layer": "CENTER",
                    "closed": False,
                    "points": [
                        (cx, max(low_y, cy - half)),
                        (cx, min(high_y, cy + half)),
                    ],
                }
            )
        if pcd_entry is not None and float(pcd_entry["radius_sheet_mm"]) > 1e-6:
            cx, cy = (float(value) for value in pcd_entry["center_sheet"])
            radius_sheet = float(pcd_entry["radius_sheet_mm"])
            points = [
                (
                    cx + radius_sheet * math.cos(2.0 * math.pi * index / 64.0),
                    cy + radius_sheet * math.sin(2.0 * math.pi * index / 64.0),
                )
                for index in range(64)
            ]
            lines.append(
                {
                    "layer": "CENTER",
                    "closed": True,
                    "points": points,
                }
            )
    return lines


def _build_hole_table(
    hole_data: dict[str, Any],
    views: list[dict[str, Any]],
    spec: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    holes = hole_data.get("holes", [])
    if not holes:
        return [], []
    border = float(spec["border"])
    title_x0 = float(spec["title_x0"])
    x0 = border + 4.0
    y0 = border + 4.0
    max_x = title_x0 - 4.0
    front = next(view for view in views if view["name"] == "front")
    max_y = float(front["bounds_mm"]["y"][0]) - 4.0
    available_width = max_x - x0
    available_height = max_y - y0
    if available_width < 72.0 or available_height < 10.0:
        return [], []
    pcds = hole_data.get("pcd", [])
    desired_lines = 3 + len(holes) + len(pcds)
    row_height = min(3.4, max(2.2, available_height / desired_lines))
    max_rows = max(0, int(available_height / row_height) - 3 - len(pcds))
    if max_rows <= 0:
        return [], []
    visible_holes = holes[:max_rows]
    overflow = len(holes) - len(visible_holes)
    total_lines = 2 + len(visible_holes) + (1 if overflow else 0) + len(pcds)
    if total_lines * row_height > available_height:
        row_height = available_height / total_lines
    text_height = round(max(0.9, min(1.9, row_height * 0.62)), 3)
    lines: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []
    cursor = max_y

    def add_text(text: str, x: float, y: float, *, anchor: str = "start") -> None:
        texts.append(
            {
                "text": text,
                "x": round(x, 4),
                "y": round(y, 4),
                "height": text_height,
                "layer": "TABLE",
                "anchor": anchor,
            }
        )

    add_text("HOLE TABLE (MM) - DATUM LOWER-LEFT", x0, cursor - text_height)
    cursor -= row_height
    for label, offset in (("TAG", 0.0), ("X", 14.0), ("Y", 38.0), ("DIA", 62.0)):
        add_text(label, x0 + offset, cursor - text_height)
    lines.append(
        {
            "layer": "TABLE",
            "closed": False,
            "points": [
                (x0, cursor - text_height - 0.45),
                (min(max_x, x0 + 82.0), cursor - text_height - 0.45),
            ],
        }
    )
    cursor -= row_height
    for hole in visible_holes:
        add_text(str(hole["tag"]), x0, cursor - text_height)
        add_text(f"{float(hole['x_mm']):.2f}", x0 + 14.0, cursor - text_height)
        add_text(f"{float(hole['y_mm']):.2f}", x0 + 38.0, cursor - text_height)
        add_text(f"{float(hole['diameter_mm']):.2f}", x0 + 62.0, cursor - text_height)
        cursor -= row_height
    if overflow:
        add_text(f"+ {overflow} MORE HOLES (SEE MODEL)", x0, cursor - text_height)
        cursor -= row_height
    for pcd_entry in pcds:
        add_text(
            f"{pcd_entry['label']} ({pcd_entry['count']}X DIA {float(pcd_entry['hole_diameter_mm']):.2f})",
            x0,
            cursor - text_height,
        )
        cursor -= row_height
    return lines, texts


def _build_callouts(views: list[dict[str, Any]], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Build deterministic diameter callout positions for circular features."""
    width = float(spec["width"])
    height = float(spec["height"])
    margin = float(spec["border"]) + 4.0
    angles = (
        45.0,
        135.0,
        225.0,
        315.0,
        30.0,
        150.0,
        210.0,
        330.0,
        60.0,
        120.0,
        240.0,
        300.0,
    )
    callouts: list[dict[str, Any]] = []
    angle_index = 0
    for view in views:
        features = sorted(
            view.get("circular_features", []),
            key=lambda item: (
                -float(item["diameter_mm"]),
                item["representative_sheet"][0],
                item["representative_sheet"][1],
            ),
        )
        for feature in features:
            angle = angles[angle_index % len(angles)]
            angle_index += 1
            radians = math.radians(angle)
            dx = math.cos(radians)
            dy = math.sin(radians)
            center_x, center_y = (float(value) for value in feature["representative_sheet"])
            radius = float(feature["radius_sheet_mm"])
            edge = (
                round(center_x + radius * dx, 4),
                round(center_y + radius * dy, 4),
            )
            gap = max(6.0, min(14.0, 4.0 + radius * 0.2))
            text_x = center_x + (radius + gap) * dx
            text_y = center_y + (radius + gap) * dy
            count = int(feature["count"])
            diameter = float(feature["diameter_mm"])
            label = f"{count}X DIA {diameter:.2f}" if count > 1 else f"DIA {diameter:.2f}"
            text_height = 2.4
            estimated_width = 0.58 * text_height * len(label)
            anchor = "start" if dx >= 0.0 else "end"
            if anchor == "start":
                if text_x + estimated_width > width - margin:
                    anchor = "end"
                if text_x > width - margin:
                    text_x = width - margin
                if text_x < margin:
                    text_x = margin
            else:
                if text_x - estimated_width < margin:
                    anchor = "start"
                if text_x < margin:
                    text_x = margin
                if text_x > width - margin:
                    text_x = width - margin
            text_y = min(max(text_y, margin), height - margin)
            callouts.append(
                {
                    "view": view["name"],
                    "label": label,
                    "kind": "diameter",
                    "orientation": "diameter",
                    "measurement_mm": round(diameter, 4),
                    "diameter_mm": round(diameter, 4),
                    "radius_mm": round(diameter / 2.0, 4),
                    "count": count,
                    "center_sheet": [round(center_x, 4), round(center_y, 4)],
                    "radius_sheet_mm": round(radius, 6),
                    "angle": angle,
                    "leader": [edge, [round(text_x, 4), round(text_y, 4)]],
                    "text_point": [round(text_x, 4), round(text_y, 4)],
                    "anchor": anchor,
                    "height": text_height,
                }
            )
    return callouts


def _build_sheet(
    raw_views: dict[str, dict[str, Any]],
    title_block: dict[str, str],
    sheet_size: str = "A3",
    unit_factor: float = 1000.0,
    projected_circular_features: dict[str, list[dict[str, Any]]] | None = None,
    exact_model_bounds: dict[str, dict[str, list[float]]] | None = None,
    dimension_tolerances: dict[str, str] | None = None,
) -> dict[str, Any]:
    spec = _sheet_spec(sheet_size)
    if not math.isfinite(unit_factor) or unit_factor <= 0.0:
        raise DrawingError("STEP length unit factor must be finite and positive")
    factor = float(unit_factor)
    scale = _choose_scale(raw_views, factor, spec, exact_model_bounds)
    title_block = {
        **title_block,
        "scale": _format_scale(scale),
        "units": "mm",
        "sheet": "1 OF 1",
        "sheet_size": spec["sheet_size"],
        "projection": "THIRD ANGLE",
    }
    views = _layout_views(
        raw_views,
        factor,
        scale,
        spec,
        projected_circular_features,
        exact_model_bounds,
    )
    callouts = _build_callouts(views, spec)
    hole_data, render_groups = _build_hole_data(views)
    border = float(spec["border"])
    width = float(spec["width"])
    height = float(spec["height"])
    title_x0 = float(spec["title_x0"])
    title_y0 = float(spec["title_y0"])
    title_x1 = float(spec["title_x1"])
    title_y1 = float(spec["title_y1"])
    title_label_x = float(spec["title_label_x"])

    sheet_lines: list[dict[str, Any]] = [
        {
            "layer": "BORDER",
            "closed": True,
            "points": [
                (border, border),
                (width - border, border),
                (width - border, height - border),
                (border, height - border),
            ],
        },
        {
            "layer": "BORDER",
            "closed": True,
            "points": [
                (title_x0, title_y0),
                (title_x1, title_y0),
                (title_x1, title_y1),
                (title_x0, title_y1),
            ],
        },
        {
            "layer": "BORDER",
            "closed": False,
            "points": [(title_label_x, title_y0), (title_label_x, title_y1)],
        },
    ]
    sheet_lines.extend(
        _hole_center_lines(render_groups, width=width, height=height, border=border)
    )
    rows = _title_block_rows(title_block)
    row_height = (title_y1 - title_y0) / len(rows)
    base_text_height = 1.8 if sheet_size == "A4" else 2.0
    row_text_height = round(min(base_text_height, max(1.0, row_height * 0.5)), 3)
    baseline_offset = max(0.6, row_height * 0.16)
    for index in range(1, len(rows)):
        y = title_y1 - index * row_height
        sheet_lines.append(
            {
                "layer": "BORDER",
                "closed": False,
                "points": [(title_x0, y), (title_x1, y)],
            }
        )

    texts: list[dict[str, Any]] = []
    value_width = max(title_x1 - title_label_x - 4.0, 1.0)
    for index, (label, value) in enumerate(rows):
        top = title_y1 - index * row_height
        baseline = top - row_height + baseline_offset
        texts.append(
            {
                "text": label,
                "x": title_x0 + 2.0,
                "y": baseline,
                "height": row_text_height,
                "layer": "TITLE",
                "anchor": "start",
            }
        )
        texts.append(
            {
                "text": value,
                "x": title_label_x + 2.0,
                "y": baseline,
                "height": round(_fit_text_height(value, value_width, row_text_height), 3),
                "layer": "TITLE",
                "anchor": "start",
            }
        )

    for view in views:
        b = view["bounds_mm"]
        texts.append(
            {
                "text": view["label"],
                "x": round((b["x"][0] + b["x"][1]) / 2.0, 4),
                "y": round(b["y"][0] - 8.0, 4),
                "height": 3.0,
                "layer": "TITLE",
                "anchor": "middle",
            }
        )

    top_view = next(view for view in views if view["name"] == "top")
    for pcd_entry in hole_data.get("pcd", []):
        pcd_text = f"{pcd_entry['label']} ({pcd_entry['count']}X)"
        pcd_height = 2.4
        estimated_width = 0.58 * pcd_height * len(pcd_text)
        pcd_x = float(top_view["bounds_mm"]["x"][1]) + 4.0
        if pcd_x + estimated_width > width - border - 2.0:
            pcd_x = max(border + 2.0, float(top_view["bounds_mm"]["x"][1]) - estimated_width - 4.0)
        pcd_y = min(
            height - border - 2.0,
            float(top_view["bounds_mm"]["y"][1]) + 4.0,
        )
        texts.append(
            {
                "text": pcd_text,
                "x": round(pcd_x, 4),
                "y": round(pcd_y, 4),
                "height": pcd_height,
                "layer": "DIM",
                "anchor": "start",
            }
        )

    table_lines, table_texts = _build_hole_table(hole_data, views, spec)
    sheet_lines.extend(table_lines)
    texts.extend(table_texts)

    bounds_by_name = {view["name"]: view["bounds_mm"] for view in views}
    model_by_name = {view["name"]: view["model_bounds_mm"] for view in views}
    front = bounds_by_name["front"]
    top = bounds_by_name["top"]
    right = bounds_by_name["right"]
    front_model = model_by_name["front"]
    top_model = model_by_name["top"]
    right_model = model_by_name["right"]
    dimensions: list[dict[str, Any]] = [
        {
            "view": "front",
            "label": "FRONT WIDTH",
            "orientation": "horizontal",
            "p1": [front["x"][0], front["y"][0]],
            "p2": [front["x"][1], front["y"][0]],
            "base": [round((front["x"][0] + front["x"][1]) / 2.0, 4), round(front["y"][0] - 15.0, 4)],
            "angle": 0,
            "measurement_mm": round(front_model["x"][1] - front_model["x"][0], 4),
        },
        {
            "view": "front",
            "label": "FRONT HEIGHT",
            "orientation": "vertical",
            "p1": [front["x"][0], front["y"][0]],
            "p2": [front["x"][0], front["y"][1]],
            "base": [round(front["x"][0] - 8.0, 4), round((front["y"][0] + front["y"][1]) / 2.0, 4)],
            "angle": 90,
            "measurement_mm": round(front_model["y"][1] - front_model["y"][0], 4),
        },
        {
            "view": "top",
            "label": "TOP WIDTH",
            "orientation": "horizontal",
            "p1": [top["x"][0], top["y"][1]],
            "p2": [top["x"][1], top["y"][1]],
            "base": [round((top["x"][0] + top["x"][1]) / 2.0, 4), round(top["y"][1] + 8.0, 4)],
            "angle": 0,
            "measurement_mm": round(top_model["x"][1] - top_model["x"][0], 4),
        },
        {
            "view": "top",
            "label": "TOP HEIGHT",
            "orientation": "vertical",
            "p1": [top["x"][1], top["y"][0]],
            "p2": [top["x"][1], top["y"][1]],
            "base": [round(top["x"][1] + 8.0, 4), round((top["y"][0] + top["y"][1]) / 2.0, 4)],
            "angle": 90,
            "measurement_mm": round(top_model["y"][1] - top_model["y"][0], 4),
        },
        {
            "view": "right",
            "label": "RIGHT WIDTH",
            "orientation": "horizontal",
            "p1": [right["x"][0], right["y"][0]],
            "p2": [right["x"][1], right["y"][0]],
            "base": [round((right["x"][0] + right["x"][1]) / 2.0, 4), round(right["y"][0] - 15.0, 4)],
            "angle": 0,
            "measurement_mm": round(right_model["x"][1] - right_model["x"][0], 4),
        },
        {
            "view": "right",
            "label": "RIGHT HEIGHT",
            "orientation": "vertical",
            "p1": [right["x"][1], right["y"][0]],
            "p2": [right["x"][1], right["y"][1]],
            "base": [round(right["x"][1] + 8.0, 4), round((right["y"][0] + right["y"][1]) / 2.0, 4)],
            "angle": 90,
            "measurement_mm": round(right_model["y"][1] - right_model["y"][0], 4),
        },
    ]
    tolerance_map = dict(dimension_tolerances or {})
    if tolerance_map:
        known_labels = {dim["label"] for dim in dimensions} | {
            callout["label"] for callout in callouts
        }
        unknown = sorted(set(tolerance_map) - known_labels)
        if unknown:
            raise DrawingError(
                "dimension_tolerances target unknown dimension(s): "
                + ", ".join(unknown)
            )
        for dim in dimensions:
            tolerance = tolerance_map.get(dim["label"])
            if tolerance:
                dim["tolerance"] = tolerance
        for callout in callouts:
            tolerance = tolerance_map.get(callout["label"])
            if tolerance:
                callout["tolerance"] = tolerance
    return {
        "title_block": title_block,
        "sheet_size": spec["sheet_size"],
        "sheet_width_mm": width,
        "sheet_height_mm": height,
        "views": views,
        "sheet_lines": sheet_lines,
        "texts": texts,
        "dimensions": dimensions,
        "callouts": callouts,
        "holes": hole_data,
        "paper_space_layout": PAPER_SPACE_LAYOUT,
        "unit_factor": factor,
        "scale": scale,
    }


def _dimension_primitives(dim: dict[str, Any]) -> tuple[list[tuple[tuple[float, float], tuple[float, float]]], dict[str, Any]]:
    p1, p2, base = dim["p1"], dim["p2"], dim["base"]
    measurement_text = f"{dim['measurement_mm']:.2f}"
    if dim.get("tolerance"):
        measurement_text = f"{measurement_text} {dim['tolerance']}"
    lines: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if dim["orientation"] == "horizontal":
        x1, x2 = p1[0], p2[0]
        y_dim = base[1]
        sign = -1.0 if y_dim < p1[1] else 1.0
        lines.append(((x1, p1[1]), (x1, y_dim + sign * 1.5)))
        lines.append(((x2, p2[1]), (x2, y_dim + sign * 1.5)))
        lines.append(((x1, y_dim), (x2, y_dim)))
        for x_pos in (x1, x2):
            direction = 1.0 if x_pos == x1 else -1.0
            lines.append(((x_pos, y_dim), (x_pos + direction * 2.2, y_dim + 0.8)))
            lines.append(((x_pos, y_dim), (x_pos + direction * 2.2, y_dim - 0.8)))
        text = {
            "text": measurement_text,
            "x": round((x1 + x2) / 2.0, 4),
            "y": round(y_dim + 1.2, 4),
            "height": 2.4,
            "layer": "DIM",
            "anchor": "middle",
        }
    else:
        y1, y2 = p1[1], p2[1]
        x_dim = base[0]
        sign = -1.0 if x_dim < p1[0] else 1.0
        lines.append(((p1[0], y1), (x_dim + sign * 1.5, y1)))
        lines.append(((p2[0], y2), (x_dim + sign * 1.5, y2)))
        lines.append(((x_dim, y1), (x_dim, y2)))
        for y_pos in (y1, y2):
            direction = 1.0 if y_pos == y1 else -1.0
            lines.append(((x_dim, y_pos), (x_dim + 0.8, y_pos + direction * 2.2)))
            lines.append(((x_dim, y_pos), (x_dim - 0.8, y_pos + direction * 2.2)))
        text = {
            "text": measurement_text,
            "x": round(x_dim - 1.2, 4),
            "y": round((y1 + y2) / 2.0, 4),
            "height": 2.4,
            "layer": "DIM",
            "anchor": "end",
        }
    return lines, text


def _svg_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _render_svg(sheet: dict[str, Any]) -> str:
    w = float(sheet["sheet_width_mm"])
    h = float(sheet["sheet_height_mm"])
    styles = {
        "OUTLINE": 'stroke="#000000" stroke-width="0.35" fill="none" stroke-linejoin="round" stroke-linecap="round"',
        "HIDDEN": 'stroke="#555555" stroke-width="0.20" fill="none" stroke-dasharray="2.5 1.8" stroke-linejoin="round" stroke-linecap="round"',
        "BORDER": 'stroke="#000000" stroke-width="0.45" fill="none" stroke-linejoin="round"',
        "TITLE": 'stroke="#000000" stroke-width="0.25" fill="none" stroke-linejoin="round"',
        "DIM": 'stroke="#1a4d8f" stroke-width="0.20" fill="none" stroke-linejoin="round"',
        "CENTER": 'stroke="#8a1c1c" stroke-width="0.18" fill="none" stroke-dasharray="4 1.2 0.8 1.2" stroke-linejoin="round"',
        "TABLE": 'stroke="#000000" stroke-width="0.20" fill="none" stroke-linejoin="round"',
    }
    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:g}mm" height="{h:g}mm" viewBox="0 0 {w:g} {h:g}">',
        f'<rect x="0" y="0" width="{w:g}" height="{h:g}" fill="#ffffff"/>',
    ]

    def polyline(points: list[tuple[float, float]], layer: str, closed: bool) -> None:
        if len(points) < 2:
            return
        coords = [f"{x:.4f} {h - y:.4f}" for x, y in points]
        path = "M " + " L ".join(coords) + (" Z" if closed else "")
        parts.append(f'<path d="{path}" {styles.get(layer, styles["OUTLINE"])} />')

    for line in sheet["sheet_lines"]:
        polyline(line["points"], line["layer"], bool(line["closed"]))
    for view in sheet["views"]:
        for line in view["outline"]:
            polyline(line, "OUTLINE", False)
        for line in view["hidden"]:
            polyline(line, "HIDDEN", False)

    all_texts = list(sheet["texts"])
    for dim in sheet["dimensions"]:
        dim_lines, dim_text = _dimension_primitives(dim)
        for p1, p2 in dim_lines:
            polyline([p1, p2], "DIM", False)
        all_texts.append(dim_text)
    for callout in sheet.get("callouts", []):
        leader = callout["leader"]
        polyline([leader[0], leader[1]], "DIM", False)
        all_texts.append(
            {
                "text": _callout_display_text(callout),
                "x": float(callout["text_point"][0]),
                "y": float(callout["text_point"][1]),
                "height": float(callout["height"]),
                "layer": "DIM",
                "anchor": callout["anchor"],
            }
        )

    for text in all_texts:
        anchor = text.get("anchor", "start")
        parts.append(
            f'<text x="{text["x"]:.4f}" y="{h - text["y"]:.4f}" '
            f'font-family="Helvetica, Arial, sans-serif" font-size="{text["height"]:g}" '
            f'text-anchor="{anchor}" fill="#000000" stroke="none">{_svg_escape(text["text"])}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _render_pdf(sheet: dict[str, Any]) -> bytes:
    width_pt = float(sheet["sheet_width_mm"]) * PT_PER_MM
    height_pt = float(sheet["sheet_height_mm"]) * PT_PER_MM
    commands: list[str] = [f"q 1 1 1 rg 0 0 {width_pt:.3f} {height_pt:.3f} re f Q"]
    colors = {
        "OUTLINE": (0.0, 0.0, 0.0, 0.35),
        "HIDDEN": (0.33, 0.33, 0.33, 0.20),
        "BORDER": (0.0, 0.0, 0.0, 0.45),
        "TITLE": (0.0, 0.0, 0.0, 0.25),
        "DIM": (0.10, 0.30, 0.56, 0.20),
        "CENTER": (0.54, 0.11, 0.11, 0.18),
        "TABLE": (0.0, 0.0, 0.0, 0.20),
    }

    def polyline(points: list[tuple[float, float]], layer: str, closed: bool) -> None:
        if len(points) < 2:
            return
        red, green, blue, line_width = colors.get(layer, colors["OUTLINE"])
        commands.append("q")
        commands.append(f"{red:.3f} {green:.3f} {blue:.3f} RG {line_width * PT_PER_MM:.3f} w 1 J 1 j")
        if layer == "HIDDEN":
            commands.append(f"[{2.5 * PT_PER_MM:.3f} {1.8 * PT_PER_MM:.3f}] 0 d")
        x0, y0 = points[0]
        commands.append(f"{x0 * PT_PER_MM:.3f} {y0 * PT_PER_MM:.3f} m")
        for x, y in points[1:]:
            commands.append(f"{x * PT_PER_MM:.3f} {y * PT_PER_MM:.3f} l")
        if closed:
            commands.append("h")
        commands.append("S Q")

    for line in sheet["sheet_lines"]:
        polyline(line["points"], line["layer"], bool(line["closed"]))
    for view in sheet["views"]:
        for line in view["outline"]:
            polyline(line, "OUTLINE", False)
        for line in view["hidden"]:
            polyline(line, "HIDDEN", False)

    all_texts = list(sheet["texts"])
    for dim in sheet["dimensions"]:
        dim_lines, dim_text = _dimension_primitives(dim)
        for p1, p2 in dim_lines:
            polyline([p1, p2], "DIM", False)
        all_texts.append(dim_text)
    for callout in sheet.get("callouts", []):
        leader = callout["leader"]
        polyline([leader[0], leader[1]], "DIM", False)
        all_texts.append(
            {
                "text": _callout_display_text(callout),
                "x": float(callout["text_point"][0]),
                "y": float(callout["text_point"][1]),
                "height": float(callout["height"]),
                "layer": "DIM",
                "anchor": callout["anchor"],
            }
        )

    for text in all_texts:
        height = float(text["height"])
        x = float(text["x"])
        y = float(text["y"])
        anchor = text.get("anchor", "start")
        if anchor == "middle":
            x -= 0.52 * height * len(text["text"])
        elif anchor == "end":
            x -= 0.55 * height * len(text["text"])
        font_size_pt = height * PT_PER_MM
        commands.append(
            f"BT /F1 {font_size_pt:.3f} Tf 1 0 0 1 {x * PT_PER_MM:.3f} {y * PT_PER_MM:.3f} Tm "
            f"({_pdf_escape(text['text'])}) Tj ET"
        )
    content = "\n".join(commands).encode("ascii")
    title_block = sheet["title_block"]
    pdf_title = _pdf_escape(f"{title_block['title']} - {title_block['drawing_number']}")
    pdf_subject = _pdf_escape(f"Revision {title_block['revision']} - {title_block['material']}")
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.3f} {height_pt:.3f}] "
            "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ).encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"\nendstream",
        (
            f"<< /Title ({pdf_title}) /Author (AeroForge) "
            f"/Subject ({pdf_subject}) /Creator (AeroForge drawing_adapter) >>"
        ).encode("ascii"),
    ]
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(output)


def _render_dxf(sheet: dict[str, Any], path: Path) -> None:
    import ezdxf
    from ezdxf.enums import TextEntityAlignment

    previous_fixed_meta = getattr(ezdxf.options, "write_fixed_meta_data_for_testing", False)
    ezdxf.options.write_fixed_meta_data_for_testing = True
    try:
        doc = ezdxf.new("R2018", setup=True)
        doc.units = ezdxf.units.MM
        doc.header["$INSUNITS"] = 4
        doc.header["$MEASUREMENT"] = 1
        if "DASHED" not in doc.linetypes:
            doc.linetypes.add("DASHED", pattern=[0.6, 0.3, -0.2], description="Dashed __ __ __")
        if "CENTER" not in doc.linetypes:
            doc.linetypes.add(
                "CENTER",
                pattern=[1.0, 0.5, -0.2, 0.1, -0.2],
                description="Center ____ _ ____ _",
            )
        layer_definitions = (
            ("OUTLINE", 7, "Continuous"),
            ("HIDDEN", 8, "DASHED"),
            ("DIM", 3, "Continuous"),
            ("TITLE", 2, "Continuous"),
            ("BORDER", 7, "Continuous"),
            ("CENTER", 1, "CENTER"),
            ("TABLE", 7, "Continuous"),
        )
        for name, color, linetype in layer_definitions:
            if name in doc.layers:
                layer = doc.layers.get(name)
                layer.dxf.color = color
                layer.dxf.linetype = linetype
            else:
                doc.layers.add(name, color=color, linetype=linetype)
        if "AERO" not in doc.dimstyles:
            doc.dimstyles.new(
                "AERO",
                dxfattribs={
                    "dimtxt": 2.5,
                    "dimasz": 2.5,
                    "dimexo": 1.0,
                    "dimexe": 1.5,
                    "dimgap": 0.8,
                    "dimtad": 1,
                    "dimdec": 2,
                    "dimlfac": 1.0 / float(sheet["scale"]),
                    "dimclrd": 3,
                    "dimclre": 3,
                    "dimclrt": 3,
                },
            )
        msp = doc.modelspace()
        for line in sheet["sheet_lines"]:
            msp.add_lwpolyline(
                line["points"],
                close=bool(line["closed"]),
                dxfattribs={"layer": line["layer"]},
            )
        for view in sheet["views"]:
            for points in view["outline"]:
                msp.add_lwpolyline(points, close=False, dxfattribs={"layer": "OUTLINE"})
            for points in view["hidden"]:
                msp.add_lwpolyline(
                    points,
                    close=False,
                    dxfattribs={"layer": "HIDDEN", "linetype": "DASHED"},
                )
        for text in sheet["texts"]:
            entity = msp.add_text(
                text["text"],
                height=float(text["height"]),
                dxfattribs={"layer": text["layer"], "style": "Standard"},
            )
            alignment = (
                TextEntityAlignment.MIDDLE_CENTER
                if text.get("anchor") == "middle"
                else TextEntityAlignment.LEFT
            )
            entity.set_placement((float(text["x"]), float(text["y"])), align=alignment)
        for dim in sheet["dimensions"]:
            linear_kwargs: dict[str, Any] = {
                "base": tuple(dim["base"]),
                "p1": tuple(dim["p1"]),
                "p2": tuple(dim["p2"]),
                "angle": float(dim["angle"]),
                "dimstyle": "AERO",
                "dxfattribs": {"layer": "DIM"},
            }
            if dim.get("tolerance"):
                linear_kwargs["text"] = f"<> {dim['tolerance']}"
            dimension = msp.add_linear_dim(**linear_kwargs)
            dimension.render()
        for callout in sheet.get("callouts", []):
            count = int(callout["count"])
            dimension_text = "<>" if count <= 1 else f"{count}X <>"
            if callout.get("tolerance"):
                dimension_text = f"{dimension_text} {callout['tolerance']}"
            dimension = msp.add_diameter_dim(
                center=tuple(callout["center_sheet"]),
                radius=float(callout["radius_sheet_mm"]),
                angle=float(callout["angle"]),
                dimstyle="AERO",
                text=dimension_text,
                dxfattribs={"layer": "DIM"},
            )
            dimension.render()
        sheet_width = float(sheet["sheet_width_mm"])
        sheet_height = float(sheet["sheet_height_mm"])
        paper_layout = doc.layouts.new(PAPER_SPACE_LAYOUT)
        paper_layout.page_setup(
            size=(sheet_width, sheet_height),
            margins=(0.0, 0.0, 0.0, 0.0),
            units="mm",
        )
        paper_layout.add_viewport(
            center=(sheet_width / 2.0, sheet_height / 2.0),
            size=(sheet_width, sheet_height),
            view_center_point=(sheet_width / 2.0, sheet_height / 2.0),
            view_height=sheet_height,
        )
        doc.saveas(str(path))
    finally:
        ezdxf.options.write_fixed_meta_data_for_testing = previous_fixed_meta


def _validate_rendered_outputs(
    svg_path: Path,
    dxf_path: Path,
    pdf_path: Path,
    expected_dims: int,
    *,
    expected_circular_dims: int = 0,
    callout_labels: list[str] | tuple[str, ...] = (),
    sheet_width_mm: float,
    sheet_height_mm: float,
) -> None:
    for path in (svg_path, dxf_path, pdf_path):
        if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
            raise DrawingError(f"drawing output is missing or empty: {path.name}")
    try:
        svg_root = ET.parse(svg_path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise DrawingError(f"drawing SVG is malformed: {exc}") from exc
    if not str(svg_root.tag).endswith("svg"):
        raise DrawingError("drawing SVG has an invalid root element")
    svg_text = svg_path.read_text(encoding="utf-8")
    pdf = pdf_path.read_bytes()
    if not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF"):
        raise DrawingError("drawing PDF has an invalid header or footer")
    for label in callout_labels:
        if _svg_escape(label) not in svg_text:
            raise DrawingError(f"drawing SVG is missing circular callout {label!r}")
        if _pdf_escape(label).encode("ascii", errors="replace") not in pdf:
            raise DrawingError(f"drawing PDF is missing circular callout {label!r}")
    try:
        import ezdxf

        doc = ezdxf.readfile(str(dxf_path))
    except Exception as exc:  # noqa: BLE001 - any parser failure fails closed
        raise DrawingError(f"drawing DXF is malformed: {exc}") from exc
    if int(doc.header.get("$INSUNITS", 0)) != 4:
        raise DrawingError("drawing DXF must declare millimetre units")
    if int(doc.header.get("$MEASUREMENT", 0)) != 1:
        raise DrawingError("drawing DXF must declare metric measurement")
    layer_names = {layer.dxf.name for layer in doc.layers}
    required_layers = {"OUTLINE", "HIDDEN", "DIM", "TITLE", "BORDER", "CENTER", "TABLE"}
    if not required_layers <= layer_names:
        raise DrawingError("drawing DXF is missing required layers")
    dimensions = list(doc.modelspace().query("DIMENSION"))
    if len(dimensions) != expected_dims:
        raise DrawingError(
            f"drawing DXF has {len(dimensions)} native dimensions; expected {expected_dims}"
        )
    circular_dimensions = [
        entity for entity in dimensions if int(entity.dimtype) in (3, 4)
    ]
    if len(circular_dimensions) != expected_circular_dims:
        raise DrawingError(
            f"drawing DXF has {len(circular_dimensions)} native circular dimensions; "
            f"expected {expected_circular_dims}"
        )
    if PAPER_SPACE_LAYOUT not in doc.layouts:
        raise DrawingError(
            f"drawing DXF is missing paper-space layout {PAPER_SPACE_LAYOUT!r}"
        )
    paper_layout = doc.layouts.get(PAPER_SPACE_LAYOUT)
    layout_attrs = paper_layout.dxf_layout.dxf
    tolerance = 1e-6
    try:
        paper_width = float(layout_attrs.get("paper_width"))
        paper_height = float(layout_attrs.get("paper_height"))
        margins = (
            float(layout_attrs.get("left_margin")),
            float(layout_attrs.get("right_margin")),
            float(layout_attrs.get("top_margin")),
            float(layout_attrs.get("bottom_margin")),
        )
        paper_units = int(layout_attrs.get("plot_paper_units"))
        plot_rotation = int(layout_attrs.get("plot_rotation", 0))
    except (TypeError, ValueError) as exc:
        raise DrawingError("drawing DXF paper-space layout has invalid page setup") from exc
    if (
        abs(paper_width - float(sheet_width_mm)) > tolerance
        or abs(paper_height - float(sheet_height_mm)) > tolerance
    ):
        raise DrawingError(
            "drawing DXF paper-space size does not match the selected sheet size"
        )
    if paper_units != 1:
        raise DrawingError("drawing DXF paper-space layout must use millimetre units")
    if any(abs(margin) > tolerance for margin in margins):
        raise DrawingError("drawing DXF paper-space layout margins must be zero")
    if plot_rotation != 0:
        raise DrawingError("drawing DXF paper-space layout must not be rotated")
    expected_center = (float(sheet_width_mm) / 2.0, float(sheet_height_mm) / 2.0)
    viewport_ok = False
    for viewport in paper_layout.viewports():
        try:
            if int(viewport.dxf.get("status", 0)) <= 0:
                continue
            center = viewport.dxf.center
            view_center = viewport.dxf.view_center_point
            width = float(viewport.dxf.width)
            height = float(viewport.dxf.height)
            view_height = float(viewport.dxf.view_height)
        except (TypeError, ValueError, AttributeError):
            continue
        if (
            abs(float(center.x) - expected_center[0]) <= tolerance
            and abs(float(center.y) - expected_center[1]) <= tolerance
            and abs(float(view_center.x) - expected_center[0]) <= tolerance
            and abs(float(view_center.y) - expected_center[1]) <= tolerance
            and abs(width - float(sheet_width_mm)) <= tolerance
            and abs(height - float(sheet_height_mm)) <= tolerance
            and abs(view_height - float(sheet_height_mm)) <= tolerance
        ):
            viewport_ok = True
            break
    if not viewport_ok:
        raise DrawingError(
            "drawing DXF paper-space layout is missing a viewport for the full sheet"
        )


def _remove_drawing_outputs(out_path: Path) -> None:
    for name in (
        "drawing.svg",
        "drawing.dxf",
        "drawing.pdf",
        "drawing.json",
        "drawing.dwg",
    ):
        stale = out_path / name
        if stale.is_symlink() or stale.is_file():
            stale.unlink()


def generate_drawings(
    step_path: Path,
    outdir: Path,
    *,
    title: str = "AEROFORGE PART",
    drawing_number: str = "AF-001",
    revision: str = "A",
    material: str = "NOT SPECIFIED",
    project: str = DEFAULT_PROJECT,
    approved_by: str = DEFAULT_APPROVED_BY,
    notes: str = DEFAULT_NOTES,
    sheet_size: str = "A3",
    dwg_converter: str | os.PathLike[str] | Callable[[Path, Path], Any] | None = None,
    drawing_date: str | None = None,
    dimension_tolerances: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Generate an A0, A1, A2, A3, or A4 engineering drawing sheet from a STEP file.

    Returns the payload written to ``drawing.json``. All failures raise
    ``ValueError`` (specifically ``DrawingError``) before or during output so
    callers can fail closed. Full circular STEP edges appear as native diameter
    dimensions and SVG/PDF callouts. Overall dimensions use exact B-rep bounds;
    hole centres, general tolerance and optional per-dimension tolerances are
    included in the sheet. The title-block date uses ``drawing_date``, then the
    ``AEROFORGE_DRAWING_DATE`` environment override, then today's date. DWG is
    generated only when a licensed converter is configured through
    ``dwg_converter`` or ``AEROFORGE_DWG_CONVERTER``.
    """
    try:
        source_path = Path(step_path)
        out_path = Path(outdir)
    except TypeError as exc:
        raise DrawingError("step_path and outdir must be filesystem paths") from exc
    # Clean any previous drawing outputs before field validation or rendering so
    # a rejected request cannot leave stale outputs behind in a reused directory.
    _remove_drawing_outputs(out_path)
    fields = _validate_title_block(
        title, drawing_number, revision, material, project, approved_by, notes
    )
    normalized_sheet_size = _validate_sheet_size(sheet_size)
    normalized_tolerances = _normalise_dimension_tolerances(dimension_tolerances)
    resolved_date = _resolve_drawing_date(drawing_date)
    shape, unit_factor = _load_step_shape(source_path)
    raw_views = _project_views(shape)
    exact_view_bounds = _exact_view_bounds(shape)
    full_circles = _detect_full_circles(shape)
    projected_circular_features = _project_circular_features(full_circles)
    try:
        out_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DrawingError(f"could not create drawing output directory: {exc}") from exc
    dwg_backend = _resolve_dwg_converter(dwg_converter)

    title_block = {
        **fields,
        "scale": "1:1",
        "units": "mm",
        "sheet": "1 OF 1",
        "sheet_size": normalized_sheet_size,
        "projection": "THIRD ANGLE",
        "date": resolved_date,
        "general_tolerance": GENERAL_TOLERANCE_NOTE,
    }
    sheet = _build_sheet(
        raw_views,
        title_block,
        normalized_sheet_size,
        unit_factor,
        projected_circular_features,
        exact_view_bounds,
        normalized_tolerances,
    )
    # _build_sheet updates the canonical title block strings (scale/units/etc.).
    final_title_block = sheet["title_block"]

    svg_path = out_path / "drawing.svg"
    dxf_path = out_path / "drawing.dxf"
    pdf_path = out_path / "drawing.pdf"
    json_path = out_path / "drawing.json"
    try:
        svg_path.write_text(_render_svg(sheet), encoding="utf-8")
        _render_dxf(sheet, dxf_path)
        pdf_path.write_bytes(_render_pdf(sheet))
        _validate_rendered_outputs(
            svg_path,
            dxf_path,
            pdf_path,
            len(sheet["dimensions"]) + len(sheet["callouts"]),
            expected_circular_dims=len(sheet["callouts"]),
            callout_labels=[callout["label"] for callout in sheet["callouts"]],
            sheet_width_mm=float(sheet["sheet_width_mm"]),
            sheet_height_mm=float(sheet["sheet_height_mm"]),
        )
        exports: dict[str, Any] = {
            "svg": _file_record(svg_path, media_type="image/svg+xml"),
            "dxf": _file_record(dxf_path, media_type="image/vnd.dxf"),
            "pdf": _file_record(pdf_path, media_type="application/pdf"),
        }
        if dwg_backend is None:
            dwg_capability: dict[str, Any] = {
                "supported": False,
                "reason": (
                    "No licensed DWG converter is configured. Install ODA File Converter "
                    "(commercial use requires an ODA license), OpenCADStudio, or GNU "
                    "LibreDWG, then set AEROFORGE_DWG_CONVERTER=oda, opencadstudio, "
                    "libredwg, auto, or an executable path. Use the editable DXF R2018 "
                    "output when no converter is available."
                ),
            }
        else:
            exports["dwg"] = export_dwg(dxf_path, out_path, converter=dwg_backend)
            dwg_capability = {
                "supported": True,
                "converter": dwg_backend.kind,
                "dwg_version": dwg_backend.version,
            }
            if isinstance(exports["dwg"].get("roundtrip"), dict):
                dwg_capability["roundtrip"] = exports["dwg"]["roundtrip"]
        views_record = [
            {
                "name": view["name"],
                "label": view["label"],
                "bounds_mm": view["bounds_mm"],
                "model_bounds_mm": view["model_bounds_mm"],
                "primitives": view["primitives"],
                "circular_features": [
                    {"diameter_mm": feature["diameter_mm"], "count": feature["count"]}
                    for feature in view.get("circular_features", [])
                ],
            }
            for view in sheet["views"]
        ]
        payload_dimensions: list[dict[str, Any]] = []
        for dim in sheet["dimensions"]:
            record: dict[str, Any] = {
                "view": dim["view"],
                "label": dim["label"],
                "kind": "linear",
                "orientation": dim["orientation"],
                "measurement_mm": dim["measurement_mm"],
            }
            if dim.get("tolerance"):
                record["tolerance"] = dim["tolerance"]
            payload_dimensions.append(record)
        for callout in sheet["callouts"]:
            record = {
                "view": callout["view"],
                "label": callout["label"],
                "kind": "diameter",
                "orientation": "diameter",
                "measurement_mm": callout["diameter_mm"],
                "count": callout["count"],
                "radius_mm": callout["radius_mm"],
            }
            if callout.get("tolerance"):
                record["tolerance"] = callout["tolerance"]
            payload_dimensions.append(record)
        payload: dict[str, Any] = {
            "schema": DRAWING_SCHEMA,
            "passed": True,
            "sheet_size": normalized_sheet_size,
            "sheet_width_mm": sheet["sheet_width_mm"],
            "sheet_height_mm": sheet["sheet_height_mm"],
            "paper_space_layout": sheet["paper_space_layout"],
            "title_block": final_title_block,
            "general_tolerance": GENERAL_TOLERANCE_NOTE,
            "views": views_record,
            "dimensions": payload_dimensions,
            "holes": sheet["holes"],
            "exports": exports,
            "capabilities": {
                "orthographic_views": True,
                "hidden_lines": True,
                "native_dxf_dimensions": True,
                "circular_dimensions": True,
                "hole_table": True,
                "pcd_dimensions": True,
                "dimension_tolerances": True,
                "pdf": True,
                "dwg": dwg_capability,
            },
            "source": {
                "step": source_path.name,
                "bytes": source_path.stat().st_size,
                "sha256": _sha256(source_path),
            },
        }
        json_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    except Exception:
        _remove_drawing_outputs(out_path)
        raise
    return payload


def export_dwg(
    dxf_path: Path,
    outdir: Path,
    converter: str | os.PathLike[str] | Callable[[Path, Path], Any] | None = None,
) -> dict[str, Any]:
    """Convert a DXF file to DWG through a licensed external converter.

    No DWG writer is bundled. Supported values for ``converter`` or
    ``AEROFORGE_DWG_CONVERTER``:

    - ``oda`` or an ODA File Converter executable path: ODA keyword CLI
      (``ACAD2018`` DWG output). The DWG is read back to DXF and its dimensions,
      texts, entity counts, layers, and layouts are compared with the source;
      any difference fails closed. The operator must hold the correct ODA
      licence for their use; commercial use requires an ODA agreement.
    - ``opencadstudio`` or an OpenCADStudio executable/AppImage path:
      OpenCADStudio native CLI, R2018 DWG output. The DWG is read back to DXF
      and its dimensions, texts, entity counts, layers, and layouts are compared
      with the source; any difference fails closed.
    - ``libredwg`` or a ``dxf2dwg``/``dwgwrite`` executable path: GNU LibreDWG
      (GPLv3+) external command, R2000 DWG output. LibreDWG 0.15 is
      experimental: its readback preserves entities, texts, layers, and layouts
      but loses the rotation angle of vertical linear dimensions, so content
      parity is not claimed for this backend.
    - ``auto``: use ODA if installed, otherwise OpenCADStudio, otherwise LibreDWG.
    - any other executable path: legacy ``converter dxf_path out_path`` contract.
    - a callable receiving ``(dxf_path, out_path)``.

    If no converter is configured or available, this fails closed with
    ``ValueError``. A configured converter that fails or emits an invalid DWG
    also fails closed and leaves no output file.
    """
    try:
        source = Path(dxf_path)
        output_dir = Path(outdir)
    except TypeError as exc:
        raise DrawingError("dxf_path and outdir must be filesystem paths") from exc
    if not source.is_file() or source.stat().st_size <= 0:
        raise DrawingError("DXF input is missing or empty")
    backend = _resolve_dwg_converter(converter)
    if backend is None:
        raise DrawingError(
            "DWG export requires an external converter; no licensed DWG converter is configured. "
            "Install ODA File Converter, OpenCADStudio, or GNU LibreDWG and set "
            "AEROFORGE_DWG_CONVERTER=oda, opencadstudio, libredwg, auto, or an executable path."
        )
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DrawingError(f"could not create drawing output directory: {exc}") from exc
    output = output_dir / f"{source.stem}.dwg"
    if output.is_symlink() or output.exists():
        if output.is_dir() and not output.is_symlink():
            raise DrawingError(f"DWG output path is a directory: {output}")
        output.unlink()
    try:
        if backend.kind == "oda":
            _convert_with_oda(backend, source, output)
        elif backend.kind == "opencadstudio":
            _convert_with_opencadstudio(backend, source, output)
        elif backend.kind == "libredwg":
            _convert_with_libredwg(backend, source, output)
        else:
            _convert_with_custom(backend, source, output)
        _validate_dwg_file(output, expected_magic=_DWG_MAGIC_BY_VERSION.get(backend.version))
        roundtrip = None
        if backend.kind == "opencadstudio":
            roundtrip = _verify_opencadstudio_roundtrip(backend, source, output)
        elif backend.kind == "oda":
            roundtrip = _verify_oda_roundtrip(backend, source, output)
    except DrawingError:
        if output.is_symlink() or output.is_file():
            output.unlink()
        raise
    except Exception as exc:  # noqa: BLE001 - converter errors fail closed
        if output.is_symlink() or output.is_file():
            output.unlink()
        raise DrawingError(f"external DWG conversion failed: {exc}") from exc
    record = _file_record(output, media_type=DWG_MEDIA_TYPE)
    record["converter"] = backend.kind
    record["dwg_version"] = backend.version
    if roundtrip is not None:
        record["roundtrip"] = roundtrip
    return record
