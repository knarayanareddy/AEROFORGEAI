from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import threading
import unittest
from urllib.parse import urlsplit

from aeroforge_integration.object_store import S3ContentAddressedStore


class FakeS3Handler(BaseHTTPRequestHandler):
    server_version = "FakeS3"

    def log_message(self, format, *args):
        return

    def _record(self, body=b"") -> str:
        path = urlsplit(self.path).path
        self.server.requests.append(
            {
                "method": self.command,
                "path": path,
                "headers": {name.lower(): value for name, value in self.headers.items()},
                "body": body,
            }
        )
        return path

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length) if length else b""

    def _empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_PUT(self):
        body = self._read_body()
        path = self._record(body)
        self.server.objects[path] = body
        self._empty(200)

    def do_HEAD(self):
        path = self._record()
        if path not in self.server.objects:
            self._empty(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.objects[path])))
        self.end_headers()

    def do_GET(self):
        path = self._record()
        if path not in self.server.objects:
            self._empty(404)
            return
        body = self.server.objects[path]
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):
        path = self._record()
        self.server.objects.pop(path, None)
        self._empty(204)


class FakeS3Server:
    def __enter__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeS3Handler)
        self.httpd.objects = {}
        self.httpd.requests = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        return self

    def __exit__(self, exc_type, exc, tb):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class S3ContentAddressedStoreTests(unittest.TestCase):
    def test_put_get_delete_are_signed_and_content_addressed(self):
        with FakeS3Server() as server:
            store = S3ContentAddressedStore.from_url(
                "s3://aeroforge-artifacts/prod",
                endpoint=server.endpoint,
                region="eu-test-1",
                access_key="test-access-key",
                secret_key="test-secret-key",
                session_token="test-session-token",
                urlopen=__import__("urllib.request", fromlist=["urlopen"]).urlopen,
            )
            data = b"PK\x03\x04bundle-bytes"
            stored = store.put(data, media_type="application/zip")
            digest = hashlib.sha256(data).hexdigest()
            self.assertEqual(stored.sha256, digest)
            self.assertEqual(stored.bytes, len(data))
            self.assertEqual(stored.object_key, f"prod/sha256/{digest[:2]}/{digest}")
            expected_path = f"/aeroforge-artifacts/prod/sha256/{digest[:2]}/{digest}"
            self.assertIn(expected_path, server.httpd.objects)
            self.assertEqual(store.get(digest), data)

            put_request = server.httpd.requests[0]
            headers = put_request["headers"]
            self.assertEqual(put_request["method"], "PUT")
            self.assertEqual(put_request["path"], expected_path)
            self.assertTrue(headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=test-access-key/"))
            self.assertIn("/eu-test-1/s3/aws4_request", headers["authorization"])
            self.assertIn("SignedHeaders=host;x-amz-content-sha256;x-amz-date;x-amz-security-token", headers["authorization"])
            self.assertEqual(headers["x-amz-content-sha256"], digest)
            self.assertEqual(headers["x-amz-security-token"], "test-session-token")
            self.assertRegex(headers["x-amz-date"], r"^\d{8}T\d{6}Z$")
            self.assertNotIn("test-secret-key", headers["authorization"])

            store.delete(digest)
            self.assertNotIn(expected_path, server.httpd.objects)
            store.delete(digest)
            with self.assertRaises(FileNotFoundError):
                store.get(digest)

            # Readiness probing must be read-only and succeed on a missing
            # sentinel (normal 404 for valid endpoint and credentials).
            store.probe()
            head = server.httpd.requests[-1]
            self.assertEqual(head["method"], "HEAD")
            self.assertIn("/aeroforge-artifacts/prod/sha256/", head["path"])

            from urllib.error import HTTPError

            def forbidden(*_args, **_kwargs):
                raise HTTPError("http://127.0.0.1/", 403, "Forbidden", {}, None)

            unauthorized = S3ContentAddressedStore.from_url(
                "s3://aeroforge-artifacts/prod",
                endpoint=server.endpoint,
                access_key="test-access-key",
                secret_key="test-secret-key",
                urlopen=forbidden,
            )
            with self.assertRaises(OSError):
                unauthorized.probe()

    def test_corrupted_bytes_and_unsafe_inputs_fail_closed(self):
        with FakeS3Server() as server:
            store = S3ContentAddressedStore(
                bucket="aeroforge-artifacts",
                prefix="prod",
                endpoint=server.endpoint,
                access_key="test-access-key",
                secret_key="test-secret-key",
            )
            data = b"evidence"
            stored = store.put(data, media_type="application/octet-stream")
            server.httpd.objects[f"/aeroforge-artifacts/{stored.object_key}"] = b"tampered"
            with self.assertRaises(IOError):
                store.get(stored.sha256)
            with self.assertRaises(ValueError):
                store.get("../not-a-digest")
            with self.assertRaises(ValueError):
                store.delete("ABC")
            with self.assertRaises(TypeError):
                store.put("not-bytes", media_type="text/plain")  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            S3ContentAddressedStore.from_url(
                "https://bucket/prefix",
                access_key="a",
                secret_key="b",
            )
        with self.assertRaises(ValueError):
            S3ContentAddressedStore.from_url(
                "s3://user:pass@bucket/prefix",
                access_key="a",
                secret_key="b",
            )
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(bucket="bucket", endpoint="http://storage.example.test", access_key="a", secret_key="b")
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(bucket="bucket", prefix="a/../b", endpoint="https://storage.example.test", access_key="a", secret_key="b")
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(bucket="bucket", endpoint="https://storage.example.test", access_key="", secret_key="b")
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(bucket="bucket", endpoint="https://storage.example.test", access_key="a", secret_key="")
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(bucket="bucket", endpoint="https://user:pass@storage.example.test", access_key="a", secret_key="b")
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(
                bucket="bucket",
                endpoint="https://storage.example.test",
                region="us east 1",
                access_key="a",
                secret_key="b",
            )
        with self.assertRaises(ValueError):
            S3ContentAddressedStore(
                bucket="bucket",
                endpoint="https://storage.example.test",
                access_key="a",
                secret_key="b",
                timeout_seconds=0,
            )

    def test_ipv6_endpoint_is_bracketed_for_http_host_header(self):
        store = S3ContentAddressedStore(
            bucket="aeroforge-artifacts",
            prefix="prod",
            endpoint="http://[::1]:9000",
            access_key="test-access-key",
            secret_key="test-secret-key",
        )
        self.assertEqual(store._host, "[::1]:9000")
        self.assertEqual(store._canonical_path("key"), "/aeroforge-artifacts/key")

    def test_default_endpoint_uses_region(self):
        store = S3ContentAddressedStore.from_url(
            "s3://aeroforge-artifacts",
            region="us-west-2",
            access_key="a",
            secret_key="b",
        )
        self.assertEqual(store._scheme, "https")
        self.assertEqual(store._host, "s3.us-west-2.amazonaws.com")
        self.assertEqual(store.prefix, "")


if __name__ == "__main__":
    unittest.main()
