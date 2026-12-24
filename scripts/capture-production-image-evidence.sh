#!/usr/bin/env bash
# Capture immutable release evidence for a built production image.
#
# This script fails closed on mutable tags, placeholders, missing tools, or
# failed signing verification. It never prints key material, passwords, or
# tokens. The resulting provenance.json is a SHA-256 inventory of the evidence
# files; it is NOT a signature. Signature verification is recorded separately
# only when cosign signing is requested and verified.
#
# Required environment:
#   IMAGE_REF   immutable repository@sha256:<64 lowercase hex>
#   IMAGE_KIND  web | api | runner
#
# Optional environment:
#   OUT_DIR              evidence directory (must not exist or must be empty).
#                        Default: build/image-evidence/<IMAGE_KIND>
#   SOURCE_COMMIT        source commit to record (default: git rev-parse HEAD)
#   BASE_IMAGE_DIGESTS   comma-separated approved base digests to record
#   COSIGN_KEY           path to a cosign private key file (explicit signing).
#                        COSIGN_PASSWORD is read by cosign from the environment;
#                        the script never prints either value.
#   COSIGN_KEYLESS=1     use cosign keyless signing. Requires BOTH:
#                          COSIGN_CERTIFICATE_IDENTITY
#                          COSIGN_CERTIFICATE_OIDC_ISSUER
#                        The operator/CI environment must provide the ambient
#                        OIDC identity to cosign.
#
# Required tools: docker (daemon reachable), syft, trivy, python3.
# Signing additionally requires cosign.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_REF="${IMAGE_REF:-}"
IMAGE_KIND="${IMAGE_KIND:-}"
OUT_DIR="${OUT_DIR:-}"
SOURCE_COMMIT="${SOURCE_COMMIT:-}"
BASE_IMAGE_DIGESTS="${BASE_IMAGE_DIGESTS:-}"
COSIGN_KEY="${COSIGN_KEY:-}"
COSIGN_KEYLESS="${COSIGN_KEYLESS:-0}"

fail() {
  printf 'capture-production-image-evidence: %s\n' "$*" >&2
  exit 2
}

[[ -n "$IMAGE_REF" ]] || fail "IMAGE_REF is required"
[[ -n "$IMAGE_KIND" ]] || fail "IMAGE_KIND is required (web, api, or runner)"
case "$IMAGE_KIND" in
  web|api|runner) ;;
  *) fail "IMAGE_KIND must be web, api, or runner" ;;
esac
[[ "$IMAGE_REF" =~ ^[A-Za-z0-9./_:-]+@sha256:[0-9a-f]{64}$ ]] \
  || fail "IMAGE_REF must be an immutable repository@sha256:<64 lowercase hex> reference; mutable tags are refused"
if printf '%s' "$IMAGE_REF" | grep -Eiq 'replace_with|placeholder|example\.invalid'; then
  fail "IMAGE_REF still contains a placeholder value"
fi

if [[ -n "$COSIGN_KEY" && "$COSIGN_KEYLESS" == "1" ]]; then
  fail "choose either COSIGN_KEY or COSIGN_KEYLESS=1, not both"
fi

SIGNING_METHOD="none"
if [[ -n "$COSIGN_KEY" ]]; then
  [[ -f "$COSIGN_KEY" && -r "$COSIGN_KEY" ]] \
    || fail "COSIGN_KEY must point to a readable cosign private key file"
  SIGNING_METHOD="cosign-key"
elif [[ "$COSIGN_KEYLESS" == "1" ]]; then
  [[ -n "${COSIGN_CERTIFICATE_IDENTITY:-}" ]] \
    || fail "COSIGN_KEYLESS=1 requires COSIGN_CERTIFICATE_IDENTITY for post-sign verification"
  [[ -n "${COSIGN_CERTIFICATE_OIDC_ISSUER:-}" ]] \
    || fail "COSIGN_KEYLESS=1 requires COSIGN_CERTIFICATE_OIDC_ISSUER for post-sign verification"
  SIGNING_METHOD="cosign-keyless"
elif [[ -n "$COSIGN_KEYLESS" && "$COSIGN_KEYLESS" != "0" ]]; then
  fail "COSIGN_KEYLESS must be 0 or 1"
fi

command -v docker >/dev/null 2>&1 || fail "docker is required on the operator host"
command -v syft >/dev/null 2>&1 || fail "syft is required to produce the CycloneDX SBOM"
command -v trivy >/dev/null 2>&1 || fail "trivy is required to produce the vulnerability/secret scan"
command -v python3 >/dev/null 2>&1 || fail "python3 is required"
if [[ "$SIGNING_METHOD" != "none" ]]; then
  command -v cosign >/dev/null 2>&1 || fail "cosign is required when signing is requested"
fi

docker info >/dev/null 2>&1 || fail "Docker daemon is not reachable"

if [[ -z "$OUT_DIR" ]]; then
  OUT_DIR="$ROOT/build/image-evidence/$IMAGE_KIND"
