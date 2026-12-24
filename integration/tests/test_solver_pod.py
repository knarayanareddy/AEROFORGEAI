from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlsplit
from uuid import uuid4

from aeroforge_integration.config import Settings
from aeroforge_integration.engines import EngineRegistry, EngineResources, EngineSpec
from aeroforge_integration.solver_pod import KubernetesJobApi, KubernetesSolverExecutor
from aeroforge_integration.worker import ExecutionOutcome, JobContext

IMAGE = "registry.test/aeroforge/runner@sha256:" + "a" * 64
REQUEST = {"kind": "wedge", "mach": 5.5, "theta_deg": 10.0, "target_mesh_size_m": 0.04}


class FakeKubernetesHandler(BaseHTTPRequestHandler):
    server_version = "FakeKubernetes"

    def log_message(self, format, *args):
        return

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        import json

        return json.loads(raw.decode("utf-8"))

    def _record(self, body=None) -> str:
        parsed = urlsplit(self.path)
        self.server.requests.append(
            {
                "method": self.command,
                "path": parsed.path,
                "query": parsed.query,
                "headers": {name.lower(): value for name, value in self.headers.items()},
                "body": body,
            }
        )
        return parsed.path

    def _send_json(self, status: int, payload: dict) -> None:
        import json

        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = self._body()
        path = self._record(body)
        prefix = "/apis/batch/v1/namespaces/aeroforge/jobs"
        if path != prefix:
            self._send_json(404, {"kind": "Status", "code": 404})
            return
        name = body["metadata"]["name"]
        self.server.jobs[name] = body
        self._send_json(201, {**body, "status": {"active": 1}})

    def do_GET(self):
        path = self._record()
        prefix = "/apis/batch/v1/namespaces/aeroforge/jobs/"
        if not path.startswith(prefix):
            self._send_json(404, {"kind": "Status", "code": 404})
            return
        name = path[len(prefix):]
        if name not in self.server.jobs:
            self._send_json(404, {"kind": "Status", "code": 404})
            return
        status = self.server.statuses.get(name, {"active": 1})
        self._send_json(200, {"metadata": {"name": name}, "status": status})

    def do_DELETE(self):
        path = self._record()
        prefix = "/apis/batch/v1/namespaces/aeroforge/jobs/"
        if not path.startswith(prefix):
            self._send_json(404, {"kind": "Status", "code": 404})
            return
        name = path[len(prefix):]
        if name not in self.server.jobs:
            self._send_json(404, {"kind": "Status", "code": 404})
            return
        del self.server.jobs[name]
        self._send_json(200, {"kind": "Status", "status": "Success"})


class FakeKubernetesServer:
    def __enter__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeKubernetesHandler)
        self.httpd.jobs = {}
        self.httpd.statuses = {}
        self.httpd.requests = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        return self

    def __exit__(self, exc_type, exc, tb):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def make_context(
    tmp: str,
    *,
    deadline: float | None = None,
    cancel_event=None,
    engine: str = "su2-wedge",
    request: dict | None = None,
) -> tuple[JobContext, Path]:
    mount = Path(tmp) / "work"
    work_root = mount / "jobs"
    workdir = work_root / str(uuid4()) / "attempt-1"
    workdir.mkdir(parents=True)
    context = JobContext(
        job_id=uuid4(),
        tenant_id=uuid4(),
        project_id=uuid4(),
        attempt=1,
        request=dict(REQUEST) if request is None else request,
        workdir=workdir,
        cancel_event=cancel_event or threading.Event(),
        deadline=deadline if deadline is not None else time.monotonic() + 5,
        engine=engine,
    )
    return context, mount


