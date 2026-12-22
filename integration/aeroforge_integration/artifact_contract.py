"""Manifest-driven artifact publication contract.

Engines write a top-level ``manifest.json`` with schema
``aeroforge.run-bundle.v2``. The manifest declares the engine ID/version and a
``published_artifacts`` list. Each descriptor names a top-level file, its media
type, and either a declared size and SHA-256 or a checksum sidecar. The worker
always publishes the manifest itself and only the declared files plus any
named checksum sidecar companion, after validating paths, symlinks, declared
hashes/sizes, and sidecar digests.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from .engines import ENGINE_VERSION_PATTERN, is_valid_engine_id

MANIFEST_SCHEMA = "aeroforge.run-bundle.v2"
MANIFEST_NAME = "manifest.json"
MANIFEST_MEDIA_TYPE = "application/json"
ARTIFACT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MEDIA_TYPE_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,63}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,63}$"
)
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MAX_PUBLISHED_ARTIFACTS = 64
_MAX_MANIFEST_BYTES = 1_048_576
_ALLOWED_DESCRIPTOR_KEYS = frozenset({
    "name",
    "media_type",
    "required",
    "bytes",
    "sha256",
    "checksum_sidecar",
})


def is_valid_artifact_name(value: Any) -> bool:
    return isinstance(value, str) and bool(ARTIFACT_NAME_PATTERN.fullmatch(value))


def is_valid_media_type(value: Any) -> bool:
    return isinstance(value, str) and bool(MEDIA_TYPE_PATTERN.fullmatch(value))


@dataclass(frozen=True)
class PublishedArtifactSpec:
    name: str
    media_type: str
    required: bool = True
    bytes: int | None = None
    sha256: str | None = None
    checksum_sidecar: str | None = None


@dataclass(frozen=True)
class ResolvedArtifact:
    name: str
    media_type: str
    data: bytes
    sha256: str
    bytes: int

    def descriptor(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "media_type": self.media_type,
            "bytes": self.bytes,
            "sha256": self.sha256,
        }


def parse_published_artifacts(
    manifest: Any,
    *,
    expect_engine: str | None = None,
    expect_engine_version: str | None = None,
) -> tuple[PublishedArtifactSpec, ...]:
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain a JSON object")
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ValueError(f"manifest.json schema must be {MANIFEST_SCHEMA}")
    engine = manifest.get("engine")
    if not is_valid_engine_id(engine):
        raise ValueError("manifest.json engine is missing or invalid")
    if expect_engine is not None and engine != expect_engine:
        raise ValueError("manifest.json engine does not match the job engine")
    version = manifest.get("engine_version")
    if not isinstance(version, str) or not ENGINE_VERSION_PATTERN.fullmatch(version):
        raise ValueError("manifest.json engine_version is missing or invalid")
    if expect_engine_version is not None and version != expect_engine_version:
        raise ValueError("manifest.json engine_version does not match the registered engine")
    raw_specs = manifest.get("published_artifacts")
    if not isinstance(raw_specs, list) or not raw_specs:
        raise ValueError("manifest.json published_artifacts must be a non-empty list")
    if len(raw_specs) > MAX_PUBLISHED_ARTIFACTS:
        raise ValueError("manifest.json declares too many published artifacts")
    specs: list[PublishedArtifactSpec] = []
    names: set[str] = set()
    for raw in raw_specs:
        if not isinstance(raw, dict):
            raise ValueError("published artifact descriptor must be a JSON object")
        unknown = set(raw) - _ALLOWED_DESCRIPTOR_KEYS
        if unknown:
            raise ValueError("published artifact descriptor has unknown fields")
        name = raw.get("name")
        if not is_valid_artifact_name(name):
            raise ValueError("published artifact name is invalid")
        if name == MANIFEST_NAME:
            raise ValueError("manifest.json is always published and must not be listed")
        if name in names:
            raise ValueError(f"duplicate published artifact name {name}")
        media_type = raw.get("media_type")
        if not is_valid_media_type(media_type):
            raise ValueError(f"published artifact {name} media_type is invalid")
        required = raw.get("required", True)
        if not isinstance(required, bool):
            raise ValueError(f"published artifact {name} required must be boolean")
        size = raw.get("bytes")
        if size is not None and (
            isinstance(size, bool) or not isinstance(size, int) or size < 0
        ):
            raise ValueError(f"published artifact {name} bytes must be a non-negative integer")
        digest = raw.get("sha256")
        if digest is not None and (
            not isinstance(digest, str) or not SHA256_HEX_PATTERN.fullmatch(digest)
        ):
            raise ValueError(f"published artifact {name} sha256 must be lowercase SHA-256 hex")
        sidecar = raw.get("checksum_sidecar")
        if sidecar is not None:
            if not is_valid_artifact_name(sidecar) or sidecar in {name, MANIFEST_NAME}:
                raise ValueError(f"published artifact {name} checksum_sidecar is invalid")
        if sidecar is None and (size is None or digest is None):
            raise ValueError(
                f"published artifact {name} must declare bytes and sha256 or checksum_sidecar"
            )
        specs.append(
            PublishedArtifactSpec(
                name=name,
                media_type=media_type,
                required=required,
                bytes=size,
                sha256=digest,
                checksum_sidecar=sidecar,
            )
        )
        names.add(name)
    by_name = {spec.name: spec for spec in specs}
    for spec in specs:
        if spec.checksum_sidecar is not None:
            sidecar_spec = by_name.get(spec.checksum_sidecar)
            if sidecar_spec is not None:
                if not sidecar_spec.required:
                    raise ValueError(
                        f"published artifact {spec.name} checksum_sidecar must be required"
                    )
    return tuple(specs)


def parse_sidecar_digest(data: bytes) -> str:
    try:
        parts = data.decode("ascii").split()
    except UnicodeDecodeError as exc:
        raise ValueError("bundle checksum sidecar is not ASCII") from exc
    if not parts or not SHA256_HEX_PATTERN.fullmatch(parts[0]):
        raise ValueError("bundle checksum sidecar is malformed")
    return parts[0]


def read_artifact_file(workdir: Path, name: str) -> bytes:
    if not is_valid_artifact_name(name):
        raise ValueError(f"artifact name {name!r} is invalid")
    root = workdir.resolve(strict=True)
    path = root / name
    if path.is_symlink():
        raise ValueError(f"artifact {name} must not be a symlink")
    try:
        resolved = path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"artifact {name} is missing") from exc
    if resolved.parent != root or not resolved.is_file():
        raise ValueError(f"artifact {name} escapes the work directory")
    return resolved.read_bytes()


def load_publication_artifacts(
    workdir: Path,
    *,
    expect_engine: str | None = None,
    expect_engine_version: str | None = None,
) -> tuple[dict[str, Any], tuple[ResolvedArtifact, ...]]:
    """Read and validate the manifest publication contract from ``workdir``."""
    root = workdir.resolve(strict=True)
    manifest_bytes = read_artifact_file(root, MANIFEST_NAME)
    if len(manifest_bytes) > _MAX_MANIFEST_BYTES:
        raise ValueError("manifest.json exceeds 1 MiB")
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manifest.json is not valid JSON") from exc
    specs = parse_published_artifacts(
        manifest,
        expect_engine=expect_engine,
        expect_engine_version=expect_engine_version,
    )
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    resolved: list[ResolvedArtifact] = [
        ResolvedArtifact(
            name=MANIFEST_NAME,
            media_type=MANIFEST_MEDIA_TYPE,
            data=manifest_bytes,
            sha256=manifest_digest,
            bytes=len(manifest_bytes),
        )
    ]
    resolved_names = {artifact.name for artifact in resolved}
    actual_digests: dict[str, str] = {}
    for spec in specs:
        try:
            data = read_artifact_file(root, spec.name)
        except FileNotFoundError:
            if not spec.required:
                continue
            raise ValueError(f"artifact {spec.name} is missing") from None
        actual_sha = hashlib.sha256(data).hexdigest()
        if spec.bytes is not None and len(data) != spec.bytes:
            raise ValueError(f"artifact {spec.name} size does not match manifest")
        if spec.sha256 is not None and actual_sha != spec.sha256:
            raise ValueError(f"artifact {spec.name} hash does not match manifest")
        resolved.append(
            ResolvedArtifact(
                name=spec.name,
                media_type=spec.media_type,
                data=data,
                sha256=actual_sha,
                bytes=len(data),
            )
        )
        resolved_names.add(spec.name)
        actual_digests[spec.name] = actual_sha
    for spec in specs:
        if spec.checksum_sidecar is None or spec.name not in actual_digests:
            continue
        try:
            sidecar_bytes = read_artifact_file(root, spec.checksum_sidecar)
        except FileNotFoundError:
            raise ValueError(f"artifact {spec.checksum_sidecar} is missing") from None
        expected = parse_sidecar_digest(sidecar_bytes)
        if expected != actual_digests[spec.name]:
            raise ValueError("bundle hash does not match checksum sidecar")
        if spec.checksum_sidecar not in resolved_names:
            resolved.append(
                ResolvedArtifact(
                    name=spec.checksum_sidecar,
                    media_type="text/plain",
                    data=sidecar_bytes,
                    sha256=hashlib.sha256(sidecar_bytes).hexdigest(),
                    bytes=len(sidecar_bytes),
                )
            )
            resolved_names.add(spec.checksum_sidecar)
    return manifest, tuple(resolved)


def publication_descriptors(bundle_name: str) -> list[dict[str, Any]]:
    if not is_valid_artifact_name(bundle_name) or bundle_name == MANIFEST_NAME:
        raise ValueError("bundle artifact name is invalid")
    sidecar_name = f"{bundle_name}.sha256"
    if len(sidecar_name) > 128 or not is_valid_artifact_name(sidecar_name):
        raise ValueError("checksum sidecar artifact name is invalid")
    return [
        {
            "name": bundle_name,
            "media_type": "application/zip",
            "required": True,
            "checksum_sidecar": sidecar_name,
        },
    ]

