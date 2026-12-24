"""Stub-kubectl tests for scripts/smoke-solver-pod.py (no cluster required)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SMOKE_SCRIPT = ROOT / "scripts" / "smoke-solver-pod.py"
IMAGE = "registry.test/aeroforge/runner@sha256:" + "a" * 64

FAKE_KUBECTL = r'''
import json
import os
from pathlib import Path
import sys

IMAGE = "registry.test/aeroforge/runner@sha256:" + "a" * 64
state_path = Path(os.environ["STUB_KUBECTL_STATE"])
state = json.loads(state_path.read_text(encoding="utf-8"))
state.setdefault("calls", [])
args = sys.argv[1:]
state["calls"].append(args)


def save():
    state_path.write_text(json.dumps(state), encoding="utf-8")


def emit(text, code=0):
    sys.stdout.write(text)
    save()
    raise SystemExit(code)


def emit_json(obj, code=0):
    emit(json.dumps(obj), code)


def fail(message, code=1):
    sys.stderr.write(message + "\n")
    save()
    raise SystemExit(code)


def role_for(name):
    for prefix, role in (
        ("aeroforge-smoke-worker-gate-", "worker_gate"),
        ("aeroforge-smoke-neg-version-", "neg_version"),
        ("aeroforge-smoke-neg-request-", "neg_request"),
        ("aeroforge-smoke-neg-verify-", "neg_verify"),
        ("aeroforge-smoke-setup-", "setup"),
        ("aeroforge-smoke-solver-", "solver"),
        ("aeroforge-smoke-verify-", "verify"),
        ("aeroforge-smoke-listen-", "listen"),
        ("aeroforge-smoke-client-", "client"),
        ("aeroforge-smoke-clean-", "clean"),
    ):
        if name.startswith(prefix):
            return role
    return "other"


namespace = "default"
command = list(args)
if "-n" in command:
    index = command.index("-n")
    namespace = command[index + 1]
    command = command[:index] + command[index + 2:]


def option(flag, default=None):
    if flag in command:
        return command[command.index(flag) + 1]
    return default


if command and command[0] == "version":
    emit("Client Version: v1.30.0\n")

if command[:2] == ["auth", "can-i"]:
    verb, resource = command[2], command[3]
    all_namespaces = "--all-namespaces" in command
    key = f"{verb} {resource}" + (" --all-namespaces" if all_namespaces else "")
    allowed = (
        resource == "jobs"
        and verb in {"create", "get", "list", "watch", "delete"}
        and not all_namespaces
    )
    allowed = bool(state.get("auth_overrides", {}).get(key, allowed))
    sys.stdout.write("yes\n" if allowed else "no\n")
    save()
    raise SystemExit(0 if allowed else 1)

if command[:3] == ["get", "namespace", "aeroforge"]:
    emit("namespace/aeroforge\n")

if command[:1] == ["get"]:
    kind = command[1] if len(command) > 1 else ""
    name = command[2] if len(command) > 2 and not command[2].startswith("-") else None
    selector = option("-l", "")

    if kind == "configmap":
        data = {
            "AEROFORGE_DEPLOYMENT_PROFILE": "production",
            "AEROFORGE_SOLVER_NETWORK_DISABLED": "true",
            "AEROFORGE_SOLVER_WORK_PVC": "aeroforge-work",
            "AEROFORGE_SOLVER_WORK_MOUNT": "/work",
            "AEROFORGE_WORKER_WORK_ROOT": "/work/jobs",
            "AEROFORGE_REPO_ROOT": "/opt/aeroforge",
            "SU2_BIN": "/opt/su2/bin/SU2_CFD",
        }
        data.update(state.get("config_overrides", {}))
        emit_json({
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "aeroforge-production-config", "namespace": namespace},
            "data": data,
        })

    if kind == "deployment":
        emit_json({
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "aeroforge-worker", "namespace": namespace},
            "spec": {
                "template": {
                    "spec": {
                        "serviceAccountName": "aeroforge-worker",
                        "automountServiceAccountToken": True,
                        "containers": [
                            {
                                "name": "worker",
                                "image": IMAGE,
                                "volumeMounts": [{"name": "work", "mountPath": "/work"}],
                            }
                        ],
                        "volumes": [
                            {
                                "name": "work",
                                "persistentVolumeClaim": {"claimName": "aeroforge-work"},
                            }
                        ],
                    }
                }
            },
        })

    if kind == "persistentvolumeclaim":
        overrides = state.get("pvc_overrides", {})
        emit_json({
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": "aeroforge-work", "namespace": namespace},
            "spec": {
                "accessModes": overrides.get("accessModes", ["ReadWriteMany"]),
                "storageClassName": overrides.get("storageClassName", "rwx-reviewed"),
            },
            "status": {"phase": overrides.get("phase", "Bound")},
        })

    if kind == "networkpolicy":
        if name == "aeroforge-solver-sandbox":
            spec = {
                "podSelector": {
                    "matchLabels": {"app.kubernetes.io/component": "solver-sandbox"}
                },
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [],
                "egress": [],
            }
            spec.update(state.get("sandbox_policy", {}))
        else:
            spec = {
                "podSelector": {},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [],
                "egress": [],
            }
            spec.update(state.get("default_deny_policy", {}))
        emit_json({
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        })

    if kind == "role":
        emit_json({
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": name, "namespace": namespace},
            "rules": [
                {
                    "apiGroups": ["batch"],
                    "resources": ["jobs"],
                    "verbs": ["create", "delete", "get", "list", "watch"],
                }
            ],
        })

    if kind == "rolebinding":
        emit_json({
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": name, "namespace": namespace},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "aeroforge-worker-solver-jobs",
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": "aeroforge-worker",
                    "namespace": "aeroforge",
                }
            ],
        })

    if kind == "service":
        emit_json({
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "kubernetes", "namespace": namespace},
            "spec": {
                "clusterIP": "10.96.0.1",
                "ports": [{"name": "https", "port": 443, "protocol": "TCP"}],
            },
        })

    if kind in ("job", "jobs"):
        jobs = state.get("jobs", {})
        if name is not None:
            record = jobs.get(name)
            if record is None:
                fail(f'Error from server (NotFound): jobs.batch "{name}" not found')
            role = record["role"]
            remaining = int(state.get("active_polls", {}).get(role, 0))
            if remaining > 0:
                state.setdefault("active_polls", {})[role] = remaining - 1
                status = {"active": 1}
            elif role in state.get("fail_roles", []) or (
                role in {"worker_gate", "neg_version", "neg_request"}
                and role not in state.get("unexpected_success_roles", [])
            ):
                status = {
                    "failed": 1,
                    "conditions": [
                        {
                            "type": "Failed",
                            "status": "True",
                            "reason": "BackoffLimitExceeded",
                            "message": "simulated failure",
                        }
                    ],
                }
            elif role == "listen":
                status = {"active": 1}
            else:
                status = {"succeeded": 1}
            obj = dict(record["manifest"])
            obj["status"] = status
            emit_json(obj)
        run_id = selector.split("=", 1)[1] if selector.startswith("aeroforge.dev/smoke-run=") else ""
        items = []
        for record in jobs.values():
            labels = record["manifest"]["metadata"].get("labels", {})
            if labels.get("aeroforge.dev/smoke-run") == run_id:
                items.append(dict(record["manifest"]))
        emit_json({"apiVersion": "v1", "kind": "List", "items": items})

    if kind == "pods":
        items = []
        jobs = state.get("jobs", {})
        if selector == "app.kubernetes.io/name=aeroforge,app.kubernetes.io/component=api":
            api_pods = state.get("api_pods")
            if api_pods is None:
                api_pods = [{
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {"name": "aeroforge-api-pod", "namespace": namespace},
                    "status": {
                        "phase": "Running",
                        "conditions": [{"type": "Ready", "status": "False"}],
                    },
                }]
            items = api_pods
            emit_json({"apiVersion": "v1", "kind": "List", "items": items})
        if selector.startswith("job-name="):
            target = selector.split("=", 1)[1]
            record = jobs.get(target)
            if record is not None and record["role"] == "listen":
                items.append({
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {"name": f"{target}-pod", "namespace": namespace},
                    "status": {"phase": "Running", "podIP": "10.0.0.42"},
                })
        elif selector.startswith("aeroforge.dev/smoke-run="):
            run_id = selector.split("=", 1)[1]
            for job_name, record in jobs.items():
                labels = record["manifest"]["metadata"].get("labels", {})
                if labels.get("aeroforge.dev/smoke-run") != run_id:
                    continue
                listening = record["role"] == "listen"
                items.append({
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {"name": f"{job_name}-pod", "namespace": namespace},
                    "status": {
                        "phase": "Running" if listening else "Succeeded",
                        "podIP": "10.0.0.42" if listening else None,
                    },
                })
        emit_json({"apiVersion": "v1", "kind": "List", "items": items})

    fail(f"stub kubectl: unsupported get {kind}")

if command[:1] == ["create"]:
    if command[1:3] != ["-f", "-"]:
        fail("stub kubectl: create requires -f -")
    manifest = json.loads(sys.stdin.read())
    name = manifest["metadata"]["name"]
    role = role_for(name)
    state.setdefault("jobs", {})[name] = {"manifest": manifest, "role": role}
    state.setdefault("created", []).append({"name": name, "role": role, "manifest": manifest})
    emit(f"job.batch/{name} created\n")

if command[:2] == ["delete", "job"]:
    name = command[2]
    if name not in state.get("jobs", {}):
        if "--ignore-not-found" in command:
            emit("")
        fail(f'Error from server (NotFound): jobs.batch "{name}" not found')
    del state["jobs"][name]
    state.setdefault("deleted", []).append(name)
    emit(f'job.batch "{name}" deleted\n')

if command[:1] == ["exec"]:
    if state.get("api_exec_failure"):
        fail("simulated API exec failure")
    if state.get("api_probe_failure"):
        fail("SMOKE_API_FAIL_CLOSED_ERROR simulated API mismatch")
    state.setdefault("execs", []).append(command)
    emit("SMOKE_API_FAIL_CLOSED_OK\n")

if command[:1] == ["logs"]:
    reference = command[1]
    name = reference[4:] if reference.startswith("job/") else reference
    record = state.get("jobs", {}).get(name)
    if record is None:
        fail(f"Error from server (NotFound): pods for {name} not found")
    role = record["role"]
    if role in state.get("log_overrides", {}):
        message = state["log_overrides"][role]
    elif role in state.get("fail_roles", []):
        message = "simulated failure\n"
    else:
        message = {
            "worker_gate": "durable worker loop is disabled; set AEROFORGE_ENABLE_WORKER=true only after production configuration, migrations, object store, and sandbox review are complete\n",
            "neg_version": "AEROFORGE_ENGINE_VERSION does not match the registered engine\n",
            "neg_request": "AEROFORGE_ENGINE_REQUEST_PATH must be an existing file\n",
            "neg_verify": "SMOKE_NEGATIVE_VERIFY_OK\n",
            "setup": "SMOKE_SETUP_OK\n",
            "solver": "solver complete\n",
            "verify": "SMOKE_VERIFY_OK deadbeef 123\n",
            "listen": "SMOKE_LISTENER_READY\n",
            "client": "SMOKE_NETWORK_DENIED_OK\n",
            "clean": "SMOKE_CLEANUP_OK\n",
        }.get(role, "ok\n")
    state.setdefault("logs", []).append({"name": name, "role": role, "message": message})
    emit(message)

fail(f"stub kubectl: unsupported command {' '.join(args)}")
'''


def load_smoke_module():
    spec = importlib.util.spec_from_file_location("aeroforge_smoke_solver_pod", SMOKE_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load smoke-solver-pod.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SmokeSolverPodStubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_smoke_module()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state_path = self.tmp / "state.json"
        self.state_path.write_text("{}", encoding="utf-8")
        self.kubectl_path = self.tmp / "kubectl"
        self.kubectl_path.write_text("#!/usr/bin/env python3\n" + FAKE_KUBECTL, encoding="utf-8")
        self.kubectl_path.chmod(0o755)

    def invoke(self, state=None):
        self.state_path.write_text(json.dumps({} if state is None else state), encoding="utf-8")
        args = SimpleNamespace(namespace="aeroforge", timeout=30, kubectl=str(self.kubectl_path))
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"STUB_KUBECTL_STATE": str(self.state_path)}, clear=False):
            with mock.patch.object(self.module.time, "sleep", lambda _seconds: None):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    self.module.SmokeTest(args).run()
        return stdout.getvalue()

    def read_state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def test_success_path_checks_preflight_job_waits_rbac_network_and_cleanup(self):
        output = self.invoke({"active_polls": {"setup": 1}})
        state = self.read_state()
        self.assertIn("PASS solver NetworkPolicy denies all ingress and egress", output)
        self.assertIn("PASS worker ServiceAccount cannot create pods", output)
        self.assertIn("PASS worker ServiceAccount cannot get pods/log", output)
        self.assertIn("PASS worker ServiceAccount cannot list jobs in all namespaces", output)
        self.assertIn("PASS production API stays fail-closed for health and v1 routes", output)
        self.assertIn("PASS worker startup gate fails closed without AEROFORGE_ENABLE_WORKER=true", output)
        self.assertIn("PASS solver rejects a mismatched engine version before running SU2", output)
        self.assertIn("PASS solver rejects a missing request file before running SU2", output)
        self.assertIn("PASS negative solver Jobs created no bundle or solver files on the shared PVC", output)
        self.assertIn("PASS solver Job completed with real SU2 on the shared PVC", output)
        self.assertIn("PASS verifier Job verified the bundle, manifest, SU2 exit 0, and passed residual/physics gates", output)
        self.assertIn("PASS solver-labeled Jobs cannot connect to each other or the Kubernetes API", output)
        self.assertIn("PASS cleanup Job removed the smoke directory from the shared PVC", output)
        self.assertIn("PASS cleanup left no smoke Jobs or pods", output)
        self.assertIn("SMOKE PASSED namespace=aeroforge", output)

        roles = [entry["role"] for entry in state["created"]]
        self.assertEqual(
            roles,
            [
                "worker_gate", "setup", "neg_version", "neg_request",
                "neg_verify", "solver", "verify", "listen", "client", "clean",
            ],
        )
        created_names = {entry["name"] for entry in state["created"]}
        self.assertEqual(set(state["deleted"]), created_names)
        self.assertEqual(state.get("jobs", {}), {})

        setup_job = next(entry for entry in state["created"] if entry["role"] == "setup")
        setup_gets = [
            call for call in state["calls"]
            if call[:1] == ["-n"] and "get" in call and "job" in call and setup_job["name"] in call
        ]
        self.assertGreaterEqual(len(setup_gets), 2)

        solver_job = next(entry for entry in state["created"] if entry["role"] == "solver")
        container = solver_job["manifest"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], IMAGE)
        self.assertEqual(
            container["command"],
            ["python", "-m", "aeroforge_integration.solver_runner"],
        )
        for role in ("neg_version", "neg_request", "neg_verify", "solver"):
            entry = next(item for item in state["created"] if item["role"] == role)
            pod_spec = entry["manifest"]["spec"]["template"]["spec"]
            job_container = pod_spec["containers"][0]
            job_env = {item["name"]: item["value"] for item in job_container["env"]}
            expected_workdir = job_env.get(
                "AEROFORGE_SOLVER_WORKDIR", job_env.get("AEROFORGE_SMOKE_WORKDIR")
            )
            work_mounts = [
                mount
                for mount in job_container["volumeMounts"]
                if mount["name"] == "work"
            ]
            self.assertEqual(len(work_mounts), 1, role)
            work_mount = work_mounts[0]
            subpath = work_mount["subPath"]
            self.assertTrue(subpath.startswith("jobs/aeroforge-smoke-"), role)
            self.assertTrue(subpath.endswith("/work"), role)
            self.assertNotIn(subpath, {"", "/", ".", ".."})
            self.assertFalse(subpath.startswith("/"))
            self.assertNotIn("..", subpath.split("/"))
            self.assertEqual(work_mount["mountPath"], expected_workdir, role)
            self.assertEqual("/work/" + subpath, work_mount["mountPath"], role)
            self.assertNotEqual(work_mount["mountPath"], "/work", role)
            self.assertEqual(len(job_container["volumeMounts"]), 2, role)
            volumes = {volume["name"]: volume for volume in pod_spec["volumes"]}
            self.assertEqual(
                volumes["work"]["persistentVolumeClaim"]["claimName"],
                "aeroforge-work",
            )
            self.assertNotIn("hostPath", volumes["work"])

        self.assertEqual(len(state.get("execs", [])), 1)
        exec_call = state["execs"][0]
        self.assertEqual(exec_call[:6], [
            "exec", "aeroforge-api-pod", "-c", "api", "--", "python",
        ])

        worker_gate_job = next(
            entry for entry in state["created"] if entry["role"] == "worker_gate"
        )
        worker_gate_pod = worker_gate_job["manifest"]["spec"]["template"]["spec"]
        worker_gate_container = worker_gate_pod["containers"][0]
        worker_gate_env = {
            item["name"]: item["value"] for item in worker_gate_container["env"]
        }
        self.assertEqual(worker_gate_env["AEROFORGE_ENABLE_WORKER"], "false")
        self.assertEqual(
            worker_gate_pod["automountServiceAccountToken"], False
        )
        self.assertEqual(
            worker_gate_container["envFrom"],
            [
                {"configMapRef": {"name": "aeroforge-production-config"}},
                {"secretRef": {"name": "aeroforge-production-secrets"}},
            ],
        )

        neg_version_job = next(
            entry for entry in state["created"] if entry["role"] == "neg_version"
        )
        neg_version_env = {
            item["name"]: item["value"]
            for item in neg_version_job["manifest"]["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertEqual(neg_version_env["AEROFORGE_ENGINE_VERSION"], "2")

        neg_request_job = next(
            entry for entry in state["created"] if entry["role"] == "neg_request"
        )
        neg_request_env = {
            item["name"]: item["value"]
            for item in neg_request_job["manifest"]["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertTrue(
            neg_request_env["AEROFORGE_ENGINE_REQUEST_PATH"].endswith("/missing-request.json")
        )

        cleanup_job = next(entry for entry in state["created"] if entry["role"] == "clean")
        cleanup_env = {
            item["name"]: item["value"]
            for item in cleanup_job["manifest"]["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertRegex(cleanup_env["AEROFORGE_SMOKE_DIR"], r"^/work/jobs/aeroforge-smoke-[0-9a-f]{8}$")
        self.assertTrue(any(entry["role"] == "clean" for entry in state.get("logs", [])))

    def test_preflight_rejects_disabled_solver_network_flag(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"config_overrides": {"AEROFORGE_SOLVER_NETWORK_DISABLED": "false"}})
        self.assertIn("solver network isolation", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])
        self.assertEqual(state.get("jobs", {}), {})

    def test_network_policy_check_rejects_allowed_ingress(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"sandbox_policy": {"ingress": [{"from": []}]}})
        self.assertIn("solver NetworkPolicy denies all ingress and egress", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])
        self.assertEqual(state.get("jobs", {}), {})

    def test_rbac_check_rejects_extra_pod_permission(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"auth_overrides": {"create pods": True}})
        self.assertIn("worker ServiceAccount cannot create pods", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])
        self.assertEqual(state.get("jobs", {}), {})

    def test_solver_job_failure_is_reported_and_cleanup_still_runs(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"fail_roles": ["solver"]})
        message = str(context.exception)
        self.assertIn("Job aeroforge-smoke-solver-", message)
        self.assertIn("failed", message)
        state = self.read_state()
        self.assertEqual(
            [entry["role"] for entry in state["created"]],
            [
                "worker_gate", "setup", "neg_version", "neg_request",
                "neg_verify", "solver", "clean",
            ],
        )
        self.assertEqual(
            set(state["deleted"]),
            {entry["name"] for entry in state["created"]},
        )
        self.assertEqual(state.get("jobs", {}), {})

    def test_api_probe_failure_is_rejected_before_jobs(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"api_probe_failure": True})
        self.assertIn("API fail-closed check failed", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])
        self.assertEqual(state.get("jobs", {}), {})

    def test_api_exec_failure_is_rejected(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"api_exec_failure": True})
        self.assertIn("simulated API exec failure", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])

    def test_api_requires_running_pod(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"api_pods": []})
        self.assertIn("no running API pod", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])

    def test_worker_gate_must_fail_closed(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"unexpected_success_roles": ["worker_gate"]})
        self.assertIn("must fail closed", str(context.exception))
        state = self.read_state()
        self.assertEqual(
            [entry["role"] for entry in state["created"]],
            ["worker_gate", "clean"],
        )
        self.assertEqual(state.get("jobs", {}), {})

    def test_worker_gate_requires_disabled_message(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"log_overrides": {"worker_gate": "wrong message\n"}})
        self.assertIn("worker startup gate fails closed", str(context.exception))
        state = self.read_state()
        self.assertIn("clean", [entry["role"] for entry in state["created"]])
        self.assertEqual(state.get("jobs", {}), {})

    def test_negative_solver_version_must_fail(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"unexpected_success_roles": ["neg_version"]})
        self.assertIn("must fail closed", str(context.exception))
        state = self.read_state()
        self.assertIn("clean", [entry["role"] for entry in state["created"]])
        self.assertEqual(state.get("jobs", {}), {})

    def test_negative_solver_request_requires_expected_error(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"log_overrides": {"neg_request": "wrong message\n"}})
        self.assertIn("solver rejects a missing request file", str(context.exception))
        state = self.read_state()
        self.assertIn("clean", [entry["role"] for entry in state["created"]])
        self.assertEqual(state.get("jobs", {}), {})

    def test_negative_solver_output_check_must_pass(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"fail_roles": ["neg_verify"]})
        self.assertIn("Job aeroforge-smoke-neg-verify-", str(context.exception))
        state = self.read_state()
        self.assertIn("clean", [entry["role"] for entry in state["created"]])
        self.assertEqual(state.get("jobs", {}), {})

    def test_rbac_rejects_pod_logs_permission(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"auth_overrides": {"get pods/log": True}})
        self.assertIn("worker ServiceAccount cannot get pods/log", str(context.exception))
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])

    def test_rbac_rejects_cluster_wide_job_listing(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"auth_overrides": {"list jobs --all-namespaces": True}})
        self.assertIn(
            "worker ServiceAccount cannot list jobs in all namespaces",
            str(context.exception),
        )
        state = self.read_state()
        self.assertEqual(state.get("created", []), [])

    def test_cleanup_failure_reports_manual_recovery(self):
        with self.assertRaises(self.module.SmokeError) as context:
            self.invoke({"fail_roles": ["clean"]})
        message = str(context.exception)
        self.assertIn("cleanup failed", message)
        self.assertIn("Manual recovery", message)
        self.assertIn("kubectl delete job -n aeroforge -l aeroforge.dev/smoke-run=", message)
        state = self.read_state()
        self.assertIn("clean", [entry["role"] for entry in state["created"]])
        self.assertEqual(state.get("jobs", {}), {})


if __name__ == "__main__":
    unittest.main()
