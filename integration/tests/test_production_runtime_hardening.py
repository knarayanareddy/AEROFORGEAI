from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
import jwt

from aeroforge_integration.config import Settings
from aeroforge_integration.http_security import FixedWindowRateLimiter, RateLimitMiddleware
from aeroforge_integration.oidc import OidcAuthenticator
from aeroforge_integration.postgres_store import PostgresJobStore
from aeroforge_integration.production_app import create_production_app

IMAGE = "registry.test/aeroforge/runner@sha256:" + "a" * 64
ISSUER = "https://issuer.example.test"
AUDIENCE = "aeroforge"


class _ReadyCursor:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, *_args, **_kwargs):
        return None

    def fetchone(self):
        return {"?column?": 1}


class _ReadyConnection:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return _ReadyCursor()


class _ReadyStore(PostgresJobStore):
    def __init__(self):
        super().__init__("postgresql://local-contract/aeroforge", connect=lambda *_args, **_kwargs: None)

    def connection(self):
        return _ReadyConnection()


class _UnreachableArtifactStore:
    def get(self, sha256: str) -> bytes:
        raise OSError("unreachable")

    def put(self, data: bytes, *, media_type: str):
        raise OSError("unreachable")

    def delete(self, sha256: str) -> None:
        raise OSError("unreachable")

    def probe(self) -> None:
        raise OSError("artifact store unreachable")


class RateLimitHardeningTests(unittest.TestCase):
    def test_health_is_exempt_and_bearer_tokens_get_independent_quota(self):
        app = FastAPI()
        limiter = FixedWindowRateLimiter(limit=1, window_seconds=60)
        app.add_middleware(RateLimitMiddleware, limiter=limiter)

        @app.get("/health/live")
        def live():
            return {"status": "ok"}

        @app.get("/v1/ping")
        def ping():
            return {"ok": True}

        client = TestClient(app)
        for _ in range(3):
            self.assertEqual(client.get("/health/live").status_code, 200)
        self.assertEqual(
            client.get("/v1/ping", headers={"Authorization": "Bearer token-one"}).status_code,
            200,
        )
        self.assertEqual(
            client.get("/v1/ping", headers={"Authorization": "Bearer token-one"}).status_code,
            429,
        )
        # Same client IP (the reverse proxy) but a different signed-in user.
        self.assertEqual(
            client.get("/v1/ping", headers={"Authorization": "Bearer token-two"}).status_code,
            200,
        )
        # The limiter must hold only digests, never raw bearer tokens.
        keys = list(limiter._hits)
        self.assertTrue(any(key.startswith("bearer:") for key in keys))
        self.assertFalse(any("token-one" in key or "token-two" in key for key in keys))


class ReadinessHardeningTests(unittest.TestCase):
    def test_readiness_fails_when_artifact_store_probe_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
            public_jwk["kid"] = "runtime-key"
            public_jwk["alg"] = "RS256"
            jwks = Path(tmp) / "jwks.json"
            jwks.write_text(json.dumps({"keys": [public_jwk]}), encoding="utf-8")
            settings = Settings(
                profile="production",
                public_origin="https://app.example.test",
                storage_url="postgresql://local-contract/aeroforge",
                artifact_store_url="s3://aeroforge-artifacts/runs",
                oidc_issuer=ISSUER,
                oidc_audience=AUDIENCE,
                oidc_jwks_file=str(jwks),
                worker_image=IMAGE,
                worker_image_digest="sha256:" + "b" * 64,
                signing_key_ref="kms://aeroforge/signing-key",
                solver_network_disabled=True,
                worker_rootless=True,
                worker_read_only_root=True,
                worker_seccomp_profile="RuntimeDefault",
            )
            app = create_production_app(
                settings=settings,
                store=_ReadyStore(),
                artifact_store=_UnreachableArtifactStore(),
                authenticator=OidcAuthenticator(
                    issuer=ISSUER,
                    audience=AUDIENCE,
                    jwks_file=jwks,
                ),
                enabled=True,
            )
            client = TestClient(app)
            self.assertEqual(client.get("/health/live").status_code, 200)
            ready = client.get("/health/ready")
            self.assertEqual(ready.status_code, 503)
            self.assertIn("S3-compatible artifact store is not reachable", ready.json()["findings"])

    def test_initialization_error_is_logged_without_exposing_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_jwks = Path(tmp) / "private-secret-file-name.json"
            bad_jwks.write_text("not-json", encoding="utf-8")
            with self.assertLogs("aeroforge_integration.production_app", level="ERROR"):
                settings = Settings(
                    profile="production",
                    public_origin="https://app.example.test",
                    storage_url="postgresql://local-contract/aeroforge",
                    artifact_store_url="s3://aeroforge-artifacts/runs",
                    oidc_issuer=ISSUER,
                    oidc_audience=AUDIENCE,
                    oidc_jwks_file=str(bad_jwks),
                    worker_image=IMAGE,
                    worker_image_digest="sha256:" + "b" * 64,
                    signing_key_ref="kms://aeroforge/signing-key",
                    solver_network_disabled=True,
                    worker_rootless=True,
                    worker_read_only_root=True,
                    worker_seccomp_profile="RuntimeDefault",
                )
                app = create_production_app(
                    settings=settings,
                    store=_ReadyStore(),
                    artifact_store=_UnreachableArtifactStore(),
                    enabled=True,
                )
            ready = TestClient(app).get("/health/ready")
            self.assertEqual(ready.status_code, 503)
            findings = " ".join(ready.json()["findings"])
            self.assertIn("durable API adapter failed to initialize", findings)
            self.assertNotIn("private-secret-file-name", findings)
            self.assertNotIn("not-json", findings)


if __name__ == "__main__":
    unittest.main()
