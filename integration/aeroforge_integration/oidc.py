"""Server-side OIDC JWT validation and tenant/project principal mapping.

The local SQLite harness keeps its explicit operator bearer token. This module
is the production authentication boundary: it requires a deployment-supplied
JWKS file, verifies issuer/audience/expiry/signing algorithm, and maps only
known role strings. It never discovers keys from an arbitrary request URL.

The mounted JWKS file can be rotated while the API is running. The authenticator
detects a changed file signature (inode, mtime, size) on the next request,
reloads on an unknown key id, and also refreshes periodically. A reload is
atomic and fail safe: an invalid or unreadable replacement file keeps the
previous valid key set and logs a warning without including key material.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any

try:
    import jwt
except ImportError as exc:  # pragma: no cover - exercised by image preflight
    raise RuntimeError("production OIDC requires PyJWT and cryptography") from exc


KNOWN_ROLES = frozenset({"viewer", "engineer", "reviewer", "export_officer", "admin"})
ALGORITHMS = ("RS256", "ES256")
MAX_JWKS_BYTES = 1_048_576
JWKS_REFRESH_SECONDS = 300.0
MIN_FORCE_RELOAD_SECONDS = 0.25
PRIVATE_JWK_FIELDS = ("d", "p", "q", "dp", "dq", "qi", "oth")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Principal:
    subject: str
    tenant_id: str
    roles: frozenset[str]
    issuer: str
    project_ids: frozenset[str] = frozenset()

    def has_role(self, role: str) -> bool:
        return role in self.roles


class OidcAuthenticator:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_file: Path,
        refresh_seconds: float = JWKS_REFRESH_SECONDS,
        max_jwks_bytes: int = MAX_JWKS_BYTES,
    ):
        if not issuer.startswith("https://"):
            raise ValueError("OIDC issuer must use HTTPS")
        if not audience:
            raise ValueError("OIDC audience is required")
        if refresh_seconds < 0:
            raise ValueError("OIDC JWKS refresh interval must not be negative")
        if max_jwks_bytes < 1:
            raise ValueError("OIDC JWKS size limit must be positive")
        self.issuer = issuer
        self.audience = audience
        self.jwks_file = jwks_file
        self._refresh_seconds = float(refresh_seconds)
        self._max_jwks_bytes = int(max_jwks_bytes)
        self._lock = threading.RLock()
        keys, signature = self._read_keys_from_disk()
        now = time.monotonic()
        self._keys: dict[str, Any] = keys
        self._jwks_signature: tuple[int, int, int, int] | None = signature
        self._failed_signature: tuple[int, int, int, int] | None = None
        self._has_failed_signature = False
        self._last_attempt_at = now
        self._last_force_attempt_at = 0.0

    def _stat_signature(self) -> tuple[int, int, int, int] | None:
        try:
            stat = self.jwks_file.stat()
        except OSError:
            return None
        return (stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)

    def _read_keys_from_disk(self) -> tuple[dict[str, Any], tuple[int, int, int, int]]:
        try:
            with self.jwks_file.open("rb") as handle:
                stat = os.fstat(handle.fileno())
                if stat.st_size <= 0 or stat.st_size > self._max_jwks_bytes:
                    raise ValueError("OIDC JWKS file is empty or exceeds the size limit")
                raw_bytes = handle.read(self._max_jwks_bytes + 1)
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)
        except OSError as exc:
            raise ValueError("cannot load OIDC JWKS file") from exc
        if len(raw_bytes) > self._max_jwks_bytes:
            raise ValueError("OIDC JWKS file exceeds the size limit")
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("cannot load OIDC JWKS file: invalid JSON") from exc
        keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(keys, list) or not keys:
            raise ValueError("OIDC JWKS must contain a non-empty keys array")

        result: dict[str, Any] = {}
        for raw in keys:
            if not isinstance(raw, dict):
                continue
            if any(field in raw for field in PRIVATE_JWK_FIELDS):
                raise ValueError("OIDC JWKS must not contain private key material")
            if raw.get("kty") not in {"RSA", "EC"}:
                continue
            kid = raw.get("kid")
            alg = raw.get("alg")
            if not isinstance(kid, str) or alg not in ALGORITHMS:
                continue
            if kid in result:
                raise ValueError("OIDC JWKS contains duplicate key ids")
            try:
                result[kid] = jwt.PyJWK.from_dict(raw).key
            except Exception as exc:  # noqa: BLE001 - fail closed on malformed keys
                raise ValueError("OIDC JWKS contains an invalid signing key") from exc
        if not result:
            raise ValueError("OIDC JWKS contains no supported RS256/ES256 keys")
        return result, signature

    def _load_keys(self) -> dict[str, Any]:
        """Compatibility helper returning the current validated key map."""
        keys, _signature = self._read_keys_from_disk()
        return keys

    def _reload_if_due(self, *, force: bool = False) -> bool:
        """Reload the JWKS file when changed, when forced, or when the TTL expires.

        The lock makes the check and swap atomic for concurrent requests. If the
        replacement file is invalid or unreadable, the existing key set stays
        active and a warning is logged without the file path or file contents.
        """
        now = time.monotonic()
        with self._lock:
            current_signature = self._stat_signature()
            changed = (
                current_signature != self._jwks_signature
                and not (
                    self._has_failed_signature
                    and current_signature == self._failed_signature
                )
            )
            failed_same = (
                self._has_failed_signature and current_signature == self._failed_signature
            )
            if force:
                if failed_same:
                    due = (now - self._last_attempt_at) >= self._refresh_seconds
                else:
                    due = changed or (
                        (now - self._last_force_attempt_at) >= MIN_FORCE_RELOAD_SECONDS
                    )
            else:
                due = changed or ((now - self._last_attempt_at) >= self._refresh_seconds)
            if not due:
                return False
            self._last_attempt_at = now
            if force:
                self._last_force_attempt_at = now
            try:
                keys, signature = self._read_keys_from_disk()
            except Exception as exc:  # noqa: BLE001 - keep previous valid keys
                self._failed_signature = current_signature
                self._has_failed_signature = True
                logger.warning(
                    "OIDC JWKS reload failed; keeping previous keys (%s)",
                    type(exc).__name__,
                )
                return False
            self._keys = keys
            self._jwks_signature = signature
            self._failed_signature = None
            self._has_failed_signature = False
            logger.info("OIDC JWKS reloaded: %d usable key(s)", len(keys))
            return True

    def _key_for(self, kid: str) -> Any | None:
        self._reload_if_due()
        with self._lock:
            key = self._keys.get(kid)
        if key is not None:
            return key
        # Unknown key id: make one bounded reload attempt so a newly published
        # key works before the periodic refresh, then reject if it is still
        # unknown.
        self._reload_if_due(force=True)
        with self._lock:
            return self._keys.get(kid)

    def authenticate(self, token: str) -> Principal:
        if not token or len(token) > 16_384:
            raise ValueError("bearer token is missing or exceeds the request limit")
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            algorithm = header.get("alg")
            if algorithm not in ALGORITHMS or not isinstance(kid, str):
                raise ValueError("token uses an unapproved algorithm or unknown key id")
            key = self._key_for(kid)
            if key is None:
                raise ValueError("token uses an unapproved algorithm or unknown key id")
            claims = jwt.decode(
                token,
                key,
                algorithms=list(ALGORITHMS),
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except Exception as exc:
            raise ValueError("OIDC token verification failed") from exc

        subject = claims.get("sub")
        tenant_id = claims.get("tenant_id") or claims.get("tid")
        if not isinstance(subject, str) or not subject:
            raise ValueError("OIDC token has no subject")
        if not isinstance(tenant_id, str) or not tenant_id:
            raise ValueError("OIDC token has no tenant_id/tid claim")
        raw_roles = claims.get("roles", [])
        if isinstance(raw_roles, str):
            raw_roles = [raw_roles]
        elif not isinstance(raw_roles, (list, tuple)):
            raw_roles = []
        roles = frozenset(role for role in raw_roles if isinstance(role, str) and role in KNOWN_ROLES)
        raw_projects = claims.get("project_ids", [])
        if isinstance(raw_projects, str):
            raw_projects = [raw_projects]
        elif not isinstance(raw_projects, (list, tuple)):
            raw_projects = []
        projects = frozenset(value for value in raw_projects if isinstance(value, str))
        return Principal(subject, tenant_id, roles, self.issuer, projects)


def authorize_project(principal: Principal, *, tenant_id: str, project_id: str, required_role: str | None = None) -> None:
    """Fail closed on tenant mismatch, project mismatch, or missing role."""
    if principal.tenant_id != tenant_id:
        raise PermissionError("tenant authorization failed")
    if project_id not in principal.project_ids:
        raise PermissionError("project authorization failed")
    if required_role and not principal.has_role(required_role) and not principal.has_role("admin"):
        raise PermissionError("role authorization failed")
