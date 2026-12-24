#!/usr/bin/env python3
"""Fail-closed validator for production image evidence directories.

Usage:
  python3 scripts/check-production-image-evidence.py <evidence-dir> \
    [--expect-kind web|api|runner] [--require-signature] [--json]

The validator checks the provenance hash inventory, immutable digest, required
inventory/SBOM/scan files, and signature verification records. It does not
contact a registry or re-run cosign; signatures are checked by the capture
script before the verification records are written. Use --require-signature
for release promotion so an unsigned hash inventory cannot pass.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

SCHEMA = "aeroforge.image-evidence.v1"
IMMUTABLE_IMAGE = re.compile(r"^[A-Za-z0-9./_:-]+@sha256:[0-9a-f]{64}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
PLACEHOLDER = re.compile(r"REPLACE_WITH|PLACEHOLDER|example\.invalid", re.I)
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
ALLOWED_KINDS = ("web", "api", "runner")
REQUIRED_FILES = (
    "image-inspect.json",
    "os-packages.txt",
    "pip-freeze.txt",
    "sbom.cdx.json",
    "trivy.json",
    "tool-versions.txt",
)
SIGNING_METHODS = ("none", "cosign-key", "cosign-keyless")
SIGNATURE_FILES = ("signature-verification.json", "attestation-verification.json")


def _load_json(path: Path, findings: list[str], label: str) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        findings.append(f"{label} is not readable JSON: {exc.__class__.__name__}")
        return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate(directory: Path, *, expect_kind: str | None, require_signature: bool) -> dict[str, Any]:
    findings: list[str] = []
    info: dict[str, Any] = {
        "directory": str(directory),
        "image_ref": None,
        "image_kind": None,
        "signature_verified": False,
        "signature_required": require_signature,
        "findings": findings,
    }

    if not directory.is_dir():
        findings.append(f"evidence directory does not exist: {directory}")
        info["status"] = "FAIL"
        return info

    provenance_path = directory / "provenance.json"
    provenance = _load_json(provenance_path, findings, "provenance.json")
    if not isinstance(provenance, dict):
        if not findings:
            findings.append("provenance.json must be a JSON object")
        info["status"] = "FAIL"
        return info

    if provenance.get("schema") != SCHEMA:
        findings.append(f"provenance schema must be {SCHEMA}")

    image_ref = provenance.get("image_ref")
    if not isinstance(image_ref, str) or not IMMUTABLE_IMAGE.fullmatch(image_ref):
        findings.append("image_ref must be an immutable repository@sha256:<64 lowercase hex> reference")
        image_ref = None
    elif PLACEHOLDER.search(image_ref):
        findings.append("image_ref contains a placeholder value")
        image_ref = None
    info["image_ref"] = image_ref

    image_digest = provenance.get("image_digest")
    if not isinstance(image_digest, str) or not DIGEST.fullmatch(image_digest):
        findings.append("image_digest must be sha256:<64 lowercase hex>")
    elif image_ref is not None and image_digest != image_ref.rsplit("@", 1)[1]:
        findings.append("image_digest does not match the digest in image_ref")

    image_kind = provenance.get("image_kind")
    if image_kind not in ALLOWED_KINDS:
        findings.append(f"image_kind must be one of {', '.join(ALLOWED_KINDS)}")
    else:
        info["image_kind"] = image_kind
        if expect_kind is not None and image_kind != expect_kind:
            findings.append(f"image_kind is {image_kind!r}, expected {expect_kind!r}")

    captured_at = provenance.get("captured_at")
    if not isinstance(captured_at, str):
        findings.append("captured_at must be an ISO-8601 timestamp")
    else:
        try:
            parsed = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                findings.append("captured_at must include a timezone")
        except ValueError:
            findings.append("captured_at is not a valid ISO-8601 timestamp")

    base_digests = provenance.get("base_image_digests")
    if not isinstance(base_digests, list):
        findings.append("base_image_digests must be a list")
    else:
        for digest in base_digests:
            if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                findings.append("base_image_digests contains a non-immutable or malformed digest")

    files = provenance.get("files")
    if not isinstance(files, dict) or not files:
        findings.append("provenance files must be a non-empty object mapping filenames to SHA-256")
        files = {}
    else:
        for name, expected_hash in files.items():
            if not isinstance(name, str) or not SAFE_NAME.fullmatch(name) or name == "provenance.json":
                findings.append(f"invalid evidence filename in provenance: {name!r}")
                continue
            if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
                findings.append(f"{name}: recorded sha256 is malformed")
                continue
            path = directory / name
            if not path.is_file():
                findings.append(f"{name}: recorded evidence file is missing")
                continue
            if _sha256(path) != expected_hash:
                findings.append(f"{name}: SHA-256 does not match provenance.json")
        for required in REQUIRED_FILES:
            if required not in files:
                findings.append(f"{required}: required evidence file is not recorded in provenance.json")

    # Fail closed on unrecorded files so evidence cannot be added or swapped in
    # after provenance.json was created.
    recorded = set(files)
    for path in sorted(directory.iterdir()):
        if path.name == "provenance.json":
            continue
        if path.is_file() and path.name not in recorded:
            findings.append(f"{path.name}: file is not recorded in provenance.json")
        elif path.is_dir():
            findings.append(f"{path.name}: unexpected directory inside evidence directory")

    # Image inspection.
    inspect_path = directory / "image-inspect.json"
    if inspect_path.is_file():
        inspect_data = _load_json(inspect_path, findings, "image-inspect.json")
        if inspect_data is not None:
            if not isinstance(inspect_data, list) or not inspect_data:
                findings.append("image-inspect.json must be a non-empty JSON array")
            elif not any(
                isinstance(entry, dict)
                and isinstance(entry.get("Id"), str)
                and entry["Id"].startswith("sha256:")
                for entry in inspect_data
            ):
                findings.append("image-inspect.json has no image Id beginning with sha256:")

    # OS and Python package inventories must have actual content.
    for name in ("os-packages.txt", "pip-freeze.txt", "tool-versions.txt"):
        path = directory / name
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                findings.append(f"{name} is not valid UTF-8 text")
                continue
            if not text.strip():
                findings.append(f"{name} is empty")

    # SBOM must be a CycloneDX JSON document with components.
    sbom_path = directory / "sbom.cdx.json"
    if sbom_path.is_file():
        sbom = _load_json(sbom_path, findings, "sbom.cdx.json")
        if sbom is not None:
            if not isinstance(sbom, dict):
                findings.append("sbom.cdx.json must be a JSON object")
            else:
                if sbom.get("bomFormat") != "CycloneDX":
                    findings.append("sbom.cdx.json bomFormat must be CycloneDX")
                components = sbom.get("components")
                if not isinstance(components, list) or not components:
                    findings.append("sbom.cdx.json must contain a non-empty components array")

    # Trivy JSON report. Empty Results is allowed for a clean image, but the
    # document must parse and have the results array.
    trivy_path = directory / "trivy.json"
    if trivy_path.is_file():
        trivy = _load_json(trivy_path, findings, "trivy.json")
        if trivy is not None:
            if not isinstance(trivy, dict):
                findings.append("trivy.json must be a JSON object")
            elif not isinstance(trivy.get("Results"), list):
                findings.append("trivy.json must contain a Results array")

    signing = provenance.get("signing")
    signature_verified = False
    signature_records_ok = True
    if not isinstance(signing, dict):
        findings.append("provenance signing must be a JSON object")
    else:
        requested = signing.get("requested")
        verified = signing.get("verified")
        method = signing.get("method")
        if not isinstance(requested, bool):
            findings.append("signing.requested must be a boolean")
        if not isinstance(verified, bool):
            findings.append("signing.verified must be a boolean")
        if method not in SIGNING_METHODS:
            findings.append(f"signing.method must be one of {', '.join(SIGNING_METHODS)}")
        if method == "none":
            if requested is True or verified is True:
                findings.append("signing.method is none but signing was requested or marked verified")
        elif method in ("cosign-key", "cosign-keyless"):
            if requested is not True:
                findings.append("signing.method is set but signing.requested is not true")
            if verified is not True:
                findings.append("signing.method is set but signing.verified is not true")
            else:
                for name in SIGNATURE_FILES:
                    path = directory / name
                    if name not in files:
                        findings.append(f"{name}: signed evidence is missing its verification record")
                        signature_records_ok = False
                    elif not path.is_file():
                        findings.append(f"{name}: signature verification record is missing")
                        signature_records_ok = False
                    else:
                        try:
                            content = path.read_text(encoding="utf-8")
                        except (OSError, UnicodeDecodeError):
                            findings.append(f"{name}: signature verification record is unreadable")
                            signature_records_ok = False
                            continue
                        if not content.strip():
                            findings.append(f"{name}: signature verification record is empty")
                            signature_records_ok = False
                signature_verified = signature_records_ok
        if signing.get("signature_verification_file") != (
            "signature-verification.json" if verified is True and method in ("cosign-key", "cosign-keyless") else None
        ):
            findings.append("signing.signature_verification_file does not match signing state")
        if signing.get("attestation_verification_file") != (
            "attestation-verification.json" if verified is True and method in ("cosign-key", "cosign-keyless") else None
        ):
            findings.append("signing.attestation_verification_file does not match signing state")

    info["signature_verified"] = bool(
        signature_verified
        and signature_records_ok
        and isinstance(signing, dict)
        and signing.get("verified") is True
    )
    if require_signature and not info["signature_verified"]:
        findings.append("release evidence requires a verified cosign signature and SBOM attestation")
    if findings:
        info["status"] = "FAIL"
    else:
        info["status"] = "PASS"
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--expect-kind", choices=ALLOWED_KINDS)
    parser.add_argument("--require-signature", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()

    result = validate(
        args.directory,
        expect_kind=args.expect_kind,
        require_signature=args.require_signature,
    )
    if args.as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["status"] == "PASS":
        signed = "signed and attested" if result["signature_verified"] else "unsigned hash inventory"
        print(
            f"production image evidence: PASS ({result['image_kind']} {result['image_ref']}; {signed})"
        )
    else:
        print("production image evidence: FAIL")
        for finding in result["findings"]:
            print(f"- {finding}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