class KubernetesSolverExecutorTests(unittest.TestCase):
    def test_executor_creates_isolated_solver_job_and_succeeds(self):
        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            context, mount = make_context(tmp)
            name = f"aeroforge-solver-{context.job_id.hex}-1"
            server.httpd.statuses[name] = {"succeeded": 1}
            api = KubernetesJobApi(
                api_url=server.url,
                namespace="aeroforge",
                token="test-service-account-token",
            )
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                su2_bin="/opt/su2/bin/SU2_CFD",
                repo_root="/opt/aeroforge",
                active_deadline_seconds=1920,
                poll_interval_seconds=0.01,
            )
            outcome = executor(context)
            self.assertIsInstance(outcome, ExecutionOutcome)
            self.assertEqual(outcome.status, "succeeded")

            jobs = [request for request in server.httpd.requests if request["method"] == "POST"]
            self.assertEqual(len(jobs), 1)
            post = jobs[0]
            self.assertEqual(post["headers"]["authorization"], "Bearer test-service-account-token")
            job = post["body"]
            labels = {"app.kubernetes.io/name": "aeroforge", "app.kubernetes.io/component": "solver-sandbox"}
            self.assertEqual(job["metadata"]["labels"], labels)
            self.assertEqual(job["spec"]["template"]["metadata"]["labels"], labels)
            self.assertEqual(job["spec"]["backoffLimit"], 0)
            self.assertGreaterEqual(job["spec"]["activeDeadlineSeconds"], 1)
            pod = job["spec"]["template"]["spec"]
            self.assertEqual(pod["restartPolicy"], "Never")
            self.assertIs(pod["automountServiceAccountToken"], False)
            self.assertIs(pod["enableServiceLinks"], False)
            self.assertTrue(pod["securityContext"]["runAsNonRoot"])
            self.assertEqual(pod["securityContext"]["fsGroup"], 10001)
            self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
            container = pod["containers"][0]
            self.assertEqual(container["image"], IMAGE)
            self.assertEqual(container["command"], ["python", "-m", "aeroforge_integration.solver_runner"])
            self.assertIs(container["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertIs(container["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
            env = {entry["name"]: entry["value"] for entry in container["env"]}
            workdir = context.workdir.resolve()
            self.assertEqual(env["HOME"], str(workdir))
            self.assertEqual(env["AEROFORGE_IMAGE_DIGEST"], IMAGE.rsplit("@", 1)[-1])
            self.assertEqual(env["AEROFORGE_SOLVER_WORKDIR"], str(workdir))
            self.assertEqual(env["AEROFORGE_ENGINE_ID"], "su2-wedge")
            self.assertEqual(env["AEROFORGE_ENGINE_VERSION"], "1")
            self.assertEqual(env["AEROFORGE_ENGINE_REQUEST_PATH"], str(workdir / "request.json"))
            self.assertEqual(env["AEROFORGE_ENGINE_TIMEOUT"], "1800")
            self.assertEqual(json.loads((workdir / "request.json").read_text(encoding="utf-8")), REQUEST)
            self.assertNotIn("AEROFORGE_SOLVER_MACH", env)
            self.assertEqual(env["SU2_BIN"], "/opt/su2/bin/SU2_CFD")
            self.assertEqual(env["AEROFORGE_REPO_ROOT"], "/opt/aeroforge")
            self.assertEqual(env["AEROFORGE_SU2_TIMEOUT"], "1800")
            self.assertEqual(
                container["resources"],
                {
                    "requests": {"cpu": "1", "memory": "1Gi"},
                    "limits": {"cpu": "4", "memory": "8Gi"},
                },
            )
            mounts = {mount["name"]: mount for mount in container["volumeMounts"]}
            expected_subpath = str(workdir.relative_to(mount.resolve()))
            self.assertEqual(mounts["work"]["mountPath"], str(workdir))
            self.assertEqual(mounts["work"]["subPath"], expected_subpath)
            self.assertTrue(expected_subpath.startswith("jobs/") and expected_subpath.endswith("/attempt-1"))
            self.assertFalse(expected_subpath.startswith("/"))
            self.assertNotIn("..", expected_subpath.split("/"))
            self.assertNotEqual(mounts["work"]["mountPath"], str(mount))
            self.assertEqual(mounts["tmp"]["mountPath"], "/tmp")
            self.assertEqual(set(mounts), {"work", "tmp"})
            volumes = {volume["name"]: volume for volume in pod["volumes"]}
            self.assertEqual(volumes["work"]["persistentVolumeClaim"]["claimName"], "aeroforge-work")
            self.assertNotIn("hostPath", volumes["work"])
            self.assertEqual(volumes["tmp"], {"name": "tmp", "emptyDir": {"sizeLimit": "2Gi"}})

            deletes = [request for request in server.httpd.requests if request["method"] == "DELETE"]
            self.assertEqual(len(deletes), 1)
            self.assertEqual(deletes[0]["path"], f"/apis/batch/v1/namespaces/aeroforge/jobs/{name}")
            self.assertEqual(deletes[0]["query"], "propagationPolicy=Background")

    def test_executor_mounts_only_own_attempt_subpath_and_not_siblings(self):
        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            context, mount = make_context(tmp)
            workdir = context.workdir.resolve()
            sibling_attempt = workdir.parent / "attempt-2"
            sibling_attempt.mkdir()
            unrelated_job = mount / "jobs" / str(uuid4()) / "attempt-1"
            unrelated_job.mkdir(parents=True)
            name = f"aeroforge-solver-{context.job_id.hex}-1"
            server.httpd.statuses[name] = {"succeeded": 1}
            api = KubernetesJobApi(api_url=server.url, namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                poll_interval_seconds=0.01,
            )
            outcome = executor(context)
            self.assertEqual(outcome.status, "succeeded")
            job = next(request for request in server.httpd.requests if request["method"] == "POST")["body"]
            container = job["spec"]["template"]["spec"]["containers"][0]
            work_mount = next(item for item in container["volumeMounts"] if item["name"] == "work")
            expected_subpath = str(workdir.relative_to(mount.resolve()))
            self.assertEqual(work_mount["subPath"], expected_subpath)
            self.assertEqual(work_mount["mountPath"], str(workdir))
            self.assertNotEqual(work_mount["subPath"], "")
            self.assertNotEqual(work_mount["subPath"], "/")
            self.assertNotEqual(work_mount["subPath"], "..")
            self.assertFalse(work_mount["subPath"].startswith("/"))
            self.assertNotIn("..", work_mount["subPath"].split("/"))
            self.assertNotEqual(work_mount["mountPath"], str(mount))
            self.assertNotIn(sibling_attempt.name, work_mount["subPath"])
            self.assertNotIn(str(sibling_attempt.relative_to(mount.resolve())), work_mount["subPath"])
            self.assertNotIn(str(unrelated_job.relative_to(mount.resolve())), work_mount["subPath"])
            self.assertTrue((workdir / "request.json").is_file())
            self.assertFalse((sibling_attempt / "request.json").exists())
            self.assertFalse((unrelated_job / "request.json").exists())
            self.assertNotIn("hostPath", {volume["name"]: volume for volume in job["spec"]["template"]["spec"]["volumes"]}["work"])

    def test_worker_attempt_directory_matches_solver_subpath(self):
        from aeroforge_integration.worker import DurableWorker

        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp) / "work"
            work_root = mount / "jobs"
            job = type("ClaimedJob", (), {"id": uuid4(), "attempt": 1})()
            fake_worker = type("Worker", (), {"config": type("Config", (), {"work_root": work_root})()})()
            workdir = DurableWorker._create_workdir(fake_worker, job)
            api = KubernetesJobApi(api_url="http://127.0.0.1:1", namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=work_root,
                work_mount_path=mount,
            )
            self.assertEqual(
                executor._job_subpath(workdir.resolve()),
                f"jobs/{job.id}/attempt-1",
            )

    def test_executor_rejects_root_outside_missing_and_escaping_workdirs_before_job_creation(self):
        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            context, mount = make_context(tmp)
            api = KubernetesJobApi(api_url=server.url, namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                poll_interval_seconds=0.01,
            )
            outside = Path(tmp) / "outside"
            outside.mkdir()
            missing = mount / "jobs" / str(uuid4()) / "attempt-1"
            escaped_link = mount / "jobs" / str(uuid4()) / "attempt-1"
            escaped_link.parent.mkdir(parents=True)
            escaped_link.symlink_to(outside, target_is_directory=True)
            invalid_workdirs = [
                mount / "jobs",
                outside,
                missing,
                escaped_link,
            ]
            for workdir in invalid_workdirs:
                with self.subTest(workdir=str(workdir)):
                    invalid_context = JobContext(
                        **{
                            **context.__dict__,
                            "workdir": workdir,
                        }
                    )
                    with self.assertRaises(ValueError):
                        executor(invalid_context)
            self.assertEqual(
                [request for request in server.httpd.requests if request["method"] == "POST"],
                [],
            )
            lexical = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=Path("/work/jobs"),
                work_mount_path=Path("/work"),
            )
            for unsafe in (
                Path("/work"),
                Path("/work/jobs"),
                Path("/work/jobs/job/../attempt-1"),
                Path("/work/other/attempt-1"),
                Path("relative/attempt-1"),
            ):
                with self.subTest(subpath=unsafe):
                    with self.assertRaises(ValueError):
                        lexical._job_subpath(unsafe)
            self.assertEqual(lexical._job_subpath(Path("/work/jobs/job-1/attempt-1")), "jobs/job-1/attempt-1")

    def test_kubernetes_api_brackets_ipv6_service_host(self):
        api = KubernetesJobApi(
            api_url="https://[::1]:6443",
            namespace="aeroforge",
            token="test-service-account-token",
        )
        self.assertEqual(api._host, "[::1]:6443")

    def test_executor_dispatches_registered_engine_image_command_resources_and_env(self):
        def validate_cad(request):
            if not isinstance(request, dict) or set(request) != {"part_id"}:
                raise ValueError("cad request fields do not match")
            if not isinstance(request["part_id"], str) or not request["part_id"]:
                raise ValueError("part_id is required")
            return {"part_id": request["part_id"]}

        cad_image = "registry.test/aeroforge/cad@sha256:" + "c" * 64
        cad_spec = EngineSpec(
            engine_id="cad-step-v1",
            display_name="CAD STEP export",
            version="2.1.0",
            request_schema={"type": "object"},
            request_validator=validate_cad,
            runner_entrypoint="example_cad.runner:run",
            runner_command=("python", "-m", "example_cad.runner"),
            image_ref=cad_image,
            resources=EngineResources(
                cpu_request="250m",
                memory_request="512Mi",
                cpu_limit="1",
                memory_limit="2Gi",
            ),
            environment=(("CAD_EXPORT_MODE", "batch"),),
        )
        registry = EngineRegistry((cad_spec,))
        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            context, mount = make_context(
                tmp,
                engine="cad-step-v1",
                request={"part_id": "wing-01"},
            )
            name = f"aeroforge-solver-{context.job_id.hex}-1"
            server.httpd.statuses[name] = {"succeeded": 1}
            api = KubernetesJobApi(api_url=server.url, namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                poll_interval_seconds=0.01,
                registry=registry,
            )
            outcome = executor(context)
            self.assertEqual(outcome.status, "succeeded")
            job = next(request for request in server.httpd.requests if request["method"] == "POST")["body"]
            container = job["spec"]["template"]["spec"]["containers"][0]
            self.assertEqual(container["image"], cad_image)
            self.assertEqual(container["command"], ["python", "-m", "example_cad.runner"])
            self.assertEqual(
                container["resources"],
                {
                    "requests": {"cpu": "250m", "memory": "512Mi"},
                    "limits": {"cpu": "1", "memory": "2Gi"},
                },
            )
            env = {entry["name"]: entry["value"] for entry in container["env"]}
            self.assertEqual(env["AEROFORGE_ENGINE_ID"], "cad-step-v1")
            self.assertEqual(env["AEROFORGE_ENGINE_VERSION"], "2.1.0")
            self.assertEqual(env["AEROFORGE_ENGINE_TIMEOUT"], "1800")
            self.assertEqual(env["CAD_EXPORT_MODE"], "batch")
            self.assertNotIn("SU2_BIN", env)
            request_path = context.workdir.resolve() / "request.json"
            self.assertEqual(env["AEROFORGE_ENGINE_REQUEST_PATH"], str(request_path))
            self.assertEqual(
                json.loads(request_path.read_text(encoding="utf-8")),
                {"part_id": "wing-01"},
            )

            unknown_context, _ = make_context(tmp)
            unknown = JobContext(**{**unknown_context.__dict__, "engine": "not-registered"})
            with self.assertRaises(ValueError):
                executor(unknown)

    def test_executor_maps_failure_timeout_and_cancel(self):
        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            context, mount = make_context(tmp)
            name = f"aeroforge-solver-{context.job_id.hex}-1"
            server.httpd.statuses[name] = {
                "failed": 1,
                "conditions": [
                    {
                        "type": "Failed",
                        "reason": "BackoffLimitExceeded",
                        "message": "Job has reached the specified backoff limit",
                    }
                ],
            }
            api = KubernetesJobApi(api_url=server.url, namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                poll_interval_seconds=0.01,
            )
            failed = executor(context)
            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.error_code, "runner_exit")
            self.assertIn("BackoffLimitExceeded", failed.error_detail)
            self.assertEqual(sum(1 for request in server.httpd.requests if request["method"] == "DELETE"), 1)

        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            context, mount = make_context(tmp, deadline=time.monotonic() + 0.05)
            name = f"aeroforge-solver-{context.job_id.hex}-1"
            server.httpd.statuses[name] = {"active": 1}
            api = KubernetesJobApi(api_url=server.url, namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                poll_interval_seconds=0.01,
            )
            timed_out = executor(context)
            self.assertEqual(timed_out.status, "failed")
            self.assertEqual(timed_out.error_code, "wall_timeout")
            self.assertEqual(sum(1 for request in server.httpd.requests if request["method"] == "DELETE"), 1)

        with FakeKubernetesServer() as server, tempfile.TemporaryDirectory() as tmp:
            cancel_event = threading.Event()
            cancel_event.set()
            context, mount = make_context(tmp, cancel_event=cancel_event)
            api = KubernetesJobApi(api_url=server.url, namespace="aeroforge", token="token")
            executor = KubernetesSolverExecutor(
                api=api,
                solver_image=IMAGE,
                work_pvc="aeroforge-work",
                work_root=mount / "jobs",
                work_mount_path=mount,
                poll_interval_seconds=0.01,
            )
            cancelled = executor(context)
            self.assertEqual(cancelled.status, "cancelled")
            self.assertEqual(server.httpd.requests, [])

    def test_executor_and_api_reject_unsafe_configuration(self):
        with self.assertRaises(ValueError):
            KubernetesJobApi(api_url="http://k8s.example.test", namespace="aeroforge", token="token")
        with self.assertRaises(ValueError):
            KubernetesJobApi(api_url="https://k8s.example.test", namespace="Bad_NS", token="token")
        with self.assertRaises(ValueError):
            KubernetesJobApi(api_url="https://k8s.example.test", namespace="aeroforge", token="bad token")
        api = KubernetesJobApi(api_url="http://127.0.0.1:1", namespace="aeroforge", token="token")
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp) / "work"
            (mount / "jobs").mkdir(parents=True)
            common = {
                "api": api,
                "solver_image": IMAGE,
                "work_pvc": "aeroforge-work",
                "work_root": mount / "jobs",
                "work_mount_path": mount,
            }
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "solver_image": "registry.test/aeroforge/runner:latest"})
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "work_pvc": "../bad"})
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "work_root": Path("/var/lib/aeroforge/jobs")})
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "work_root": mount})
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "su2_bin": "relative/SU2_CFD"})
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "poll_interval_seconds": 0})
            with self.assertRaises(ValueError):
                KubernetesSolverExecutor(**{**common, "active_deadline_seconds": 0})

    def test_solver_network_flag_is_separate_from_worker(self):
        with mock.patch.dict(os.environ, {"AEROFORGE_SOLVER_NETWORK_DISABLED": "true"}):
            self.assertTrue(Settings.from_env().solver_network_disabled)
        with mock.patch.dict(os.environ, {"AEROFORGE_SOLVER_NETWORK_DISABLED": "false"}):
            self.assertFalse(Settings.from_env().solver_network_disabled)
        with mock.patch.dict(
            os.environ,
            {"AEROFORGE_SOLVER_NETWORK_DISABLED": "", "AEROFORGE_WORKER_NETWORK_DISABLED": "true"},
        ):
            self.assertFalse(Settings.from_env().solver_network_disabled)


