"""Content-addressed artifact-store contract and implementations.

The local implementation is useful for tests and operator dry runs. Production
uses an S3-compatible store and keeps only the object key/digest in PostgreSQL.
Both implementations verify the digest on read so corrupted bytes fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
import urllib.request


@dataclass(frozen=True)
class StoredArtifact:
    sha256: str
    bytes: int
    object_key: str


class ArtifactStore(Protocol):
    def put(self, data: bytes, *, media_type: str) -> StoredArtifact: ...
    def get(self, sha256: str) -> bytes: ...
    def delete(self, sha256: str) -> None: ...


def _validate_digest(digest: str) -> str:
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("artifact digest must be lowercase SHA-256")
    return digest


class LocalContentAddressedStore:
    """Test-only store; not a production durability or access-control boundary."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def _path(self, digest: str) -> Path:
        digest = _validate_digest(digest)
        path = (self.root / digest[:2] / digest).resolve()
        if self.root not in path.parents:
            raise ValueError("artifact path escapes the store root")
        return path

    def put(self, data: bytes, *, media_type: str) -> StoredArtifact:
        del media_type  # media type belongs in PostgreSQL metadata.
        if not isinstance(data, bytes):
            raise TypeError("artifact data must be bytes")
        digest = hashlib.sha256(data).hexdigest()
        destination = self._path(digest)
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        if destination.exists():
            existing = destination.read_bytes()
            if hashlib.sha256(existing).hexdigest() != digest:
                raise IOError("existing content-addressed object is corrupted")
        else:
            fd, temporary = tempfile.mkstemp(prefix=f".{digest}.", dir=destination.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(temporary, 0o600)
                os.replace(temporary, destination)
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        return StoredArtifact(digest, len(data), f"sha256/{digest[:2]}/{digest}")

    def get(self, sha256: str) -> bytes:
        path = self._path(sha256)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise IOError("artifact digest mismatch; refusing corrupted object")
        return data

    def delete(self, sha256: str) -> None:
        self._path(sha256).unlink(missing_ok=True)


_BUCKET_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,61}[A-Za-z0-9]$")
_SAFE_KEY_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")


