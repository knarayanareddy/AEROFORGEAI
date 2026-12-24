#!/usr/bin/env python3
"""Real-cluster smoke test for the isolated solver Job path.

Run this on a staging or review cluster after applying the production
kustomization with reviewed values. It checks the deployed worker image,
ConfigMap, shared ReadWriteMany PVC, solver Job pod spec, live NetworkPolicy
denial, worker ServiceAccount RBAC, fail-closed API and worker startup checks,
negative solver startup Jobs, and cleanup.

It does not test worker egress to PostgreSQL or object storage, API ingress,
artifact upload, or physics validation. It needs a kubeconfig that can manage
Jobs and Pods in the namespace, run `kubectl auth can-i --as` for the worker
ServiceAccount, and run `kubectl exec` in a running API pod for the fail-closed
HTTP checks. The test fails closed when NetworkPolicy is missing or not
enforced by the cluster CNI.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import PurePosixPath
import re
import secrets
import shutil
import subprocess
import sys
import time

WORKER_DEPLOYMENT = "aeroforge-worker"
CONFIGMAP = "aeroforge-production-config"
WORKER_SA = "aeroforge-worker"
ROLE = "aeroforge-worker-solver-jobs"
ROLE_BINDING = ROLE
SANDBOX_POLICY = "aeroforge-solver-sandbox"
DEFAULT_DENY_POLICY = "aeroforge-default-deny"
PRODUCTION_SECRET = "aeroforge-production-secrets"
API_CONTAINER = "api"
API_LABELS = "app.kubernetes.io/name=aeroforge,app.kubernetes.io/component=api"
SMOKE_LABEL = "aeroforge.dev/smoke-run"
IMMUTABLE_IMAGE = re.compile(r"^\S+@sha256:[0-9a-f]{64}$")

SETUP_SCRIPT = r'''
from pathlib import Path
import json
import os

workdir = Path(os.environ["AEROFORGE_SMOKE_WORKDIR"])
if Path("/var/run/secrets/kubernetes.io/serviceaccount/token").exists():
    raise SystemExit("service account token is mounted")
try:
    Path("/aeroforge-smoke-write-test").write_text("x", encoding="utf-8")
except OSError:
    pass
else:
    raise SystemExit("root filesystem is writable")
workdir.mkdir(parents=True, exist_ok=False)
(workdir / "input.txt").write_text(
    os.environ["AEROFORGE_SMOKE_NONCE"] + "\n", encoding="utf-8"
)
request = {"kind": "wedge", "mach": 5.5, "theta_deg": 10.0, "target_mesh_size_m": 0.04}
(workdir / "request.json").write_text(
    json.dumps(request, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
)
print("SMOKE_SETUP_OK", flush=True)
'''

VERIFY_SCRIPT = r'''
from pathlib import Path
import hashlib
import io
import json
import os
import zipfile

workdir = Path(os.environ["AEROFORGE_SMOKE_WORKDIR"])
if Path("/var/run/secrets/kubernetes.io/serviceaccount/token").exists():
    raise SystemExit("service account token is mounted")
if (workdir / "input.txt").read_text(encoding="utf-8").strip() != os.environ["AEROFORGE_SMOKE_NONCE"]:
    raise SystemExit("setup nonce did not survive on the shared PVC")
bundle = (workdir / "aeroforge-run.zip").read_bytes()
digest = hashlib.sha256(bundle).hexdigest()
sidecar = (workdir / "aeroforge-run.zip.sha256").read_text(encoding="ascii").split()[0]
if sidecar != digest:
    raise SystemExit("bundle SHA-256 does not match the sidecar")
with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
    if archive.testzip() is not None:
        raise SystemExit("bundle ZIP has corrupt entries")
    names = set(archive.namelist())
    for required in ("manifest.json", "solver.json", "verification.json", "case.json"):
        if required not in names:
            raise SystemExit(f"bundle is missing {required}")
    manifest = json.loads(archive.read("manifest.json"))
    if manifest.get("schema") != "aeroforge.run-bundle.v2":
        raise SystemExit("manifest schema is not aeroforge.run-bundle.v2")
    if manifest.get("engine") != "su2-wedge" or manifest.get("engine_version") != "1":
        raise SystemExit("manifest engine metadata is wrong")
    published = manifest.get("published_artifacts", [])
    if len(published) != 1:
        raise SystemExit("manifest must publish only the bundle and its checksum sidecar")
    bundle_spec = published[0]
    if (
        bundle_spec.get("name") != "aeroforge-run.zip"
        or bundle_spec.get("checksum_sidecar") != "aeroforge-run.zip.sha256"
    ):
        raise SystemExit("manifest does not declare the bundle publication sidecar")
    for record in manifest.get("artifacts", []):
        path = record["path"]
        data = archive.read(path)
        if len(data) != record["bytes"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise SystemExit(f"bundle digest mismatch for {path}")
    solver = json.loads(archive.read("solver.json"))
    if solver.get("exit_code") != 0:
        raise SystemExit(f"SU2 exit code is {solver.get('exit_code')!r}")
    if "8.6.0" not in str(solver.get("version_banner", "")):
        raise SystemExit("solver banner is not SU2 8.6.0")
    verification = json.loads(archive.read("verification.json"))
    if verification.get("status") != "PASSED" or verification.get("passed") is not True:
        raise SystemExit(f"physics verification did not pass: {verification!r}")
    errors = verification.get("errors_percent") or {}
    if abs(float(errors.get("beta_deg", 999.0))) > 2.0 or abs(float(errors.get("pressure_ratio", 999.0))) > 2.0:
        raise SystemExit(f"wedge physics errors exceed 2 percent: {verification!r}")
(workdir.parent / "verified.txt").write_text(digest + "\n", encoding="ascii")
print(f"SMOKE_VERIFY_OK {digest} {len(bundle)}", flush=True)
'''

LISTENER_SCRIPT = r'''
import socket

server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("0.0.0.0", 8080))
server.listen(4)
server.settimeout(120)
print("SMOKE_LISTENER_READY", flush=True)
try:
    while True:
        try:
            connection, address = server.accept()
        except socket.timeout:
            break
        print(f"SMOKE_UNEXPECTED_CONNECTION {address}", flush=True)
        connection.close()
finally:
    server.close()
'''

CLIENT_SCRIPT = r'''
import os
import socket

targets = [
    ("ingress", os.environ["SMOKE_INGRESS_HOST"], int(os.environ["SMOKE_INGRESS_PORT"])),
    ("egress", os.environ["SMOKE_EGRESS_HOST"], int(os.environ["SMOKE_EGRESS_PORT"])),
]
for name, host, port in targets:
    try:
        with socket.create_connection((host, port), timeout=3):
            raise SystemExit(f"UNEXPECTED_CONNECTION {name} {host}:{port}")
    except OSError as exc:
        print(f"DENIED {name} {host}:{port} {type(exc).__name__}", flush=True)
print("SMOKE_NETWORK_DENIED_OK", flush=True)
'''

API_PROBE_SCRIPT = r'''
import json
import urllib.error
import urllib.request

base = "http://127.0.0.1:8000"


def fetch(path):
    request = urllib.request.Request(base + path, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            status = response.status
            body = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read()
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {}
    return status, data


status, body = fetch("/health/live")
if status != 200 or body.get("status") != "ok":
    raise SystemExit(f"/health/live is not live: {status} {body}")

status, body = fetch("/health/ready")
findings = body.get("findings")
finding = "durable API adapter is not enabled; local harness cannot serve production traffic"
if status != 503 or body.get("ready") is not False or not isinstance(findings, list) or finding not in findings:
    raise SystemExit(f"/health/ready is not fail-closed: {status} {body}")

status, body = fetch("/health")
if status != 503 or body.get("ready") is not False:
    raise SystemExit(f"/health is not fail-closed: {status} {body}")

status, body = fetch("/v1/smoke")
detail = body.get("detail") if isinstance(body.get("detail"), dict) else {}
if status != 503 or detail.get("code") != "production_adapter_not_enabled":
    raise SystemExit(f"/v1 route is not fail-closed: {status} {body}")

print("SMOKE_API_FAIL_CLOSED_OK", flush=True)
'''

NEGATIVE_VERIFY_SCRIPT = r'''
from pathlib import Path
import os

workdir = Path(os.environ["AEROFORGE_SMOKE_WORKDIR"])
forbidden = (
    "aeroforge-run.zip",
    "aeroforge-run.zip.sha256",
    "manifest.json",
    "solver.json",
    "verification.json",
    "case.json",
)
present = sorted(
    str(path.relative_to(workdir))
    for name in forbidden
    for path in workdir.rglob(name)
)
if present:
    raise SystemExit("negative solver Job wrote outputs: " + ", ".join(present))
print("SMOKE_NEGATIVE_VERIFY_OK", flush=True)
'''

CLEANUP_SCRIPT = r'''
from pathlib import Path
import os
import shutil

target = Path(os.environ["AEROFORGE_SMOKE_DIR"])
if target.exists():
    shutil.rmtree(target)
if target.exists():
    raise SystemExit("smoke directory still exists")
print("SMOKE_CLEANUP_OK", flush=True)
'''


class SmokeError(RuntimeError):
    pass


class SmokeTest:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.ns = args.namespace
        self.run_id = secrets.token_hex(4)
        self.selector = f"{SMOKE_LABEL}={self.run_id}"
        self.created = False
        self.image = ""
        self.pvc_name = ""
        self.work_mount = ""
        self.work_root = ""
        self.su2_bin = ""
        self.repo_root = ""
        self.smoke_dir = ""
        self.workdir = ""
        self.api_host = ""
        self.api_port = 443

    def check(self, condition: bool, message: str) -> None:
        if not condition:
            raise SmokeError(message)
        print(f"PASS {message}", flush=True)

    def kubectl(self, *args: str, input_data: str | None = None, check: bool = True):
        command = [self.args.kubectl, *args]
        result = subprocess.run(command, input=input_data, text=True, capture_output=True)
        if check and result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise SmokeError(f"kubectl {' '.join(args)} failed: {detail}")
        return result

    def get_json(self, kind: str, name: str, namespace: str | None = None):
        target_ns = namespace or self.ns
        result = self.kubectl("-n", target_ns, "get", kind, name, "-o", "json")
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise SmokeError(f"kubectl returned invalid JSON for {kind}/{name}") from exc

    def list_label(self, kind: str, selector: str):
        result = self.kubectl("-n", self.ns, "get", kind, "-l", selector, "-o", "json")
        return json.loads(result.stdout).get("items", [])

    def can_i(self, verb: str, resource: str, user: str, *, all_namespaces: bool = False) -> bool:
        args = ["auth", "can-i", verb, resource, f"--as={user}"]
        if all_namespaces:
            args.append("--all-namespaces")
        else:
            args.extend(["-n", self.ns])
        result = self.kubectl(*args, check=False)
        answer = result.stdout.strip().lower()
        if result.returncode not in (0, 1) or answer not in ("yes", "no"):
            detail = result.stderr.strip() or result.stdout.strip()
            raise SmokeError(f"kubectl auth can-i {verb} {resource} did not return yes/no: {detail}")
        return answer == "yes"

    def check_policies(self) -> None:
        sandbox = self.get_json("networkpolicy", SANDBOX_POLICY).get("spec", {})
        selector = (sandbox.get("podSelector") or {}).get("matchLabels") or {}
        self.check(
            selector.get("app.kubernetes.io/component") == "solver-sandbox",
            "solver NetworkPolicy selects the solver-sandbox label",
        )
        self.check(
            {"Ingress", "Egress"}.issubset(set(sandbox.get("policyTypes") or []))
            and not sandbox.get("ingress")
            and not sandbox.get("egress"),
            "solver NetworkPolicy denies all ingress and egress",
        )
        default = self.get_json("networkpolicy", DEFAULT_DENY_POLICY).get("spec", {})
        self.check(
            not default.get("podSelector")
            and {"Ingress", "Egress"}.issubset(set(default.get("policyTypes") or []))
            and not default.get("ingress")
            and not default.get("egress"),
            "default-deny NetworkPolicy denies all namespace traffic",
        )

    def check_rbac(self) -> None:
        role = self.get_json("role", ROLE)
        rules = role.get("rules") or []
        self.check(
            len(rules) == 1
            and set(rules[0].get("apiGroups") or []) == {"batch"}
            and set(rules[0].get("resources") or []) == {"jobs"}
            and set(rules[0].get("verbs") or []) == {"create", "delete", "get", "list", "watch"},
            "worker Role allows only Job management",
        )
        binding = self.get_json("rolebinding", ROLE_BINDING)
        ref = binding.get("roleRef") or {}
        self.check(
            ref.get("kind") == "Role" and ref.get("name") == ROLE,
            "worker RoleBinding references the worker Job Role",
        )
        subjects = binding.get("subjects") or []
        self.check(
            any(
                s.get("kind") == "ServiceAccount"
                and s.get("name") == WORKER_SA
                and s.get("namespace") == self.ns
                for s in subjects
            ),
            "worker RoleBinding binds the worker ServiceAccount",
        )
        user = f"system:serviceaccount:{self.ns}:{WORKER_SA}"
        for verb in ("create", "get", "list", "watch", "delete"):
            self.check(self.can_i(verb, "jobs", user), f"worker ServiceAccount can {verb} jobs")
        for verb, resource in (
            ("create", "pods"),
            ("get", "pods"),
            ("get", "pods/log"),
            ("get", "secrets"),
            ("create", "pods/exec"),
            ("create", "serviceaccounts"),
            ("create", "rolebindings"),
        ):
            self.check(
                not self.can_i(verb, resource, user),
                f"worker ServiceAccount cannot {verb} {resource}",
            )
        self.check(
            not self.can_i("list", "jobs", user, all_namespaces=True),
            "worker ServiceAccount cannot list jobs in all namespaces",
        )

    def preflight(self) -> None:
        self.kubectl("version", "--client")
        self.kubectl("-n", self.ns, "get", "namespace", self.ns, "-o", "name")
        config = self.get_json("configmap", CONFIGMAP).get("data") or {}
        self.check(
            config.get("AEROFORGE_DEPLOYMENT_PROFILE") == "production",
            "ConfigMap selects the production profile",
        )
        self.check(
            config.get("AEROFORGE_SOLVER_NETWORK_DISABLED") == "true",
            "ConfigMap records solver network isolation",
        )
        self.pvc_name = str(config.get("AEROFORGE_SOLVER_WORK_PVC") or "")
        self.work_mount = str(config.get("AEROFORGE_SOLVER_WORK_MOUNT") or "")
        self.work_root = str(config.get("AEROFORGE_WORKER_WORK_ROOT") or "")
        self.su2_bin = str(config.get("SU2_BIN") or "")
        self.repo_root = str(config.get("AEROFORGE_REPO_ROOT") or "")
        self.check(bool(self.pvc_name), "ConfigMap names the solver work PVC")
        for label, value in (
            ("AEROFORGE_SOLVER_WORK_MOUNT", self.work_mount),
            ("AEROFORGE_WORKER_WORK_ROOT", self.work_root),
            ("SU2_BIN", self.su2_bin),
            ("AEROFORGE_REPO_ROOT", self.repo_root),
        ):
            self.check(
                value.startswith("/") and ".." not in PurePosixPath(value).parts,
                f"{label} is a safe absolute path",
            )
        self.check(
            self.work_root.startswith(self.work_mount.rstrip("/") + "/"),
            "worker work root is inside the solver work mount",
        )
        deployment = self.get_json("deployment", WORKER_DEPLOYMENT)
        template = deployment["spec"]["template"]["spec"]
        self.check(
            template.get("serviceAccountName") == WORKER_SA,
            "worker Deployment uses the worker ServiceAccount",
        )
        self.check(
            template.get("automountServiceAccountToken") is True,
            "worker Deployment mounts its ServiceAccount token",
        )
        worker = next(
            (c for c in template.get("containers", []) if c.get("name") == "worker"),
            None,
        )
        if worker is None:
            raise SmokeError("worker Deployment has no worker container")
        self.image = str(worker.get("image") or "")
        self.check(
            bool(IMMUTABLE_IMAGE.fullmatch(self.image)),
            "worker Deployment uses an immutable runner image digest",
        )
        mounts = {m.get("name"): m.get("mountPath") for m in worker.get("volumeMounts", [])}
        self.check(
            mounts.get("work") == self.work_mount,
            "worker container mounts the shared work path",
        )
        volumes = {v.get("name"): v for v in template.get("volumes", [])}
        work_volume = volumes.get("work", {})
        claim = (work_volume.get("persistentVolumeClaim") or {}).get("claimName")
        self.check(
            claim == self.pvc_name and "hostPath" not in work_volume,
            "worker Deployment mounts the configured PVC",
        )
        pvc = self.get_json("persistentvolumeclaim", self.pvc_name)
        self.check(
            pvc.get("status", {}).get("phase") == "Bound",
            "shared work PVC is Bound",
        )
        modes = pvc.get("spec", {}).get("accessModes", [])
        self.check("ReadWriteMany" in modes, "shared work PVC supports ReadWriteMany")
        storage_class = str(pvc.get("spec", {}).get("storageClassName") or "")
        self.check(
            bool(storage_class) and "REPLACE_WITH" not in storage_class,
            "shared work PVC uses a concrete storage class",
        )
        self.smoke_dir = f"{self.work_root.rstrip('/')}/aeroforge-smoke-{self.run_id}"
        self.workdir = f"{self.smoke_dir}/work"
        self.check(
            ".." not in PurePosixPath(self.workdir).parts,
            "smoke work directory path is safe",
        )
        self.check_policies()
        self.check_rbac()
        api_service = self.get_json("service", "kubernetes", namespace="default")
        self.api_host = str(api_service.get("spec", {}).get("clusterIP") or "")
        ports = api_service.get("spec", {}).get("ports") or []
        if not self.api_host or self.api_host == "None" or not ports:
            raise SmokeError("cannot resolve the Kubernetes API Service ClusterIP for the egress probe")
        self.api_port = int(ports[0].get("port", 443))

    def work_subpath(self) -> str:
        mount = PurePosixPath(self.work_mount)
        workdir = PurePosixPath(self.workdir)
        try:
            relative = workdir.relative_to(mount)
        except ValueError as exc:
            raise SmokeError("smoke work directory is outside the solver work mount") from exc
        if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
            raise SmokeError("smoke work directory subPath is unsafe")
        return "/".join(relative.parts)

    def job_manifest(
        self,
        name: str,
        command: list[str],
        env: dict[str, str] | None = None,
        *,
        deadline: int | None = None,
        lightweight: bool = False,
        env_from: list[dict[str, str]] | None = None,
        container_name: str = "solver",
        work_mount: str | None = None,
        work_subpath: str | None = None,
    ):
        labels = {
            "app.kubernetes.io/name": "aeroforge",
            "app.kubernetes.io/component": "solver-sandbox",
            SMOKE_LABEL: self.run_id,
        }
        resources = (
            {"requests": {"cpu": "250m", "memory": "256Mi"}, "limits": {"cpu": "1", "memory": "1Gi"}}
            if lightweight
            else {"requests": {"cpu": "1", "memory": "1Gi"}, "limits": {"cpu": "4", "memory": "8Gi"}}
        )
        work_mount_entry: dict[str, str] = {
            "name": "work",
            "mountPath": self.work_mount if work_mount is None else work_mount,
        }
        if work_subpath is not None:
            work_mount_entry["subPath"] = work_subpath
        container = {
            "name": container_name,
            "image": self.image,
            "imagePullPolicy": "IfNotPresent",
            "command": command,
            "env": [
                {"name": key, "value": str(value)}
                for key, value in (env or {}).items()
            ],
            "resources": resources,
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
            "volumeMounts": [
                work_mount_entry,
                {"name": "tmp", "mountPath": "/tmp"},
            ],
        }
        if env_from:
            container["envFrom"] = env_from
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": self.ns, "labels": labels},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": int(deadline if deadline is not None else self.args.timeout),
                "ttlSecondsAfterFinished": 300,
                "template": {
                    "metadata": {"labels": dict(labels)},
                    "spec": {
                        "restartPolicy": "Never",
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": 10001,
                            "runAsGroup": 10001,
                            "fsGroup": 10001,
                            "fsGroupChangePolicy": "OnRootMismatch",
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [container],
                        "volumes": [
                            {"name": "work", "persistentVolumeClaim": {"claimName": self.pvc_name}},
                            {"name": "tmp", "emptyDir": {"sizeLimit": "2Gi"}},
                        ],
                    },
                },
            },
        }

    def create_job(self, manifest) -> None:
        self.created = True
        name = manifest["metadata"]["name"]
        self.kubectl("-n", self.ns, "create", "-f", "-", input_data=json.dumps(manifest))
        print(f"Created Job {name}", flush=True)

    def delete_job(self, name: str) -> None:
        result = self.kubectl(
            "-n", self.ns, "delete", "job", name,
            "--ignore-not-found", "--wait=true", check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise SmokeError(f"could not delete Job {name}: {detail}")

    def job_logs(self, name: str) -> str:
        result = self.kubectl("-n", self.ns, "logs", f"job/{name}", "--tail=80", check=False)
        return (result.stdout + result.stderr).strip()

    def wait_job(self, name: str, timeout: int | None = None):
        limit = self.args.timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            job = self.get_json("job", name)
            status = job.get("status") or {}
            if int(status.get("succeeded") or 0) >= 1:
                return job
            if int(status.get("failed") or 0) >= 1:
                raise SmokeError(
                    f"Job {name} failed: {json.dumps(status)[:800]}\n{self.job_logs(name)}"
                )
            time.sleep(1)
        raise SmokeError(f"Job {name} did not finish within {limit}s\n{self.job_logs(name)}")

    def wait_job_failed(self, name: str, timeout: int | None = None):
        limit = self.args.timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            job = self.get_json("job", name)
            status = job.get("status") or {}
            if int(status.get("succeeded") or 0) >= 1:
                raise SmokeError(
                    f"Job {name} succeeded but must fail closed\n{self.job_logs(name)}"
                )
            if int(status.get("failed") or 0) >= 1:
                return job
            time.sleep(1)
        raise SmokeError(
            f"Job {name} did not fail within {limit}s\n{self.job_logs(name)}"
        )

    def wait_listener(self, name: str, timeout: int = 120) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.get_json("job", name)
            status = job.get("status") or {}
            if int(status.get("failed") or 0) >= 1:
                raise SmokeError(
                    f"listener Job {name} failed: {json.dumps(status)[:800]}\n{self.job_logs(name)}"
                )
            for pod in self.list_label("pods", f"job-name={name}"):
                pod_status = pod.get("status") or {}
                if pod_status.get("phase") == "Running" and pod_status.get("podIP"):
                    if "SMOKE_LISTENER_READY" in self.job_logs(name):
                        return str(pod_status["podIP"])
            time.sleep(1)
        raise SmokeError(
            f"listener Job {name} did not become ready within {timeout}s\n{self.job_logs(name)}"
        )

    def wait_no_resources(self, kind: str, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.list_label(kind, self.selector):
                return
            time.sleep(1)
        raise SmokeError(f"{kind} with {self.selector} still exist after {timeout}s")

    def validate_solver_job(self, job) -> None:
        labels = (job.get("metadata") or {}).get("labels") or {}
        self.check(
            labels.get("app.kubernetes.io/component") == "solver-sandbox"
            and labels.get(SMOKE_LABEL) == self.run_id,
            "solver Job has sandbox and smoke labels",
        )
        spec = job.get("spec") or {}
        self.check(
            spec.get("backoffLimit") == 0
            and int(spec.get("activeDeadlineSeconds") or 0) >= 1,
            "solver Job has fail-closed retry and deadline settings",
        )
        template = spec.get("template") or {}
        pod = template.get("spec") or {}
        pod_labels = (template.get("metadata") or {}).get("labels") or {}
        self.check(
            pod_labels.get("app.kubernetes.io/component") == "solver-sandbox",
            "solver pod template carries the sandbox label",
        )
        self.check(
            pod.get("restartPolicy") == "Never"
            and pod.get("automountServiceAccountToken") is False
            and pod.get("enableServiceLinks") is False,
            "solver pod has no service account token and no service links",
        )
        security = pod.get("securityContext") or {}
        self.check(
            security.get("runAsNonRoot") is True
            and security.get("runAsUser") == 10001
            and security.get("runAsGroup") == 10001
            and security.get("fsGroup") == 10001
            and (security.get("seccompProfile") or {}).get("type") == "RuntimeDefault",
            "solver pod uses non-root UID/GID 10001 and RuntimeDefault seccomp",
        )
        containers = pod.get("containers") or []
        if len(containers) != 1:
            raise SmokeError("solver Job must have exactly one container")
        container = containers[0]
        self.check(
            container.get("name") == "solver" and container.get("image") == self.image,
            "solver Job uses the worker runner image digest",
        )
        self.check(
            container.get("command") == ["python", "-m", "aeroforge_integration.solver_runner"],
            "solver Job runs the solver_runner entrypoint",
        )
        csecurity = container.get("securityContext") or {}
        self.check(
            csecurity.get("allowPrivilegeEscalation") is False
            and csecurity.get("readOnlyRootFilesystem") is True
            and csecurity.get("capabilities") == {"drop": ["ALL"]},
            "solver container is read-only with dropped capabilities",
        )
        env = {entry.get("name"): entry.get("value") for entry in container.get("env") or []}
        expected = {
            "AEROFORGE_SOLVER_WORKDIR": self.workdir,
            "AEROFORGE_ENGINE_ID": "su2-wedge",
            "AEROFORGE_ENGINE_VERSION": "1",
            "AEROFORGE_ENGINE_REQUEST_PATH": f"{self.workdir}/request.json",
            "AEROFORGE_ENGINE_TIMEOUT": "300",
            "SU2_BIN": self.su2_bin,
            "AEROFORGE_REPO_ROOT": self.repo_root,
        }
        self.check(
            all(env.get(key) == value for key, value in expected.items()),
            "solver Job passes engine request file, workdir, SU2_BIN, and repo root",
        )
        mount_entries = container.get("volumeMounts") or []
        mounts = {
            mount.get("name"): mount.get("mountPath")
            for mount in mount_entries
        }
        work_mounts = [mount for mount in mount_entries if mount.get("name") == "work"]
        expected_subpath = self.work_subpath()
        self.check(
            len(work_mounts) == 1
            and work_mounts[0].get("mountPath") == self.workdir
            and work_mounts[0].get("subPath") == expected_subpath
            and expected_subpath not in {"", "/", ".", ".."}
            and not expected_subpath.startswith("/")
            and ".." not in expected_subpath.split("/"),
            "solver container mounts only its own attempt directory subPath",
        )
        self.check(
            len(mount_entries) == 2 and mounts.get("tmp") == "/tmp",
            "solver container mounts only work and tmp",
        )
        volumes = {volume.get("name"): volume for volume in pod.get("volumes") or []}
        work_volume = volumes.get("work") or {}
        tmp_volume = volumes.get("tmp") or {}
        self.check(
            (work_volume.get("persistentVolumeClaim") or {}).get("claimName") == self.pvc_name
            and "hostPath" not in work_volume
            and (tmp_volume.get("emptyDir") or {}).get("sizeLimit") == "2Gi",
            "solver pod uses the shared PVC and bounded tmp volume",
        )

    def wait_api_pod(self) -> str:
        result = self.kubectl(
            "-n", self.ns, "get", "pods", "-l", API_LABELS, "-o", "json", check=False
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise SmokeError(f"could not list API pods: {detail}")
        try:
            items = json.loads(result.stdout).get("items", [])
        except json.JSONDecodeError as exc:
            raise SmokeError("kubectl returned invalid JSON for API pods") from exc
        for pod in items:
            name = (pod.get("metadata") or {}).get("name")
            phase = (pod.get("status") or {}).get("phase")
            if name and phase == "Running":
                return str(name)
        raise SmokeError("no running API pod found for fail-closed checks")

    def run_api_checks(self) -> None:
        pod = self.wait_api_pod()
        result = self.kubectl(
            "-n", self.ns, "exec", pod, "-c", API_CONTAINER, "--",
            "python", "-c", API_PROBE_SCRIPT, check=False,
        )
        output = (result.stdout + result.stderr).strip()
        if result.returncode != 0 or "SMOKE_API_FAIL_CLOSED_OK" not in result.stdout:
            raise SmokeError(f"API fail-closed check failed: {output[:1200]}")
        self.check(True, "production API stays fail-closed for health and v1 routes")

    def run_worker_gate_check(self) -> None:
        name = f"aeroforge-smoke-worker-gate-{self.run_id}"
        limit = min(self.args.timeout, 120)
        self.create_job(
            self.job_manifest(
                name,
                ["python", "-m", "aeroforge_integration.worker"],
                {"AEROFORGE_ENABLE_WORKER": "false"},
                deadline=limit,
                lightweight=True,
                env_from=[
                    {"configMapRef": {"name": CONFIGMAP}},
                    {"secretRef": {"name": PRODUCTION_SECRET}},
                ],
                container_name="worker",
            )
        )
        self.wait_job_failed(name, timeout=limit)
        self.check(
            "durable worker loop is disabled" in self.job_logs(name),
            "worker startup gate fails closed without AEROFORGE_ENABLE_WORKER=true",
        )

    def run_negative_solver_checks(self) -> None:
        limit = min(self.args.timeout, 120)
        isolated_work = {
            "work_mount": self.workdir,
            "work_subpath": self.work_subpath(),
        }
        base_env = {
            "AEROFORGE_SOLVER_WORKDIR": self.workdir,
            "AEROFORGE_ENGINE_ID": "su2-wedge",
            "AEROFORGE_ENGINE_TIMEOUT": "300",
            "SU2_BIN": self.su2_bin,
            "AEROFORGE_REPO_ROOT": self.repo_root,
        }
        command = ["python", "-m", "aeroforge_integration.solver_runner"]

        wrong_version = f"aeroforge-smoke-neg-version-{self.run_id}"
        self.create_job(
            self.job_manifest(
                wrong_version,
                command,
                {
                    **base_env,
                    "AEROFORGE_ENGINE_VERSION": "2",
                    "AEROFORGE_ENGINE_REQUEST_PATH": f"{self.workdir}/request.json",
                },
                deadline=limit,
                lightweight=True,
                **isolated_work,
            )
        )
        self.wait_job_failed(wrong_version, timeout=limit)
        self.check(
            "AEROFORGE_ENGINE_VERSION does not match the registered engine"
            in self.job_logs(wrong_version),
            "solver rejects a mismatched engine version before running SU2",
        )

        missing_request = f"aeroforge-smoke-neg-request-{self.run_id}"
        self.create_job(
            self.job_manifest(
                missing_request,
                command,
                {
                    **base_env,
                    "AEROFORGE_ENGINE_VERSION": "1",
                    "AEROFORGE_ENGINE_REQUEST_PATH": f"{self.workdir}/missing-request.json",
                },
                deadline=limit,
                lightweight=True,
                **isolated_work,
            )
        )
        self.wait_job_failed(missing_request, timeout=limit)
        self.check(
            "AEROFORGE_ENGINE_REQUEST_PATH must be an existing file"
            in self.job_logs(missing_request),
            "solver rejects a missing request file before running SU2",
        )

        verifier = f"aeroforge-smoke-neg-verify-{self.run_id}"
        self.create_job(
            self.job_manifest(
                verifier,
                ["python", "-c", NEGATIVE_VERIFY_SCRIPT],
                {"AEROFORGE_SMOKE_WORKDIR": self.workdir},
                deadline=limit,
                lightweight=True,
                **isolated_work,
            )
        )
        self.wait_job(verifier, timeout=limit)
        self.check(
            "SMOKE_NEGATIVE_VERIFY_OK" in self.job_logs(verifier),
            "negative solver Jobs created no bundle or solver files on the shared PVC",
        )

    def run_solver_job(self) -> None:
        nonce = secrets.token_hex(16)
        setup = f"aeroforge-smoke-setup-{self.run_id}"
        self.create_job(
            self.job_manifest(
                setup,
                ["python", "-c", SETUP_SCRIPT],
                {
                    "AEROFORGE_SMOKE_WORKDIR": self.workdir,
                    "AEROFORGE_SMOKE_NONCE": nonce,
                },
            )
        )
        self.wait_job(setup)
        self.check(
            "SMOKE_SETUP_OK" in self.job_logs(setup),
            "setup Job created the shared work directory without a service account token",
        )
        self.run_negative_solver_checks()
        solver = f"aeroforge-smoke-solver-{self.run_id}"
        self.create_job(
            self.job_manifest(
                solver,
                ["python", "-m", "aeroforge_integration.solver_runner"],
                {
                    "AEROFORGE_SOLVER_WORKDIR": self.workdir,
                    "AEROFORGE_ENGINE_ID": "su2-wedge",
                    "AEROFORGE_ENGINE_VERSION": "1",
                    "AEROFORGE_ENGINE_REQUEST_PATH": f"{self.workdir}/request.json",
                    "AEROFORGE_ENGINE_TIMEOUT": "300",
                    "SU2_BIN": self.su2_bin,
                    "AEROFORGE_REPO_ROOT": self.repo_root,
                },
                work_mount=self.workdir,
                work_subpath=self.work_subpath(),
            )
        )
        self.validate_solver_job(self.get_json("job", solver))
        solver_job = self.wait_job(solver)
        self.check(
            int((solver_job.get("status") or {}).get("succeeded") or 0) >= 1,
            "solver Job completed with real SU2 on the shared PVC",
        )
        verifier = f"aeroforge-smoke-verify-{self.run_id}"
        self.create_job(
            self.job_manifest(
                verifier,
                ["python", "-c", VERIFY_SCRIPT],
                {
                    "AEROFORGE_SMOKE_WORKDIR": self.workdir,
                    "AEROFORGE_SMOKE_NONCE": nonce,
                },
            )
        )
        self.wait_job(verifier)
        self.check(
            "SMOKE_VERIFY_OK" in self.job_logs(verifier),
            "verifier Job verified the bundle, manifest, SU2 exit 0, and passed residual/physics gates",
        )

    def run_network_probe(self) -> None:
        limit = min(self.args.timeout, 120)
        listener = f"aeroforge-smoke-listen-{self.run_id}"
        self.create_job(
            self.job_manifest(
                listener,
                ["python", "-c", LISTENER_SCRIPT],
                {},
                deadline=limit,
                lightweight=True,
            )
        )
        listener_ip = self.wait_listener(listener, timeout=limit)
        client = f"aeroforge-smoke-client-{self.run_id}"
        self.create_job(
            self.job_manifest(
                client,
                ["python", "-c", CLIENT_SCRIPT],
                {
                    "SMOKE_INGRESS_HOST": listener_ip,
                    "SMOKE_INGRESS_PORT": "8080",
                    "SMOKE_EGRESS_HOST": self.api_host,
                    "SMOKE_EGRESS_PORT": str(self.api_port),
                },
                deadline=limit,
                lightweight=True,
            )
        )
        self.wait_job(client, timeout=limit)
        self.check(
            "SMOKE_NETWORK_DENIED_OK" in self.job_logs(client),
            "solver-labeled Jobs cannot connect to each other or the Kubernetes API",
        )

    def cleanup(self) -> None:
        if not self.created:
            return
        try:
            for job in self.list_label("jobs", self.selector):
                self.delete_job(job["metadata"]["name"])
            self.wait_no_resources("pods", 60)
            cleanup_job = f"aeroforge-smoke-clean-{self.run_id}"
            try:
                self.create_job(
                    self.job_manifest(
                        cleanup_job,
                        ["python", "-c", CLEANUP_SCRIPT],
                        {"AEROFORGE_SMOKE_DIR": self.smoke_dir},
                        deadline=min(self.args.timeout, 120),
                        lightweight=True,
                    )
                )
                self.wait_job(cleanup_job, timeout=min(self.args.timeout, 120))
                self.check(
                    "SMOKE_CLEANUP_OK" in self.job_logs(cleanup_job),
                    "cleanup Job removed the smoke directory from the shared PVC",
                )
            finally:
                self.kubectl(
                    "-n", self.ns, "delete", "job", cleanup_job,
                    "--ignore-not-found", "--wait=true", check=False,
                )
                self.wait_no_resources("pods", 60)
            self.check(
                not self.list_label("jobs", self.selector)
                and not self.list_label("pods", self.selector),
                "cleanup left no smoke Jobs or pods",
            )
        except Exception as exc:
            raise SmokeError(
                f"cleanup failed: {exc}. Manual recovery: "
                f"kubectl delete job -n {self.ns} -l {self.selector} --ignore-not-found; "
                f"remove {self.smoke_dir} from PVC {self.pvc_name}."
            ) from exc

    def run(self) -> None:
        failure = None
        try:
            self.preflight()
            self.run_api_checks()
            self.run_worker_gate_check()
            self.run_solver_job()
            self.run_network_probe()
        except Exception as exc:
            failure = exc
        finally:
            try:
                self.cleanup()
            except Exception as cleanup_exc:
                if failure is None:
                    failure = cleanup_exc
                else:
                    failure = SmokeError(f"{failure}; {cleanup_exc}")
        if failure is not None:
            raise failure
        print(f"SMOKE PASSED namespace={self.ns} run_id={self.run_id}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="aeroforge")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--kubectl", default=os.environ.get("KUBECTL", "kubectl"))
    args = parser.parse_args()
    if args.timeout < 60:
        parser.error("--timeout must be at least 60 seconds")
    if not shutil.which(args.kubectl):
        parser.error(f"{args.kubectl} was not found on PATH")
    try:
        SmokeTest(args).run()
    except SmokeError as exc:
        print(f"SMOKE FAILED: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
