#!/usr/bin/env python3
"""Validate an OIDC JWKS file before mounting it into the production API.

The check is fail closed. It accepts only public RSA/EC signing keys for
RS256/ES256 with unique non-empty key ids, and rejects private key fields and
symmetric "oct" keys. It never prints key material, file contents, or private
values.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec as ec_keys, rsa as rsa_keys
except ImportError as exc:  # pragma: no cover - operator environment check
    print("OIDC JWKS: FAIL - PyJWT and cryptography are required", file=sys.stderr)
    raise SystemExit(2) from exc

ALGORITHMS = {"RS256", "ES256"}
SUPPORTED_KTY = {"RSA", "EC"}
PRIVATE_FIELDS = ("d", "p", "q", "dp", "dq", "qi", "oth", "k")
MAX_JWKS_BYTES = 1_048_576


def validate(raw_bytes: bytes) -> tuple[list[dict[str, str]], list[str]]:
    findings: list[str] = []
    summary: list[dict[str, str]] = []
    if not raw_bytes:
        return summary, ["file is empty"]
    if len(raw_bytes) > MAX_JWKS_BYTES:
        return summary, [f"file exceeds {MAX_JWKS_BYTES} bytes"]
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return summary, ["file is not valid UTF-8 JSON"]
    if not isinstance(data, dict):
        return summary, ["top-level JSON value must be an object"]
    keys = data.get("keys")
    if not isinstance(keys, list) or not keys:
        return summary, ["'keys' must be a non-empty array"]

    seen_kids: set[str] = set()
    for index, raw in enumerate(keys):
        label = f"key[{index}]"
        if not isinstance(raw, dict):
            findings.append(f"{label}: must be a JSON object")
            continue
        if any(field in raw for field in PRIVATE_FIELDS):
            findings.append(f"{label}: contains private or symmetric key material")
            continue
        kty = raw.get("kty")
        if not isinstance(kty, str) or kty not in SUPPORTED_KTY:
            findings.append(f"{label}: unsupported or missing kty (only public RSA/EC allowed)")
            continue
        alg = raw.get("alg")
        if not isinstance(alg, str) or alg not in ALGORITHMS:
            findings.append(f"{label}: unsupported or missing alg (RS256 or ES256 required)")
            continue
        kid = raw.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            findings.append(f"{label}: missing non-empty kid")
            continue
        if kid in seen_kids:
            findings.append(f"{label}: duplicate kid {kid!r}")
            continue
        seen_kids.add(kid)
        try:
            parsed = jwt.PyJWK.from_dict(raw)
        except Exception as exc:  # noqa: BLE001 - report type only
            findings.append(f"{label}: cannot parse public key ({type(exc).__name__})")
            continue
        parsed_key = getattr(parsed, "key", None)
        expected = rsa_keys.RSAPublicKey if kty == "RSA" else ec_keys.EllipticCurvePublicKey
        if not isinstance(parsed_key, expected):
            findings.append(f"{label}: parsed key type does not match kty {kty}")
            continue
        summary.append({"kid": kid, "kty": kty, "alg": alg})
    if not summary and not findings:
        findings.append("no supported signing keys found")
    return summary, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a public OIDC JWKS file")
    parser.add_argument("path", type=Path, help="path to jwks.json")
    parser.add_argument("--json", action="store_true", help="emit a JSON report without key material")
    args = parser.parse_args(argv)

    try:
        if not args.path.is_file():
            raise OSError("not a regular file")
        raw_bytes = args.path.read_bytes()
    except OSError:
        if args.json:
            print(json.dumps({"status": "FAIL", "keys": [], "findings": ["cannot read JWKS file"]}))
        else:
            print("OIDC JWKS: FAIL - cannot read JWKS file", file=sys.stderr)
        return 2

    summary, findings = validate(raw_bytes)
    if findings:
        report = {"status": "FAIL", "keys": summary, "findings": findings}
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print("OIDC JWKS: FAIL", file=sys.stderr)
            for finding in findings:
                print(f"- {finding}", file=sys.stderr)
        return 1

    report = {"status": "PASS", "keys": summary, "findings": []}
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        detail = ", ".join(f"{item['kid']} ({item['alg']})" for item in summary)
        print(f"OIDC JWKS: PASS ({len(summary)} key(s): {detail})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
