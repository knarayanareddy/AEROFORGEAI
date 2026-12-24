"""OIDC claim validation, negative cases, JWKS rotation, and validator tests.

These tests use generated RSA/EC keys and temporary JWKS files. They do not
need a real identity provider, network access, or a cluster.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from aeroforge_integration.oidc import OidcAuthenticator, Principal, authorize_project

ISSUER = "https://issuer.example.test"
AUDIENCE = "aeroforge"
ROOT = Path(__file__).resolve().parents[2]
VALIDATOR = ROOT / "scripts" / "check-oidc-jwks.py"


def rsa_keypair() -> tuple[object, dict[str, object]]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    return private, jwk


def ec_keypair() -> tuple[object, dict[str, object]]:
    private = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
    return private, jwk


def public_jwk(private: object, kid: str, algorithm: str) -> dict[str, object]:
    if algorithm == "RS256":
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    elif algorithm == "ES256":
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
    else:
        raise ValueError(algorithm)
    jwk["kid"] = kid
    jwk["alg"] = algorithm
    jwk["use"] = "sig"
    return jwk


def write_jwks(path: Path, keys: list[dict[str, object]]) -> None:
    path.write_text(json.dumps({"keys": keys}), encoding="utf-8")


def make_token(
    private: object,
    *,
    kid: str,
    algorithm: str = "RS256",
    claims_override: dict[str, object] | None = None,
    omit: tuple[str, ...] = (),
    headers: dict[str, str] | None = None,
) -> str:
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-1",
        "tenant_id": "tenant-1",
        "roles": ["engineer"],
        "project_ids": ["project-1"],
        "iat": now,
        "exp": now + 600,
    }
    if claims_override:
        claims.update(claims_override)
    for key in omit:
        claims.pop(key, None)
    return jwt.encode(
        claims,
        private,
        algorithm=algorithm,
        headers={"kid": kid, **(headers or {})},
    )


def unsigned_none_token(kid: str = "rs-1") -> str:
    def b64(data: dict[str, object]) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    now = int(time.time())
    header = b64({"alg": "none", "kid": kid, "typ": "JWT"})
    payload = b64(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "user-1",
            "tenant_id": "tenant-1",
            "roles": ["engineer"],
            "project_ids": ["project-1"],
            "iat": now,
            "exp": now + 600,
        }
    )
    return f"{header}.{payload}."


class OidcClaimAndRotationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.jwks = self.tmp / "jwks.json"
        self.rsa_private, self.rsa_public = rsa_keypair()
        self.ec_private, self.ec_public = ec_keypair()
        self.rs_jwk = public_jwk(self.rsa_private, "rs-1", "RS256")
        self.ec_jwk = public_jwk(self.ec_private, "ec-1", "ES256")
        write_jwks(self.jwks, [self.rs_jwk, self.ec_jwk])
        self.auth = OidcAuthenticator(
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_file=self.jwks,
        )

    def test_valid_rs256_and_es256_tokens_and_claim_mapping(self):
        rs_token = make_token(self.rsa_private, kid="rs-1", algorithm="RS256")
        principal = self.auth.authenticate(rs_token)
        self.assertEqual(principal.subject, "user-1")
        self.assertEqual(principal.tenant_id, "tenant-1")
        self.assertEqual(principal.roles, frozenset({"engineer"}))
        self.assertEqual(principal.project_ids, frozenset({"project-1"}))
        self.assertEqual(principal.issuer, ISSUER)

        ec_token = make_token(self.ec_private, kid="ec-1", algorithm="ES256")
        principal_ec = self.auth.authenticate(ec_token)
        self.assertEqual(principal_ec.subject, "user-1")
        self.assertEqual(principal_ec.issuer, ISSUER)

        tid_token = make_token(
            self.rsa_private,
            kid="rs-1",
            omit=("tenant_id",),
            claims_override={"tid": "tenant-tid", "roles": "admin", "project_ids": "project-1"},
        )
        principal_tid = self.auth.authenticate(tid_token)
        self.assertEqual(principal_tid.tenant_id, "tenant-tid")
        self.assertEqual(principal_tid.roles, frozenset({"admin"}))
        self.assertEqual(principal_tid.project_ids, frozenset({"project-1"}))

        filtered = self.auth.authenticate(
            make_token(
                self.rsa_private,
                kid="rs-1",
                claims_override={"roles": ["engineer", "superuser", 42, None]},
            )
        )
        self.assertEqual(filtered.roles, frozenset({"engineer"}))

        non_list_roles = self.auth.authenticate(
            make_token(self.rsa_private, kid="rs-1", claims_override={"roles": {"engineer": True}})
        )
        self.assertEqual(non_list_roles.roles, frozenset())

        non_list_projects = self.auth.authenticate(
            make_token(self.rsa_private, kid="rs-1", claims_override={"project_ids": {"project-1": True}})
        )
        self.assertEqual(non_list_projects.project_ids, frozenset())

    def test_project_and_role_authorization(self):
        principal = self.auth.authenticate(
            make_token(self.rsa_private, kid="rs-1", claims_override={"roles": ["engineer"]})
        )
        authorize_project(principal, tenant_id="tenant-1", project_id="project-1", required_role="engineer")
        with self.assertRaises(PermissionError):
            authorize_project(principal, tenant_id="tenant-x", project_id="project-1")
        with self.assertRaises(PermissionError):
            authorize_project(principal, tenant_id="tenant-1", project_id="project-x")
        with self.assertRaises(PermissionError):
            authorize_project(principal, tenant_id="tenant-1", project_id="project-1", required_role="admin")
        admin = self.auth.authenticate(
            make_token(self.rsa_private, kid="rs-1", claims_override={"roles": ["admin"]})
        )
        authorize_project(admin, tenant_id="tenant-1", project_id="project-1", required_role="admin")
        viewer_without_membership = Principal("user-1", "tenant-1", frozenset({"viewer"}), ISSUER)
        with self.assertRaises(PermissionError):
            authorize_project(
                viewer_without_membership,
                tenant_id="tenant-1",
                project_id="project-1",
                required_role="engineer",
            )

    def test_invalid_claims_and_algorithms_are_rejected(self):
        now = int(time.time())
        cases: list[tuple[str, str]] = []
        cases.append(("wrong issuer", make_token(self.rsa_private, kid="rs-1", claims_override={"iss": "https://wrong.example.test"})))
        cases.append(("wrong audience", make_token(self.rsa_private, kid="rs-1", claims_override={"aud": "other-api"})))
        cases.append(("expired", make_token(self.rsa_private, kid="rs-1", claims_override={"iat": now - 120, "exp": now - 60})))
        for required in ("iat", "sub", "exp", "aud", "iss"):
            cases.append((f"missing {required}", make_token(self.rsa_private, kid="rs-1", omit=(required,))))
        cases.append(("unknown kid", make_token(self.rsa_private, kid="unknown", headers={"kid": "unknown"})))
        cases.append(("alg none", unsigned_none_token()))
        cases.append(("alg HS256", jwt.encode({"iss": ISSUER, "aud": AUDIENCE}, "s" * 32, algorithm="HS256", headers={"kid": "rs-1"})))
        other_private, _ = rsa_keypair()
        cases.append(("signature mismatch", make_token(other_private, kid="rs-1")))
        cases.append(("malformed token", "not.a.jwt"))
        cases.append(("empty token", ""))
        cases.append(("oversized token", "a" * 16_385))
        for name, token in cases:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.auth.authenticate(token)

    def test_initial_jwks_failures_are_fail_closed(self):
        cases = [
            "not-json",
            json.dumps([]),
            json.dumps({"keys": []}),
            json.dumps({"keys": [{"kty": "oct", "alg": "HS256", "kid": "symmetric", "k": "c2VjcmV0"}]}),
            json.dumps({"keys": [{**self.rs_jwk, "d": "private-material"}]}),
            json.dumps({"keys": [self.rs_jwk, self.rs_jwk]}),
            json.dumps({"keys": [{**self.rs_jwk, "kid": "bad", "alg": "RS512"}]}),
        ]
        for index, payload in enumerate(cases):
            with self.subTest(index=index):
                path = self.tmp / f"bad-{index}.json"
                path.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError):
                    OidcAuthenticator(issuer=ISSUER, audience=AUDIENCE, jwks_file=path)
        with self.assertRaises(ValueError):
            OidcAuthenticator(issuer=ISSUER, audience=AUDIENCE, jwks_file=self.tmp / "missing.json")
        with self.assertRaises(ValueError):
            OidcAuthenticator(issuer="http://issuer.example.test", audience=AUDIENCE, jwks_file=self.jwks)
        with self.assertRaises(ValueError):
            OidcAuthenticator(issuer=ISSUER, audience="", jwks_file=self.jwks)

    def test_size_limit_rejects_oversized_file(self):
        path = self.tmp / "large.json"
        path.write_text(json.dumps({"keys": [self.rs_jwk], "padding": "x" * 4096}), encoding="utf-8")
        with self.assertRaises(ValueError):
            OidcAuthenticator(issuer=ISSUER, audience=AUDIENCE, jwks_file=path, max_jwks_bytes=1024)

    def test_unknown_kid_triggers_single_reload_and_new_key_works(self):
        second_private, _ = rsa_keypair()
        second_jwk = public_jwk(second_private, "rs-2", "RS256")
        write_jwks(self.jwks, [self.rs_jwk, self.ec_jwk, second_jwk])
        token = make_token(second_private, kid="rs-2")
        principal = self.auth.authenticate(token)
        self.assertEqual(principal.subject, "user-1")

    def test_removed_key_stops_validating_after_file_change(self):
        token = make_token(self.rsa_private, kid="rs-1")
        self.assertEqual(self.auth.authenticate(token).subject, "user-1")
        write_jwks(self.jwks, [self.ec_jwk])
        with self.assertRaises(ValueError):
            self.auth.authenticate(token)

    def test_ttl_refresh_drops_removed_key_even_with_same_signature_view(self):
        short = OidcAuthenticator(
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_file=self.jwks,
            refresh_seconds=0.05,
        )
        token = make_token(self.rsa_private, kid="rs-1")
        self.assertEqual(short.authenticate(token).subject, "user-1")
        write_jwks(self.jwks, [self.ec_jwk])
        # Simulate a mount whose stat signature did not change; the TTL must
        # still force a reload and drop the removed key.
        short._jwks_signature = short._stat_signature()
        short._last_attempt_at -= 1.0
        with self.assertRaises(ValueError):
            short.authenticate(token)

    def test_invalid_replacement_keeps_previous_keys_and_recovers_later(self):
        token = make_token(self.rsa_private, kid="rs-1")
        self.jwks.write_text("not-json", encoding="utf-8")
        with self.assertLogs("aeroforge_integration.oidc", level="WARNING") as captured:
            self.assertEqual(self.auth.authenticate(token).subject, "user-1")
        self.assertTrue(any("keeping previous keys" in line for line in captured.output))
        self.assertNotIn("jwks.json", " ".join(captured.output))

        # A missing file must also keep the previous keys.
        self.jwks.unlink()
        self.assertEqual(self.auth.authenticate(token).subject, "user-1")

        # A later valid file is loaded and can add/remove keys.
        second_private, _ = rsa_keypair()
        second_jwk = public_jwk(second_private, "rs-2", "RS256")
        write_jwks(self.jwks, [second_jwk])
        new_token = make_token(second_private, kid="rs-2")
        self.assertEqual(self.auth.authenticate(new_token).subject, "user-1")
        with self.assertRaises(ValueError):
            self.auth.authenticate(token)

    def test_concurrent_authenticate_and_atomic_file_swap(self):
        token_old = make_token(self.rsa_private, kid="rs-1")
        second_private, _ = rsa_keypair()
        second_jwk = public_jwk(second_private, "rs-2", "RS256")
        replacement = self.tmp / "jwks-next.json"
        small = self.tmp / "jwks-small.json"
        write_jwks(small, [self.rs_jwk])
        write_jwks(replacement, [self.rs_jwk, self.ec_jwk, second_jwk])

        def authenticate(_index: int) -> str:
            return self.auth.authenticate(token_old).subject

        def swap(round_index: int) -> None:
            source = replacement if round_index % 2 == 0 else small
            temp = self.tmp / f"swap-{round_index}.json"
            temp.write_bytes(source.read_bytes())
            os.replace(temp, self.jwks)

        with ThreadPoolExecutor(max_workers=8) as pool:
            readers = [pool.submit(authenticate, index) for index in range(120)]
            writers = [pool.submit(swap, index) for index in range(20)]
            for future in readers:
                self.assertEqual(future.result(), "user-1")
            for future in writers:
                future.result()
        self.assertEqual(self.auth.authenticate(token_old).subject, "user-1")


class CheckOidcJwksScriptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.rsa_private, _ = rsa_keypair()
        self.ec_private, _ = ec_keypair()
        self.rs_jwk = public_jwk(self.rsa_private, "rs-1", "RS256")
        self.ec_jwk = public_jwk(self.ec_private, "ec-1", "ES256")

    def run_validator(self, path: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(VALIDATOR), str(path), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_jwks_passes_and_reports_key_ids_only(self):
        path = self.tmp / "jwks.json"
        write_jwks(path, [self.rs_jwk, self.ec_jwk])
        result = self.run_validator(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS", result.stdout)
        self.assertIn("rs-1", result.stdout)
        self.assertIn("ec-1", result.stdout)
        json_result = self.run_validator(path, "--json")
        self.assertEqual(json_result.returncode, 0, json_result.stderr)
        report = json.loads(json_result.stdout)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual({item["kid"] for item in report["keys"]}, {"rs-1", "ec-1"})
        self.assertNotIn("n", report["keys"][0])

    def test_private_material_oct_duplicate_and_unsupported_keys_fail(self):
        private_payload = {
            "keys": [{**self.rs_jwk, "d": "TOP_SECRET_PRIVATE_VALUE"}],
        }
        oct_payload = {"keys": [{"kty": "oct", "alg": "HS256", "kid": "sym", "k": "TOP_SECRET_SYMMETRIC"}]}
        duplicate = {"keys": [self.rs_jwk, {**self.ec_jwk, "kid": "rs-1"}]}
        unsupported_alg = {"keys": [{**self.rs_jwk, "alg": "RS512"}]}
        mixed_oct = {"keys": [self.rs_jwk, {"kty": "oct", "alg": "HS256", "kid": "sym", "k": "SECRET"}]}
        for name, payload in (
            ("private", private_payload),
            ("oct", oct_payload),
            ("duplicate", duplicate),
            ("unsupported", unsupported_alg),
            ("mixed", mixed_oct),
        ):
            with self.subTest(name=name):
                path = self.tmp / f"{name}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                result = self.run_validator(path)
                self.assertEqual(result.returncode, 1)
                self.assertIn("FAIL", result.stderr)
                self.assertNotIn("TOP_SECRET", result.stdout + result.stderr)
                self.assertNotIn("SECRET", result.stdout + result.stderr)
                self.assertNotIn('"n"', result.stdout + result.stderr)

    def test_missing_or_malformed_file_fails(self):
        missing = self.run_validator(self.tmp / "missing.json")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("FAIL", missing.stderr)
        malformed_path = self.tmp / "bad.json"
        malformed_path.write_text("not-json", encoding="utf-8")
        malformed = self.run_validator(malformed_path)
        self.assertEqual(malformed.returncode, 1)
        self.assertIn("FAIL", malformed.stderr)


if __name__ == "__main__":
    unittest.main()
