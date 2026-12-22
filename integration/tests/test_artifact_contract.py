"""Contract tests for manifest-driven artifact publication."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from aeroforge_integration.artifact_contract import (
    MANIFEST_SCHEMA,
    load_publication_artifacts,
    parse_published_artifacts,
    publication_descriptors,
)


def write_manifest(root: Path, manifest: dict) -> None:
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def declared(name: str, media_type: str, **extra) -> dict:
    return {
        "name": name,
        "media_type": media_type,
        "bytes": 1,
        "sha256": "a" * 64,
        **extra,
    }


def base_manifest(**overrides) -> dict:
    return {
        "schema": MANIFEST_SCHEMA,
        "engine": "cad-step-v1",
        "engine_version": "2.1.0",
        "published_artifacts": [declared("model.step", "model/step")],
        **overrides,
    }


class ArtifactContractTests(unittest.TestCase):
    def test_manifest_declares_arbitrary_artifacts_and_unlisted_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            step = b"ISO-10303-21;...\n"
            report = b'{"ok":true}\n'
            (root / "model.step").write_bytes(step)
            (root / "report.json").write_bytes(report)
            (root / "unlisted.bin").write_bytes(b"not declared")
            manifest = base_manifest(
                published_artifacts=[
                    {
                        "name": "model.step",
                        "media_type": "model/step",
                        "bytes": len(step),
                        "sha256": hashlib.sha256(step).hexdigest(),
                    },
                    {
                        "name": "report.json",
                        "media_type": "application/json",
                        "bytes": len(report),
                        "sha256": hashlib.sha256(report).hexdigest(),
                    },
                    declared("optional.log", "text/plain", required=False),
                ]
            )
            write_manifest(root, manifest)
            parsed_manifest, resolved = load_publication_artifacts(
                root, expect_engine="cad-step-v1", expect_engine_version="2.1.0"
            )
            self.assertEqual(parsed_manifest["engine"], "cad-step-v1")
            self.assertEqual(
                [artifact.name for artifact in resolved],
                ["manifest.json", "model.step", "report.json"],
            )
            by_name = {artifact.name: artifact for artifact in resolved}
            self.assertEqual(by_name["model.step"].media_type, "model/step")
            self.assertEqual(by_name["model.step"].data, step)
            self.assertEqual(by_name["model.step"].sha256, hashlib.sha256(step).hexdigest())
            self.assertEqual(by_name["report.json"].bytes, len(report))
            self.assertEqual(
                by_name["manifest.json"].sha256,
                hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest(),
            )

    def test_wedge_publication_descriptors_are_manifest_driven(self):
        descriptors = publication_descriptors("aeroforge-run.zip")
        self.assertEqual(
            descriptors,
            [{
                "name": "aeroforge-run.zip",
                "media_type": "application/zip",
                "required": True,
                "checksum_sidecar": "aeroforge-run.zip.sha256",
            }],
        )
        for descriptor in descriptors:
            self.assertTrue(
                descriptor.get("checksum_sidecar")
                or (descriptor.get("bytes") is not None and descriptor.get("sha256"))
            )
        with self.assertRaises(ValueError):
            publication_descriptors("../escape.zip")
        with self.assertRaises(ValueError):
            publication_descriptors("manifest.json")

    def test_manifest_validation_rejects_bad_shape_and_engine_mismatch(self):
        cases = [
            (base_manifest(schema="aeroforge.run-bundle.v1"), ValueError, "schema"),
            (base_manifest(engine="Bad Engine"), ValueError, "engine"),
            (base_manifest(engine="other-engine"), ValueError, "does not match the job engine"),
            (base_manifest(engine_version="9"), ValueError, "does not match the registered engine"),
            (base_manifest(published_artifacts=[]), ValueError, "non-empty"),
            (base_manifest(published_artifacts=[{
                "name": "manifest.json",
                "media_type": "application/json",
                "bytes": 1,
                "sha256": "a" * 64,
            }]), ValueError, "must not be listed"),
            (base_manifest(published_artifacts=[
                declared("a.bin", "application/octet-stream"),
                declared("a.bin", "application/octet-stream"),
            ]), ValueError, "duplicate"),
            (base_manifest(published_artifacts=[declared("../escape", "text/plain")]), ValueError, "name is invalid"),
            (base_manifest(published_artifacts=[declared("a.bin", "not a media type")]), ValueError, "media_type"),
            (base_manifest(published_artifacts=[declared("a.bin", "text/plain", bytes=-1)]), ValueError, "bytes"),
            (base_manifest(published_artifacts=[declared("a.bin", "text/plain", bytes=True)]), ValueError, "bytes"),
            (base_manifest(published_artifacts=[declared("a.bin", "text/plain", sha256="ABC")]), ValueError, "sha256"),
            (base_manifest(published_artifacts=[declared("a.bin", "text/plain", unknown=1)]), ValueError, "unknown"),
            (base_manifest(published_artifacts=[{
                "name": "a.bin",
                "media_type": "text/plain",
            }]), ValueError, "must declare bytes and sha256 or checksum_sidecar"),
            (base_manifest(published_artifacts=[{
                "name": "a.bin",
                "media_type": "text/plain",
                "bytes": 1,
            }]), ValueError, "must declare bytes and sha256 or checksum_sidecar"),
            (base_manifest(published_artifacts=[{
                "name": "a.bin",
                "media_type": "text/plain",
                "sha256": "a" * 64,
            }]), ValueError, "must declare bytes and sha256 or checksum_sidecar"),
            (base_manifest(published_artifacts=[{
                "name": "a.zip",
                "media_type": "application/zip",
                "checksum_sidecar": "a.zip",
            }]), ValueError, "checksum_sidecar is invalid"),
            (base_manifest(published_artifacts=[{
                "name": "a.zip",
                "media_type": "application/zip",
                "checksum_sidecar": "manifest.json",
            }]), ValueError, "checksum_sidecar is invalid"),
            (base_manifest(published_artifacts=[
                {
                    "name": "a.zip",
                    "media_type": "application/zip",
                    "checksum_sidecar": "a.zip.sha256",
                },
                declared("a.zip.sha256", "text/plain", required=False),
            ]), ValueError, "must be required"),
        ]
        for manifest, error_type, message in cases:
            with self.subTest(message=message, manifest=manifest):
                with self.assertRaisesRegex(error_type, message):
                    parse_published_artifacts(
                        manifest,
                        expect_engine="cad-step-v1",
                        expect_engine_version="2.1.0",
                    )

    def test_file_checks_symlinks_sidecars_and_required_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            step = b"step"
            digest = hashlib.sha256(step).hexdigest()
            (root / "model.step").write_bytes(step)
            (root / "model.step.link").symlink_to(root / "model.step")
            write_manifest(
                root,
                base_manifest(published_artifacts=[
                    declared("model.step.link", "model/step", bytes=len(step), sha256=digest),
                ]),
            )
            with self.assertRaisesRegex(ValueError, "symlink"):
                load_publication_artifacts(root)

            write_manifest(
                root,
                base_manifest(published_artifacts=[
                    declared("model.step", "model/step", bytes=len(step), sha256="0" * 64),
                ]),
            )
            with self.assertRaisesRegex(ValueError, "hash does not match manifest"):
                load_publication_artifacts(root)

            write_manifest(
                root,
                base_manifest(published_artifacts=[
                    declared("model.step", "model/step", bytes=99, sha256=digest),
                ]),
            )
            with self.assertRaisesRegex(ValueError, "size does not match manifest"):
                load_publication_artifacts(root)

            write_manifest(
                root,
                base_manifest(published_artifacts=[
                    declared("missing.step", "model/step"),
                ]),
            )
            with self.assertRaisesRegex(ValueError, "missing.step is missing"):
                load_publication_artifacts(root)

            bundle = b"PK\x03\x04bundle"
            (root / "bundle.zip").write_bytes(bundle)
            bundle_digest = hashlib.sha256(bundle).hexdigest()
            sidecar = f"{bundle_digest}  bundle.zip\n"
            (root / "bundle.zip.sha256").write_text(sidecar, encoding="ascii")
            write_manifest(
                root,
                base_manifest(published_artifacts=[{
                    "name": "bundle.zip",
                    "media_type": "application/zip",
                    "checksum_sidecar": "bundle.zip.sha256",
                }]),
            )
            _, resolved = load_publication_artifacts(root)
            self.assertEqual(
                [item.name for item in resolved],
                ["manifest.json", "bundle.zip", "bundle.zip.sha256"],
            )
            sidecar_item = next(item for item in resolved if item.name == "bundle.zip.sha256")
            self.assertEqual(sidecar_item.media_type, "text/plain")
            self.assertEqual(sidecar_item.data, sidecar.encode("ascii"))

            (root / "bundle.zip.sha256").write_text("0" * 64 + "  bundle.zip\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "bundle hash does not match"):
                load_publication_artifacts(root)

            (root / "bundle.zip.sha256").write_text(sidecar, encoding="ascii")
            write_manifest(
                root,
                base_manifest(published_artifacts=[
                    {
                        "name": "bundle.zip",
                        "media_type": "application/zip",
                        "checksum_sidecar": "bundle.zip.sha256",
                    },
                    declared(
                        "bundle.zip.sha256",
                        "text/plain",
                        bytes=len(sidecar),
                        sha256=hashlib.sha256(sidecar.encode("ascii")).hexdigest(),
                    ),
                ]),
            )
            _, resolved = load_publication_artifacts(root)
            self.assertEqual(
                [item.name for item in resolved],
                ["manifest.json", "bundle.zip", "bundle.zip.sha256"],
            )

            (root / "manifest.json").unlink()
            (root / "manifest.json").symlink_to(root / "other.json")
            with self.assertRaisesRegex(ValueError, "symlink"):
                load_publication_artifacts(root)


if __name__ == "__main__":
    unittest.main()
