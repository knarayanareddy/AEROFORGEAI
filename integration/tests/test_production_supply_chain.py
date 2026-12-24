"""Tests for production image evidence capture and validation.

The capture script is exercised with fake docker, syft, trivy, and cosign
executables so no real image, registry, signing key, or scanner is needed.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CAPTURE = ROOT / "scripts" / "capture-production-image-evidence.sh"
VALIDATOR = ROOT / "scripts" / "check-production-image-evidence.py"
DIGEST = "sha256:" + "a" * 64
IMAGE_REF = f"registry.aeroforge.test/aeroforge/web@{DIGEST}"
SECRET_SENTINEL = "super-secret-sentinel-value"

STUBS = {
    "docker": r"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("Docker version stub")
elif args[:1] == ["info"]:
    sys.exit(0)
elif args[:2] == ["image", "inspect"]:
    ref = args[-1]
    print(json.dumps([{"Id": "sha256:" + "b" * 64, "RepoTags": [], "RepoDigests": [ref]}]))
elif args[:1] == ["run"]:
    print("stub package inventory")
else:
    print("docker stub", " ".join(args))
""",
    "syft": r"""#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:1] == ["version"]:
    print("syft stub")
    sys.exit(0)
for arg in args:
    if arg.startswith("cyclonedx-json="):
        path = arg.split("=", 1)[1]
        with open(path, "w", encoding="utf-8") as f:
            import json
            json.dump({
                "bomFormat": "CycloneDX",
                "specVersion": "1.5",
                "components": [{"name": "stub-component", "version": "1.0.0"}],
            }, f)
        sys.exit(0)
print("syft stub: missing output", file=sys.stderr)
sys.exit(1)
""",
    "trivy": r"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if "--version" in args:
    print("trivy stub")
    sys.exit(0)
if "--output" in args:
    path = args[args.index("--output") + 1]
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"SchemaVersion": 2, "Results": []}, f)
    sys.exit(0)
print("trivy stub: missing output", file=sys.stderr)
sys.exit(1)
""",
    "cosign": r"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args[:1] == ["version"]:
    print("cosign stub")
    sys.exit(0)
if args[:1] in (["sign"], ["attest"]):
    sys.exit(0)
if args[:1] in (["verify"], ["verify-attestation"]):
    print(json.dumps([{"critical": {"identity": {"docker-reference": "stub"}}, "optional": None}]))
    sys.exit(0)
print("cosign stub: unexpected args", file=sys.stderr)
sys.exit(1)
""",
}


class ProductionImageEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bin_dir = self.base / "bin"
        self.bin_dir.mkdir()
        for name, content in STUBS.items():
            self._write_stub(name, content)

    def _write_stub(self, name: str, content: str) -> Path:
        path = self.bin_dir / name
        path.write_text(content, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return path

    def _env(self, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '/usr/bin:/bin')}"
        env["SOURCE_COMMIT"] = "0123456789abcdef0123456789abcdef01234567"
        env["IMAGE_REF"] = IMAGE_REF
        env["IMAGE_KIND"] = "web"
        env.update(extra)
        return env

    def _capture(self, out_dir: Path, **extra: str) -> subprocess.CompletedProcess[str]:
        env = self._env(OUT_DIR=str(out_dir), **extra)
        return subprocess.run(
            ["/bin/bash", str(CAPTURE)],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
        )

    def _validate(self, out_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(VALIDATOR), str(out_dir), *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def _update_provenance_hash(self, out_dir: Path, name: str) -> None:
        provenance_path = out_dir / "provenance.json"
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        provenance["files"][name] = hashlib.sha256((out_dir / name).read_bytes()).hexdigest()
        provenance_path.write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def test_unsigned_capture_passes_validator_but_not_release_signature_gate(self):
        out = self.base / "unsigned"
        result = self._capture(out)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("unsigned evidence captured", result.stdout)
        provenance = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
        self.assertEqual(provenance["schema"], "aeroforge.image-evidence.v1")
        self.assertEqual(provenance["image_digest"], DIGEST)
        self.assertEqual(provenance["image_kind"], "web")
        self.assertFalse(provenance["signing"]["requested"])
        self.assertFalse(provenance["signing"]["verified"])
        self.assertEqual(provenance["signing"]["method"], "none")
        self.assertIn("sbom.cdx.json", provenance["files"])
        self.assertIn("trivy.json", provenance["files"])

        ok = self._validate(out, "--expect-kind", "web")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("production image evidence: PASS", ok.stdout)

        release = self._validate(out, "--expect-kind", "web", "--require-signature")
        self.assertEqual(release.returncode, 1)
        self.assertIn("requires a verified cosign signature", release.stdout)

        wrong_kind = self._validate(out, "--expect-kind", "runner")
        self.assertEqual(wrong_kind.returncode, 1)
        self.assertIn("image_kind", wrong_kind.stdout)

    def test_signed_capture_verifies_signature_and_attestation_without_leaking_secret(self):
        key = self.base / "cosign.key"
        key.write_text("test-only key placeholder", encoding="utf-8")
        out = self.base / "signed"
        result = self._capture(out, COSIGN_KEY=str(key), COSIGN_PASSWORD=SECRET_SENTINEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(SECRET_SENTINEL, result.stdout + result.stderr)
        provenance = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
        self.assertTrue(provenance["signing"]["requested"])
        self.assertTrue(provenance["signing"]["verified"])
        self.assertEqual(provenance["signing"]["method"], "cosign-key")
        self.assertIn("signature-verification.json", provenance["files"])
        self.assertIn("attestation-verification.json", provenance["files"])

        ok = self._validate(out, "--require-signature")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("signed and attested", ok.stdout)

        json_result = self._validate(out, "--require-signature", "--json")
        self.assertEqual(json_result.returncode, 0)
        parsed = json.loads(json_result.stdout)
        self.assertEqual(parsed["status"], "PASS")
        self.assertTrue(parsed["signature_verified"])

    def test_keyless_signing_requires_verification_identity_and_issuer(self):
        out = self.base / "keyless-missing"
        result = self._capture(out, COSIGN_KEYLESS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("COSIGN_CERTIFICATE_IDENTITY", result.stderr)

        out_ok = self.base / "keyless"
        result = self._capture(
            out_ok,
            COSIGN_KEYLESS="1",
            COSIGN_CERTIFICATE_IDENTITY="https://github.com/knarayanareddy/AEROFORGEAI/.github/workflows/release.yml@refs/heads/main",
            COSIGN_CERTIFICATE_OIDC_ISSUER="https://token.actions.githubusercontent.com",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        provenance = json.loads((out_ok / "provenance.json").read_text(encoding="utf-8"))
        self.assertEqual(provenance["signing"]["method"], "cosign-keyless")
        self.assertTrue(provenance["signing"]["verified"])

    def test_missing_tool_fails_closed(self):
        (self.bin_dir / "syft").unlink()
        out = self.base / "missing-syft"
        result = self._capture(out)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("syft is required", result.stderr)
        self.assertFalse((out / "provenance.json").exists())

    def test_mutable_tag_and_placeholder_are_rejected(self):
        out = self.base / "tag"
        result = self._capture(out, IMAGE_REF="registry.aeroforge.test/aeroforge/web:latest")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mutable tags are refused", result.stderr)
        self.assertFalse(out.exists())

        out_placeholder = self.base / "placeholder"
        result = self._capture(
            out_placeholder,
            IMAGE_REF=f"registry.example.invalid/aeroforge/web@{DIGEST}",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("placeholder", result.stderr)

    def test_existing_nonempty_output_directory_is_refused(self):
        out = self.base / "nonempty"
        out.mkdir()
        (out / "old.txt").write_text("stale", encoding="utf-8")
        result = self._capture(out)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be new or empty", result.stderr)

    def test_validator_detects_tampered_file_and_provenance_digest_mismatch(self):
        out = self.base / "tamper"
        self.assertEqual(self._capture(out).returncode, 0)
        sbom = out / "sbom.cdx.json"
        sbom.write_text(sbom.read_text(encoding="utf-8") + " ", encoding="utf-8")
        result = self._validate(out)
        self.assertEqual(result.returncode, 1)
        self.assertIn("sbom.cdx.json: SHA-256 does not match provenance.json", result.stdout)

        provenance_path = out / "provenance.json"
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        provenance["image_digest"] = "sha256:" + "c" * 64
        provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
        result = self._validate(out)
        self.assertEqual(result.returncode, 1)
        self.assertIn("image_digest does not match", result.stdout)

    def test_validator_detects_corrupted_sbom_even_with_matching_hash(self):
        out = self.base / "corrupt"
        self.assertEqual(self._capture(out).returncode, 0)
        (out / "sbom.cdx.json").write_text("{not json", encoding="utf-8")
        self._update_provenance_hash(out, "sbom.cdx.json")
        result = self._validate(out)
        self.assertEqual(result.returncode, 1)
        self.assertIn("sbom.cdx.json is not readable JSON", result.stdout)

    def test_validator_rejects_missing_signature_record_and_unrecorded_file(self):
        key = self.base / "cosign.key"
        key.write_text("test-only key placeholder", encoding="utf-8")
        out = self.base / "missing-sig-record"
        self.assertEqual(self._capture(out, COSIGN_KEY=str(key)).returncode, 0)
        (out / "signature-verification.json").unlink()
        result = self._validate(out, "--require-signature")
        self.assertEqual(result.returncode, 1)
        self.assertIn("signature-verification.json", result.stdout)

        out_extra = self.base / "extra"
        self.assertEqual(self._capture(out_extra).returncode, 0)
        (out_extra / "extra.txt").write_text("unrecorded", encoding="utf-8")
        result = self._validate(out_extra)
        self.assertEqual(result.returncode, 1)
        self.assertIn("extra.txt: file is not recorded", result.stdout)

    def test_validator_rejects_missing_required_evidence_and_bad_scan_json(self):
        out = self.base / "missing-scan"
        self.assertEqual(self._capture(out).returncode, 0)
        (out / "trivy.json").unlink()
        result = self._validate(out)
        self.assertEqual(result.returncode, 1)
        self.assertIn("trivy.json: recorded evidence file is missing", result.stdout)

        out_bad_trivy = self.base / "bad-trivy"
        self.assertEqual(self._capture(out_bad_trivy).returncode, 0)
        (out_bad_trivy / "trivy.json").write_text('{"Results": "wrong"}', encoding="utf-8")
        self._update_provenance_hash(out_bad_trivy, "trivy.json")
        result = self._validate(out_bad_trivy)
        self.assertEqual(result.returncode, 1)
        self.assertIn("trivy.json must contain a Results array", result.stdout)

    def test_scripts_have_valid_syntax(self):
        shell = subprocess.run(
            ["/bin/bash", "-n", str(CAPTURE)], text=True, capture_output=True, timeout=30
        )
        self.assertEqual(shell.returncode, 0, shell.stderr)
        compile_result = subprocess.run(
            [sys.executable, "-m", "py_compile", str(VALIDATOR)],
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(compile_result.returncode, 0, compile_result.stderr)


if __name__ == "__main__":
    unittest.main()