class S3ContentAddressedStore:
    """S3-compatible content-addressed artifact store using AWS Signature V4.

    The URL carries only the bucket and prefix (`s3://bucket/prefix`).
    Credentials come from the caller/environment and are never placed in the
    URL or stored in PostgreSQL. Requests use path-style addressing so the same
    implementation works with AWS S3 and S3-compatible services (for example
    MinIO). Non-local endpoints must use HTTPS.
    """

    def __init__(
        self,
        *,
        bucket: str,
        prefix: str = "",
        endpoint: str | None = None,
        region: str = "us-east-1",
        access_key: str,
        secret_key: str,
        session_token: str | None = None,
        timeout_seconds: float = 30.0,
        urlopen: Callable[..., Any] | None = None,
    ):
        if not isinstance(bucket, str) or not _BUCKET_PATTERN.fullmatch(bucket):
            raise ValueError("S3 bucket name is invalid")
        normalized_prefix = prefix.strip("/")
        if normalized_prefix:
            segments = normalized_prefix.split("/")
            if any(
                segment in {".", ".."} or not _SAFE_KEY_SEGMENT.fullmatch(segment)
                for segment in segments
            ):
                raise ValueError("S3 prefix contains an unsafe path segment")
        self.bucket = bucket
        self.prefix = normalized_prefix
        if not isinstance(region, str) or not region or not re.fullmatch(r"[A-Za-z0-9-]+", region):
            raise ValueError("S3 region is invalid")
        self.region = region
        if not isinstance(access_key, str) or not access_key or any(c.isspace() for c in access_key):
            raise ValueError("S3 access key is required")
        if not isinstance(secret_key, str) or not secret_key or any(c.isspace() for c in secret_key):
            raise ValueError("S3 secret key is required")
        if session_token is not None and (not isinstance(session_token, str) or not session_token):
            raise ValueError("S3 session token must be non-empty when supplied")
        self.access_key = access_key
        self.secret_key = secret_key
        self.session_token = session_token
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("S3 timeout must be positive")
        self.timeout_seconds = float(timeout_seconds)

        endpoint = endpoint or f"https://s3.{region}.amazonaws.com"
        parsed = urlsplit(endpoint)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("S3 endpoint must be an HTTP(S) URL")
        if parsed.username or parsed.password:
            raise ValueError("S3 endpoint must not contain credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("S3 endpoint must not contain a query or fragment")
        host = parsed.hostname.lower()
        if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("S3 endpoint must use HTTPS except for localhost")
        endpoint_segments = [segment for segment in parsed.path.split("/") if segment]
        if any(segment in {".", ".."} for segment in endpoint_segments):
            raise ValueError("S3 endpoint path contains an unsafe path segment")
        port = f":{parsed.port}" if parsed.port is not None else ""
        display_host = f"[{host}]" if ":" in host else host
        self._scheme = parsed.scheme
        self._host = f"{display_host}{port}"
        self._endpoint_path = parsed.path.rstrip("/")
        self._urlopen = urlopen or urllib.request.urlopen

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        access_key: str,
        secret_key: str,
        endpoint: str | None = None,
        region: str = "us-east-1",
        session_token: str | None = None,
        timeout_seconds: float = 30.0,
        urlopen: Callable[..., Any] | None = None,
    ) -> "S3ContentAddressedStore":
        parsed = urlsplit(url)
        if (
            parsed.scheme != "s3"
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("S3 artifact store URL must be s3://bucket/prefix")
        return cls(
            bucket=parsed.netloc,
            prefix=parsed.path.strip("/"),
            endpoint=endpoint,
            region=region,
            access_key=access_key,
            secret_key=secret_key,
            session_token=session_token,
            timeout_seconds=timeout_seconds,
            urlopen=urlopen,
        )

    def _object_key(self, digest: str) -> str:
        digest = _validate_digest(digest)
        suffix = f"sha256/{digest[:2]}/{digest}"
        return f"{self.prefix}/{suffix}" if self.prefix else suffix

    def _canonical_path(self, key: str) -> str:
        raw = f"{self._endpoint_path}/{self.bucket}/{key}"
        return quote(raw, safe="/-_.~")

    def _sign(
        self,
        method: str,
        path: str,
        payload_hash: str,
        amz_date: str,
        date_stamp: str,
    ) -> dict[str, str]:
        canonical_headers_map = {
            "host": self._host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if self.session_token:
            canonical_headers_map["x-amz-security-token"] = self.session_token
        signed_names = sorted(canonical_headers_map)
        canonical_headers = "".join(
            f"{name}:{canonical_headers_map[name]}\n" for name in signed_names
        )
        signed_headers = ";".join(signed_names)
        canonical_request = "\n".join(
            [
                method,
                path,
                "",
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )

        def sign(key: bytes, message: str) -> bytes:
            return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

        signing_key = sign(
            sign(sign(sign(("AWS4" + self.secret_key).encode("utf-8"), date_stamp), self.region), "s3"),
            "aws4_request",
        )
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        headers = {
            "Authorization": authorization,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if self.session_token:
            headers["x-amz-security-token"] = self.session_token
        return headers

    def _request(self, method: str, key: str, body: bytes | None = None) -> bytes:
        path = self._canonical_path(key)
        url = f"{self._scheme}://{self._host}{path}"
        payload = b"" if body is None else body
        payload_hash = hashlib.sha256(payload).hexdigest()
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        headers = self._sign(method, path, payload_hash, amz_date, date_stamp)
        request = urllib.request.Request(
            url,
            data=None if body is None else payload,
            headers=headers,
            method=method,
        )
        try:
            with self._urlopen(request, timeout=self.timeout_seconds) as response:
                status = getattr(response, "status", 200)
                if not 200 <= int(status) < 300:
                    raise OSError(f"S3 {method} failed with status {status}")
                return response.read() if method == "GET" else b""
        except HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError("S3 object not found") from exc
            raise OSError(f"S3 {method} failed with status {exc.code}") from exc
        except URLError as exc:
            raise OSError(f"S3 {method} request failed") from exc

    def put(self, data: bytes, *, media_type: str) -> StoredArtifact:
        del media_type  # media type belongs in PostgreSQL metadata.
        if not isinstance(data, bytes):
            raise TypeError("artifact data must be bytes")
        digest = hashlib.sha256(data).hexdigest()
        key = self._object_key(digest)
        self._request("PUT", key, body=data)
        return StoredArtifact(digest, len(data), key)

    def get(self, sha256: str) -> bytes:
        digest = _validate_digest(sha256)
        data = self._request("GET", self._object_key(digest))
        if hashlib.sha256(data).hexdigest() != digest:
            raise IOError("artifact digest mismatch; refusing corrupted object")
        return data

    def delete(self, sha256: str) -> None:
        digest = _validate_digest(sha256)
        try:
            self._request("DELETE", self._object_key(digest))
        except FileNotFoundError:
            pass

    def probe(self) -> None:
        """Check endpoint reachability and read credentials without mutating data.

        A HEAD for a fixed sentinel key that valid engines never publish returns
        404 when the endpoint and credentials are usable; authorization or
        connectivity failures raise. The API readiness probe uses this check.
        """
        sentinel = hashlib.sha256(b"").hexdigest()
        try:
            self._request("HEAD", self._object_key(sentinel))
        except FileNotFoundError:
            return


def artifact_store_from_env(url: str) -> S3ContentAddressedStore:
    """Build the S3-compatible artifact store from deployment environment values."""
    endpoint = os.getenv("AEROFORGE_S3_ENDPOINT") or None
    region = (
        os.getenv("AEROFORGE_S3_REGION")
        or os.getenv("AWS_REGION")
        or os.getenv("AWS_DEFAULT_REGION")
        or "us-east-1"
    )
    access_key = os.getenv("AEROFORGE_S3_ACCESS_KEY") or os.getenv("AWS_ACCESS_KEY_ID") or ""
    secret_key = os.getenv("AEROFORGE_S3_SECRET_KEY") or os.getenv("AWS_SECRET_ACCESS_KEY") or ""
    session_token = os.getenv("AEROFORGE_S3_SESSION_TOKEN") or os.getenv("AWS_SESSION_TOKEN") or None
    return S3ContentAddressedStore.from_url(
        url,
        endpoint=endpoint,
        region=region,
        access_key=access_key,
        secret_key=secret_key,
        session_token=session_token,
    )