def make_fake_runner_root(base: str, *, image_layout: bool = False) -> tuple[Path, Path]:
    root = Path(base) / "repo"
    package = root / "aeroforge_integration" if image_layout else root / "integration" / "aeroforge_integration"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "exec_limited.py").write_text(
        "import os\n"
        "import sys\n"
        "command = sys.argv[sys.argv.index('--') + 1:]\n"
        "os.execvpe(command[0], command, os.environ)\n",
        encoding="utf-8",
    )
    script = root / "integration" / "run_wedge_pipeline.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "workdir=\"\"\n"
        "while (($#)); do\n"
        "  case \"$1\" in\n"
        "    --workdir) workdir=\"$2\"; shift 2 ;;\n"
        "    *) shift 2 ;;\n"
        "  esac\n"
        "done\n"
        "printf '%s\\n' \"$workdir\" > \"$workdir/pipeline-workdir.txt\"\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    su2 = root / "SU2_CFD"
    su2.write_text("#!/usr/bin/env bash\necho 'SU2 8.6.0'\n", encoding="utf-8")
    su2.chmod(0o755)
    return root, su2


class SolverRunnerEntrypointTests(unittest.TestCase):
    def test_solver_entrypoint_runs_pipeline_in_env_workdir(self):
        from aeroforge_integration import solver_runner

        with tempfile.TemporaryDirectory() as tmp:
            root, su2 = make_fake_runner_root(tmp)
            workdir = Path(tmp) / "work" / "jobs" / "job-1" / "attempt-1"
            workdir.mkdir(parents=True)
            env = {
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": "su2-wedge",
                "AEROFORGE_ENGINE_VERSION": "1",
                "AEROFORGE_SOLVER_MACH": "5.5",
                "AEROFORGE_SOLVER_THETA_DEG": "10.0",
                "AEROFORGE_SOLVER_TARGET_SIZE_M": "0.04",
                "AEROFORGE_REPO_ROOT": str(root),
                "SU2_BIN": str(su2),
                "AEROFORGE_SU2_TIMEOUT": "30",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("AEROFORGE_PYTHON", None)
                solver_runner.main()
            marker = workdir / "pipeline-workdir.txt"
            self.assertTrue(marker.is_file(), "solver pipeline did not run in the worker workdir")
            self.assertEqual(marker.read_text(encoding="utf-8").strip(), str(workdir.resolve()))
            self.assertTrue((workdir / "api-runner.log").is_file())

    def test_solver_entrypoint_finds_pipeline_in_runner_image_layout(self):
        from aeroforge_integration import solver_runner

        with tempfile.TemporaryDirectory() as tmp:
            root, su2 = make_fake_runner_root(tmp, image_layout=True)
            workdir = Path(tmp) / "work" / "jobs" / "job-1" / "attempt-1"
            workdir.mkdir(parents=True)
            env = {
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": "su2-wedge",
                "AEROFORGE_ENGINE_VERSION": "1",
                "AEROFORGE_SOLVER_MACH": "5.5",
                "AEROFORGE_SOLVER_THETA_DEG": "10.0",
                "AEROFORGE_SOLVER_TARGET_SIZE_M": "0.04",
                "SU2_BIN": str(su2),
                "AEROFORGE_SU2_TIMEOUT": "30",
            }
            module_path = root / "aeroforge_integration" / "solver_runner.py"
            with mock.patch.object(solver_runner, "__file__", str(module_path)):
                with mock.patch.dict(os.environ, env, clear=False):
                    os.environ.pop("AEROFORGE_REPO_ROOT", None)
                    os.environ.pop("AEROFORGE_PYTHON", None)
                    solver_runner.main()
            marker = workdir / "pipeline-workdir.txt"
            self.assertTrue(marker.is_file(), "solver pipeline did not run in the worker workdir")
            self.assertEqual(marker.read_text(encoding="utf-8").strip(), str(workdir.resolve()))
            self.assertTrue((workdir / "api-runner.log").is_file())

    def test_solver_entrypoint_prefers_validated_request_file(self):
        from aeroforge_integration import solver_runner

        with tempfile.TemporaryDirectory() as tmp:
            root, su2 = make_fake_runner_root(tmp)
            workdir = Path(tmp) / "work" / "jobs" / "job-1" / "attempt-1"
            workdir.mkdir(parents=True)
            request = {"kind": "wedge", "mach": 6.0, "theta_deg": 12.0, "target_mesh_size_m": 0.05}
            request_path = workdir / "request.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            env = {
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": "su2-wedge",
                "AEROFORGE_ENGINE_VERSION": "1",
                "AEROFORGE_ENGINE_REQUEST_PATH": str(request_path),
                "AEROFORGE_ENGINE_TIMEOUT": "30",
                "AEROFORGE_REPO_ROOT": str(root),
                "SU2_BIN": str(su2),
                # Invalid legacy values must not be read when request.json is present.
                "AEROFORGE_SOLVER_MACH": "not-a-number",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("AEROFORGE_PYTHON", None)
                solver_runner.main()
            marker = workdir / "pipeline-workdir.txt"
            self.assertTrue(marker.is_file(), "solver pipeline did not run in the worker workdir")
            self.assertEqual(marker.read_text(encoding="utf-8").strip(), str(workdir.resolve()))

    def test_solver_entrypoint_rejects_request_file_outside_workdir(self):
        from aeroforge_integration import solver_runner

        with tempfile.TemporaryDirectory() as tmp:
            root, su2 = make_fake_runner_root(tmp)
            workdir = Path(tmp) / "work" / "jobs" / "job-1" / "attempt-1"
            workdir.mkdir(parents=True)
            outside = Path(tmp) / "request.json"
            outside.write_text(json.dumps(REQUEST), encoding="utf-8")
            env = {
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": "su2-wedge",
                "AEROFORGE_ENGINE_VERSION": "1",
                "AEROFORGE_ENGINE_REQUEST_PATH": str(outside),
                "AEROFORGE_ENGINE_TIMEOUT": "30",
                "AEROFORGE_REPO_ROOT": str(root),
                "SU2_BIN": str(su2),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("AEROFORGE_PYTHON", None)
                with self.assertRaises(SystemExit) as context:
                    solver_runner.main()
            self.assertIn("must be a file in the work directory", str(context.exception))

    def test_solver_entrypoint_rejects_engine_version_mismatch(self):
        from aeroforge_integration import solver_runner

        with tempfile.TemporaryDirectory() as tmp:
            root, su2 = make_fake_runner_root(tmp)
            workdir = Path(tmp) / "work" / "jobs" / "job-1" / "attempt-1"
            workdir.mkdir(parents=True)
            env = {
                "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                "AEROFORGE_ENGINE_ID": "su2-wedge",
                "AEROFORGE_ENGINE_VERSION": "2",
                "AEROFORGE_REPO_ROOT": str(root),
                "SU2_BIN": str(su2),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("AEROFORGE_PYTHON", None)
                with self.assertRaises(SystemExit) as context:
                    solver_runner.main()
            self.assertIn("does not match the registered engine", str(context.exception))

    def test_subprocess_executor_reads_env_workdir_override(self):
        from aeroforge_integration.worker import SubprocessJobExecutor as Executor

        with tempfile.TemporaryDirectory() as tmp:
            root, su2 = make_fake_runner_root(tmp)
            env_workdir = Path(tmp) / "env-work"
            env_workdir.mkdir()
            context_workdir = Path(tmp) / "context-work"
            context_workdir.mkdir()
            context = JobContext(
                job_id=uuid4(),
                tenant_id=uuid4(),
                project_id=uuid4(),
                attempt=1,
                request=dict(REQUEST),
                workdir=context_workdir,
                cancel_event=threading.Event(),
                deadline=time.monotonic() + 30,
                engine="su2-wedge",
            )
            executor = Executor(root=root, su2_bin=su2, su2_timeout_seconds=30)
            with mock.patch.dict(os.environ, {"AEROFORGE_SOLVER_WORKDIR": str(env_workdir)}):
                outcome = executor(context)
            self.assertEqual(outcome.status, "succeeded")
            self.assertTrue((env_workdir / "pipeline-workdir.txt").is_file())
            self.assertFalse((context_workdir / "pipeline-workdir.txt").exists())


if __name__ == "__main__":
    unittest.main()