fi
if [[ -e "$OUT_DIR" ]]; then
  [[ -d "$OUT_DIR" ]] || fail "OUT_DIR exists and is not a directory: $OUT_DIR"
  if [[ -n "$(ls -A "$OUT_DIR")" ]]; then
    fail "OUT_DIR must be new or empty so stale evidence cannot be mixed: $OUT_DIR"
  fi
else
  mkdir -p "$OUT_DIR"
fi

if [[ -z "$SOURCE_COMMIT" ]]; then
  if command -v git >/dev/null 2>&1 && git -C "$ROOT" rev-parse HEAD >/dev/null 2>&1; then
    SOURCE_COMMIT="$(git -C "$ROOT" rev-parse HEAD)"
  else
    SOURCE_COMMIT="unknown"
  fi
fi

printf 'capture-production-image-evidence: image=%s kind=%s out=%s\n' \
  "$IMAGE_REF" "$IMAGE_KIND" "$OUT_DIR"

# Record tool versions with the evidence. Operators must use approved tool
# versions; the repository does not guess or pin versions it cannot verify.
{
  docker --version
  syft version
  trivy --version
  if command -v cosign >/dev/null 2>&1; then
    cosign version
  else
    echo "cosign: not installed"
  fi
} > "$OUT_DIR/tool-versions.txt" 2>&1 || fail "could not record tool versions"
[[ -s "$OUT_DIR/tool-versions.txt" ]] || fail "tool-versions.txt is empty"

printf 'capture-production-image-evidence: inspecting immutable image\n'
docker image inspect "$IMAGE_REF" > "$OUT_DIR/image-inspect.json" \
  || fail "docker image inspect failed for $IMAGE_REF; pull or build the exact digest first"
[[ -s "$OUT_DIR/image-inspect.json" ]] || fail "docker image inspect produced no output"

# Package inventory. The production web image is Alpine-based; the runner image
# is Debian-based with Python. Run as the image's configured user and without
# network access, a writable root, or added capabilities.
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --entrypoint /bin/sh "$IMAGE_REF" -c '
    cat /etc/os-release 2>/dev/null || true
    if command -v dpkg-query >/dev/null 2>&1; then
      echo "## dpkg packages"
      dpkg-query -W -f="${Package}=${Version}\n" 2>/dev/null || true
    fi
    if command -v apk >/dev/null 2>&1; then
      echo "## apk packages"
      apk info -v 2>/dev/null || true
    fi
  ' > "$OUT_DIR/os-packages.txt" || fail "could not capture OS package inventory"
[[ -s "$OUT_DIR/os-packages.txt" ]] || fail "os-packages.txt is empty"

docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --entrypoint /bin/sh "$IMAGE_REF" -c '
    if command -v python >/dev/null 2>&1; then
      python -m pip freeze 2>/dev/null || true
    elif command -v python3 >/dev/null 2>&1; then
      python3 -m pip freeze 2>/dev/null || true
    else
      echo "# python interpreter not present in image"
    fi
  ' > "$OUT_DIR/pip-freeze.txt" || fail "could not capture Python package inventory"
[[ -s "$OUT_DIR/pip-freeze.txt" ]] || fail "pip-freeze.txt is empty"

printf 'capture-production-image-evidence: generating CycloneDX SBOM with syft\n'
syft "$IMAGE_REF" -o "cyclonedx-json=$OUT_DIR/sbom.cdx.json" \
  || fail "syft failed to produce the CycloneDX SBOM"
[[ -s "$OUT_DIR/sbom.cdx.json" ]] || fail "syft produced no SBOM"

printf 'capture-production-image-evidence: scanning image with trivy\n'
trivy image --scanners vuln,secret --format json \
  --output "$OUT_DIR/trivy.json" "$IMAGE_REF" \
  || fail "trivy failed to produce the vulnerability/secret scan"
[[ -s "$OUT_DIR/trivy.json" ]] || fail "trivy produced no vulnerability scan"

SIGNING_REQUESTED="false"
SIGNING_VERIFIED="false"
if [[ "$SIGNING_METHOD" == "cosign-key" ]]; then
  SIGNING_REQUESTED="true"
  printf 'capture-production-image-evidence: signing and attesting with COSIGN_KEY (key material not printed)\n'
  cosign sign --yes --key "$COSIGN_KEY" "$IMAGE_REF" >/dev/null \
    || fail "cosign sign failed"
  cosign attest --yes --key "$COSIGN_KEY" \
    --predicate "$OUT_DIR/sbom.cdx.json" --type cyclonedx "$IMAGE_REF" >/dev/null \
    || fail "cosign attest failed"
  cosign verify --key "$COSIGN_KEY" --output json "$IMAGE_REF" \
    > "$OUT_DIR/signature-verification.json" \
    || fail "cosign verify failed; evidence is not signed"
  cosign verify-attestation --key "$COSIGN_KEY" --type cyclonedx --output json "$IMAGE_REF" \
    > "$OUT_DIR/attestation-verification.json" \
    || fail "cosign verify-attestation failed; SBOM attestation is not verified"
  [[ -s "$OUT_DIR/signature-verification.json" ]] || fail "signature verification output is empty"
  [[ -s "$OUT_DIR/attestation-verification.json" ]] || fail "attestation verification output is empty"
  SIGNING_VERIFIED="true"
