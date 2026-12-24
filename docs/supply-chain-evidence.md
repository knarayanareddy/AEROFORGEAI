# Production image supply-chain evidence

**Status date:** 2026-12-24
**Applies to:** the production web image (`deploy/production/web.Dockerfile`) and
the production API/worker/runner image (`integration/container/Dockerfile`).

This document defines how to capture, validate, and retain immutable image
evidence before promoting a production image. The repository provides the
capture script, the fail-closed validator, and local stub tests. No real image
was built or scanned and no signature was produced in this sandbox; see
[What was checked here](#what-was-checked-here).

## Required evidence

For each deployed image digest, retain a single evidence directory that contains:

- `image-inspect.json` - `docker image inspect` output for the immutable digest.
- `os-packages.txt` - OS release and installed distribution packages (`dpkg`
  and/or `apk`).
- `pip-freeze.txt` - Python package inventory when Python is present in the
  image, or a clear note that Python is not present.
- `sbom.cdx.json` - CycloneDX JSON SBOM produced by `syft`.
- `trivy.json` - Trivy vulnerability and secret scan in JSON.
- `tool-versions.txt` - versions of docker, syft, trivy, and cosign used.
- `provenance.json` - schema `aeroforge.image-evidence.v1`, immutable image ref
  and digest, image kind, source commit, optional base image digests, tool
  outputs with their SHA-256 hashes, and signing state.
- For a signed release: `signature-verification.json` and
  `attestation-verification.json` from `cosign verify` and
  `cosign verify-attestation`.

`provenance.json` is a SHA-256 hash inventory. It is **not** a signature. Only
`signing.verified: true` with both verification records means cosign verified
the image signature and the CycloneDX SBOM attestation.

## Prerequisites

The operator host needs Docker with a reachable daemon, `syft`, `trivy`,
`python3`, and (for signed evidence) `cosign`. Use approved tool versions from
the release process; do not promote a release built with an unreviewed tool
version. The versions used are recorded in `tool-versions.txt`.

The repo does not pin syft, trivy, or cosign versions or checksums because they
could not be verified in this sandbox. Do not copy guessed versions or
checksums into a CI workflow. Run the script on a reviewed operator runner or
an approved release job with those tools installed.

## Build, push, and promote by digest

1. Build the web image with approved base digests:

   ```sh
   docker build \
     --build-arg NODE_BASE_DIGEST=sha256:<approved-node-22.12.0-alpine-digest> \
     --build-arg NGINX_BASE_DIGEST=sha256:<approved-nginx-unprivileged-1.27-alpine-digest> \
     -f deploy/production/web.Dockerfile \
     -t registry.example/aeroforge/web:cad-studio-v2 .
   ```

   Build the API/worker/runner image with its approved Python base digest as
   described in `integration/container/README.md`.

2. Push the image to the reviewed registry and record the immutable
   `repository@sha256:<64 lowercase hex>` identity from the registry. Do not use
   a mutable tag or a local image ID as the release identity. Pull the exact
   digest on the evidence host if needed.

3. Capture and validate evidence for each image kind (`web`, `api`, `runner`):

   ```sh
   IMAGE_REF=registry.example/aeroforge/web@sha256:<resolved-digest> \
   IMAGE_KIND=web \
   OUT_DIR=build/image-evidence/web \
   SOURCE_COMMIT="$(git rev-parse HEAD)" \
   BASE_IMAGE_DIGESTS=sha256:<approved-node-digest>,sha256:<approved-nginx-digest> \
   scripts/capture-production-image-evidence.sh
   ```

   Then validate:

   ```sh
   python3 scripts/check-production-image-evidence.py \
     build/image-evidence/web --expect-kind web --require-signature
   ```

4. Deploy only the immutable digest whose evidence passes
   `--require-signature` in release mode. Update the reviewed Kubernetes overlay
   (`web-deployment.yaml`, `api-deployment.yaml`, `worker-deployment.yaml`,
   `migration-job.yaml`, and `AEROFORGE_WORKER_IMAGE*` in the ConfigMap) with
   that exact digest, then run strict manifest validation.

## Signing and attestation

`cosign` signing is optional in the script and required for release promotion
by the validator. Two explicit modes are supported; choose one.

### Key-based signing

Store the private key outside the repository and read its password from the
environment or secret manager. Do not pass key material or passwords in command
arguments or logs.

```sh
COSIGN_KEY=/secure/path/cosign.key \
IMAGE_REF=registry.example/aeroforge/web@sha256:<resolved-digest> \
IMAGE_KIND=web \
OUT_DIR=build/image-evidence/web \
scripts/capture-production-image-evidence.sh
```

`COSIGN_PASSWORD` is read by cosign from the environment when needed. The
capture script prints neither it nor the key file contents.

### Keyless signing

Keyless signing uses the ambient OIDC identity of the approved release runner
(such as a protected GitHub Actions release job). Verification requires the
expected certificate identity and issuer:

```sh
COSIGN_KEYLESS=1 \
COSIGN_CERTIFICATE_IDENTITY="https://github.com/<owner>/<repo>/.github/workflows/<release-workflow>.yml@refs/heads/main" \
COSIGN_CERTIFICATE_OIDC_ISSUER="https://token.actions.githubusercontent.com" \
IMAGE_REF=registry.example/aeroforge/web@sha256:<resolved-digest> \
IMAGE_KIND=web \
OUT_DIR=build/image-evidence/web \
scripts/capture-production-image-evidence.sh
```

The script signs the image, attaches the CycloneDX SBOM as a cosign attestation,
and writes verification records only after both `cosign verify` and
`cosign verify-attestation` succeed. If signing or verification fails, the
script exits non-zero and does not write `provenance.json`.

## What the scripts check

`scripts/capture-production-image-evidence.sh`:

- refuses missing `IMAGE_REF`, mutable tags, placeholders, and unknown image
  kinds;
- refuses an existing non-empty `OUT_DIR` so stale evidence cannot be mixed;
- requires reachable Docker, syft, trivy, and python3 (and cosign when signing);
- runs package inventory in the image with `--network none`, read-only root,
  dropped capabilities, no-new-privileges, and a bounded `/tmp`;
- produces the SBOM, vulnerability/secret scan, provenance hash inventory, and
  (when requested) signature and SBOM attestation verification records;
- never prints key material, passwords, or tokens.

`scripts/check-production-image-evidence.py`:

- requires schema `aeroforge.image-evidence.v1`, an immutable digest, matching
  `image_digest`, a valid image kind, and an ISO-8601 timestamp;
- checks every recorded file exists, has a matching SHA-256, and rejects
  unrecorded files;
- requires the inspect, package inventory, SBOM, scan, and tool-version files;
- parses the CycloneDX SBOM and requires a non-empty `components` array;
- parses the Trivy report and requires a `Results` array;
- validates the signing state; `--require-signature` fails unsigned evidence,
  missing verification records, or a failed verification state;
- prints findings and exits non-zero on any failure. `--json` prints a
  machine-readable result.

Use the validator in release gates:

```sh
python3 scripts/check-production-image-evidence.py \
  build/image-evidence/web --expect-kind web --require-signature --json
```

## Retain, rotate, and roll back

- Retain the full evidence directory, image digest, SBOM, scan, and signature
  verification with the release record and release notes. Do not commit large
  SBOMs or private keys to the repository; store them in the approved evidence
  store and reference their immutable location.
- Record the release commit, image kind, digest, tool versions, operator, and
  verification result. Keep web and runner evidence separate.
- On rollback, deploy the previous image digest only if its retained evidence
  still validates with `--require-signature`. Do not rebuild from a mutable tag
  during an incident.
- When rotating signing keys, publish or approve the new key, re-sign and
  verify the image, capture fresh verification records, and retain both
  release records during the transition. Follow
  `docs/oidc-key-rotation.md` for OIDC key rotation; signing keys here are
  separate.
- Re-capture evidence if any image bit, SBOM, or scan report changes. Do not edit
  files inside an evidence directory after `provenance.json` is written; the
  validator will reject the hash mismatch.

## Continuous integration status

`.github/workflows/production-web-image.yml` builds and runtime-tests the web
image on pull requests and pushes to `main`, but it does not currently capture
SBOM/vulnerability evidence or sign the image. No evidence workflow was added in
this change because pinned, checksum-verified syft/trivy/cosign downloads and a
safe signing identity could not be verified in this sandbox. Add a reviewed
release job or operator capture step before promoting an image. The new
validator tests are part of `integration/tests/` and run in the existing Python
integration CI job.

## What was checked here

Local checks in this sandbox:

- `bash -n scripts/capture-production-image-evidence.sh`
- `python3 -m py_compile scripts/check-production-image-evidence.py`
- `python3 -m unittest integration.tests.test_production_supply_chain -v`
  using fake docker, syft, trivy, and cosign executables. The tests cover
  unsigned capture, signed capture, keyless signing requirements, missing-tool
  failure, mutable-tag and placeholder rejection, non-empty output directory
  rejection, secret non-leakage, tamper and digest-mismatch detection,
  corrupted SBOM detection, missing signature record rejection, missing or
  malformed scan rejection, unrecorded file rejection, and syntax checks.

Not run in this sandbox:

- No real Docker image was built, pulled, inspected, or run.
- No real `syft`, `trivy`, or `cosign` was executed and no SBOM, vulnerability
  scan, signature, or attestation was produced or verified against a registry.
- No workflow built or published evidence, and no cluster promotion was tested.
  Do not describe an image as signed or evidence-verified until the capture
  script and validator pass on the reviewed release host.