elif [[ "$SIGNING_METHOD" == "cosign-keyless" ]]; then
  SIGNING_REQUESTED="true"
  printf 'capture-production-image-evidence: signing and attesting with cosign keyless OIDC\n'
  cosign sign --yes "$IMAGE_REF" >/dev/null \
    || fail "cosign keyless sign failed"
  cosign attest --yes \
    --predicate "$OUT_DIR/sbom.cdx.json" --type cyclonedx "$IMAGE_REF" >/dev/null \
    || fail "cosign keyless attest failed"
  cosign verify \
    --certificate-identity "$COSIGN_CERTIFICATE_IDENTITY" \
    --certificate-oidc-issuer "$COSIGN_CERTIFICATE_OIDC_ISSUER" \
    --output json "$IMAGE_REF" > "$OUT_DIR/signature-verification.json" \
    || fail "cosign keyless verify failed; evidence is not signed"
  cosign verify-attestation \
    --certificate-identity "$COSIGN_CERTIFICATE_IDENTITY" \
    --certificate-oidc-issuer "$COSIGN_CERTIFICATE_OIDC_ISSUER" \
    --type cyclonedx --output json "$IMAGE_REF" \
    > "$OUT_DIR/attestation-verification.json" \
    || fail "cosign keyless verify-attestation failed; SBOM attestation is not verified"
  [[ -s "$OUT_DIR/signature-verification.json" ]] || fail "signature verification output is empty"
  [[ -s "$OUT_DIR/attestation-verification.json" ]] || fail "attestation verification output is empty"
  SIGNING_VERIFIED="true"
fi

printf 'capture-production-image-evidence: writing hash inventory\n'
python3 - "$OUT_DIR" "$IMAGE_REF" "$IMAGE_KIND" "$SIGNING_METHOD" \
  "$SIGNING_REQUESTED" "$SIGNING_VERIFIED" "$SOURCE_COMMIT" "$BASE_IMAGE_DIGESTS" <<'PY'
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys

out = Path(sys.argv[1])
image_ref = sys.argv[2]
image_kind = sys.argv[3]
signing_method = sys.argv[4]
signing_requested = sys.argv[5] == "true"
signing_verified = sys.argv[6] == "true"
source_commit = sys.argv[7]
base_digests_raw = sys.argv[8]

required = {
    "image-inspect.json",
    "os-packages.txt",
    "pip-freeze.txt",
    "sbom.cdx.json",
    "trivy.json",
    "tool-versions.txt",
}
files: dict[str, str] = {}
for path in sorted(out.iterdir()):
    if path.is_file() and path.name != "provenance.json":
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()

missing = sorted(required - set(files))
if missing:
    raise SystemExit(f"missing required evidence files: {missing}")

base_digests = [
    item.strip()
    for item in base_digests_raw.split(",")
    if item.strip()
]
for digest in base_digests:
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise SystemExit(f"BASE_IMAGE_DIGESTS contains an invalid digest: {digest!r}")

provenance = {
    "schema": "aeroforge.image-evidence.v1",
    "captured_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "image_ref": image_ref,
    "image_digest": image_ref.rsplit("@", 1)[1],
    "image_kind": image_kind,
    "source_commit": source_commit,
    "base_image_digests": base_digests,
    "files": files,
    "signing": {
        "requested": signing_requested,
        "method": signing_method,
        "verified": signing_verified,
        "signature_verification_file": (
            "signature-verification.json" if signing_verified else None
        ),
        "attestation_verification_file": (
            "attestation-verification.json" if signing_verified else None
        ),
    },
    "note": (
        "files is a SHA-256 inventory, not a signature. Only signing.verified=true "
        "means cosign signature and SBOM attestation verification succeeded."
    ),
}
(out / "provenance.json").write_text(
    json.dumps(provenance, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
print(f"capture-production-image-evidence: wrote {out / 'provenance.json'}")
print(f"capture-production-image-evidence: recorded {len(files)} evidence file hashes")
PY

if [[ "$SIGNING_VERIFIED" == "true" ]]; then
  printf 'capture-production-image-evidence: PASS - signed evidence captured (%s); signature and attestation verified\n' "$SIGNING_METHOD"
else
  printf 'capture-production-image-evidence: PASS - unsigned evidence captured; provenance.json is a hash inventory, not a signature\n'
fi
printf 'capture-production-image-evidence: validate with: python3 scripts/check-production-image-evidence.py "%s" --expect-kind %s\n' \
  "$OUT_DIR" "$IMAGE_KIND"
