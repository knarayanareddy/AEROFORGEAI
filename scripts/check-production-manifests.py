#!/usr/bin/env python3
"""Validate production Kubernetes overlays fail closed before operator values exist.

The skeleton intentionally contains operator placeholders. With
``--allow-placeholders`` those placeholders are reported as INCOMPLETE and exit
0, but every hard security finding (unpinned images, root users, missing probes,
missing network policies, plaintext public endpoints, malformed job-service
config) still fails. Without the flag, placeholders fail too.

PyYAML enables structural checks. If PyYAML is unavailable the script still
performs the text-level fail-closed checks so CI jobs without PyYAML do not
silently pass an unsafe overlay.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - exercised in minimal CI jobs
    yaml = None

PLACEHOLDER = re.compile(r"REPLACE_WITH|example\.invalid|PLACEHOLDER", re.I)
IMMUTABLE_IMAGE = re.compile(r"@sha256:[0-9a-f]{64}$")
IMMUTABLE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

BAD_TEXT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brunAsUser:\s*0\b"), "workload runs as UID 0"),
    (re.compile(r"\brunAsNonRoot:\s*false\b"), "runAsNonRoot is disabled"),
    (re.compile(r"\bprivileged:\s*true\b"), "privileged container is enabled"),
    (re.compile(r"\ballowPrivilegeEscalation:\s*true\b"), "allowPrivilegeEscalation is enabled"),
    (re.compile(r"\breadOnlyRootFilesystem:\s*false\b"), "readOnlyRootFilesystem is disabled"),
    (re.compile(r"\bhostNetwork:\s*true\b"), "hostNetwork is enabled"),
    (re.compile(r"\bhostPID:\s*true\b"), "hostPID is enabled"),
    (re.compile(r"\bhostIPC:\s*true\b"), "hostIPC is enabled"),
    (re.compile(r"\bhostPath:\s*"), "hostPath volume is used"),
    (re.compile(r"AEROFORGE_PUBLIC_ORIGIN:\s*[\"']?http://"), "public origin uses plaintext HTTP"),
    (re.compile(r"AEROFORGE_OIDC_ISSUER:\s*[\"']?http://"), "OIDC issuer uses plaintext HTTP"),
    (re.compile(r"AEROFORGE_OIDC_UPSTREAM:\s*[\"']?http://"), "OIDC upstream uses plaintext HTTP"),
]

TEXT_REQUIRED_MARKERS = [
    "kind: NetworkPolicy",
    "kind: Ingress",
    "aeroforge-default-deny",
    "aeroforge-solver-sandbox",
    "aeroforge-api-egress",
    "aeroforge-worker-egress",
    "aeroforge-migration-egress",
    "aeroforge-web-ingress",
    "aeroforge-web-egress",
    "runAsNonRoot: true",
    "readOnlyRootFilesystem: true",
    "allowPrivilegeEscalation: false",
    "readinessProbe:",
    "livenessProbe:",
    "tls:",
]


def _documents(text: str) -> list[dict[str, Any]]:
    assert yaml is not None
    return [doc for doc in yaml.safe_load_all(text) if isinstance(doc, dict)]


def _name(doc: dict[str, Any]) -> str:
    metadata = doc.get("metadata")
    if not isinstance(metadata, dict):
        return "<unnamed>"
    return str(metadata.get("name", "<unnamed>"))


def _check_security_context(name: str, pod: dict[str, Any], hard: list[str]) -> None:
    pod_sc = pod.get("securityContext") or {}
    if pod_sc.get("runAsNonRoot") is not True:
        hard.append(f"{name}: pod securityContext.runAsNonRoot must be true")
    if pod_sc.get("runAsUser") == 0:
        hard.append(f"{name}: pod must not run as UID 0")
    seccomp = pod_sc.get("seccompProfile") or {}
    if seccomp.get("type") != "RuntimeDefault":
        hard.append(f"{name}: pod securityContext.seccompProfile.type must be RuntimeDefault")

    containers = list(pod.get("containers") or [])
    for key in ("initContainers", "ephemeralContainers"):
        containers.extend(pod.get(key) or [])
    for container in containers:
        if not isinstance(container, dict):
            continue
        cname = container.get("name", "<unnamed>")
        label = f"{name}/{cname}"
        sc = container.get("securityContext") or {}
        if sc.get("allowPrivilegeEscalation") is not False:
            hard.append(f"{label}: allowPrivilegeEscalation must be false")
        if sc.get("readOnlyRootFilesystem") is not True:
            hard.append(f"{label}: readOnlyRootFilesystem must be true")
        if sc.get("privileged") is True:
            hard.append(f"{label}: privileged container is forbidden")
        if sc.get("runAsUser") == 0:
            hard.append(f"{label}: container must not run as UID 0")
        capabilities = sc.get("capabilities") or {}
        if "ALL" not in (capabilities.get("drop") or []):
            hard.append(f"{label}: capabilities.drop must include ALL")
        # Deployments that expose ports are HTTP services and need both probes.
        # Worker containers expose no port and have no HTTP probe endpoint.
        if container.get("ports"):
            if not container.get("readinessProbe"):
                hard.append(f"{label}: readinessProbe is missing")
            if not container.get("livenessProbe"):
                hard.append(f"{label}: livenessProbe is missing")


def _check_network_policies(docs: list[tuple[Path, dict[str, Any]]], hard: list[str]) -> None:
    policies: dict[str, dict[str, Any]] = {}
    for _path, doc in docs:
        if doc.get("kind") == "NetworkPolicy":
            policies[_name(doc)] = doc.get("spec") or {}

    for required in (
        "aeroforge-default-deny",
        "aeroforge-solver-sandbox",
        "aeroforge-api-ingress",
        "aeroforge-api-egress",
        "aeroforge-worker-egress",
        "aeroforge-migration-egress",
        "aeroforge-web-ingress",
        "aeroforge-web-egress",
    ):
        if required not in policies:
            hard.append(f"network policy {required} is missing")

    default = policies.get("aeroforge-default-deny")
    if default is not None:
        if default.get("podSelector") != {} or set(default.get("policyTypes") or []) != {"Ingress", "Egress"}:
            hard.append("aeroforge-default-deny must deny all ingress and egress")
        if default.get("ingress") is not None or default.get("egress") is not None:
            hard.append("aeroforge-default-deny must not list ingress or egress rules")

    sandbox = policies.get("aeroforge-solver-sandbox")
    if sandbox is not None:
        selector = (sandbox.get("podSelector") or {}).get("matchLabels") or {}
        if selector.get("app.kubernetes.io/component") != "solver-sandbox":
            hard.append("aeroforge-solver-sandbox must select the solver-sandbox component")
        if set(sandbox.get("policyTypes") or []) != {"Ingress", "Egress"}:
            hard.append("aeroforge-solver-sandbox must apply to ingress and egress")
        if sandbox.get("ingress") != [] or sandbox.get("egress") != []:
            hard.append("aeroforge-solver-sandbox must deny all ingress and egress")

    web_ingress = policies.get("aeroforge-web-ingress")
    if web_ingress is not None:
        selector = (web_ingress.get("podSelector") or {}).get("matchLabels") or {}
        if selector.get("app.kubernetes.io/component") != "web":
            hard.append("aeroforge-web-ingress must select the web component")
        ingress_rules = web_ingress.get("ingress") or []
        if not ingress_rules:
            hard.append("aeroforge-web-ingress must allow the reviewed ingress controller")
        if not any(
            port.get("protocol") == "TCP" and port.get("port") == 8080
            for rule in ingress_rules
            for port in (rule.get("ports") or [])
        ):
            hard.append("aeroforge-web-ingress must expose only TCP 8080")

    web_egress = policies.get("aeroforge-web-egress")
    if web_egress is not None:
        selector = (web_egress.get("podSelector") or {}).get("matchLabels") or {}
        if selector.get("app.kubernetes.io/component") != "web":
            hard.append("aeroforge-web-egress must select the web component")
        rules = web_egress.get("egress") or []
        ports: set[tuple[str, int]] = set()
        api_ports: set[tuple[str, int]] = set()
        for rule in rules:
            for port in rule.get("ports") or []:
                if isinstance(port.get("port"), int):
                    ports.add((str(port.get("protocol")), int(port["port"])))
            for peer in rule.get("to") or []:
                peer_selector = (peer.get("podSelector") or {}).get("matchLabels") or {}
                if peer_selector.get("app.kubernetes.io/component") == "api":
                    for port in rule.get("ports") or []:
                        if isinstance(port.get("port"), int):
                            api_ports.add((str(port.get("protocol")), int(port["port"])))
        for needed in (("UDP", 53), ("TCP", 53), ("TCP", 443)):
            if needed not in ports:
                hard.append(f"aeroforge-web-egress must allow {needed[0]} {needed[1]}")
        if ("TCP", 8000) not in api_ports:
            hard.append("aeroforge-web-egress must allow TCP 8000 to API pods")

    migration_egress = policies.get("aeroforge-migration-egress")
    if migration_egress is not None:
        selector = (migration_egress.get("podSelector") or {}).get("matchLabels") or {}
        if selector != {"app.kubernetes.io/component": "migration"}:
            hard.append("aeroforge-migration-egress must select the migration component")
        if set(migration_egress.get("policyTypes") or []) != {"Egress"}:
            hard.append("aeroforge-migration-egress must apply to egress only")
        ports: set[tuple[str, int]] = set()
        for rule in migration_egress.get("egress") or []:
            for port in rule.get("ports") or []:
                if isinstance(port.get("port"), int):
                    ports.add((str(port.get("protocol")), int(port["port"])))
        expected = {("UDP", 53), ("TCP", 53), ("TCP", 5432)}
        missing = sorted(expected - ports)
        if missing:
            hard.append(f"aeroforge-migration-egress must allow {missing}")
        extra = sorted(ports - expected)
        if extra:
            hard.append(f"aeroforge-migration-egress allows unexpected ports: {extra}")


def _check_config_maps(docs: list[tuple[Path, dict[str, Any]]], hard: list[str]) -> None:
    config_maps: dict[str, dict[str, Any]] = {}
    for _path, doc in docs:
        if doc.get("kind") == "ConfigMap":
            config_maps[_name(doc)] = doc.get("data") or {}

    production = config_maps.get("aeroforge-production-config")
    if production is None:
        hard.append("ConfigMap aeroforge-production-config is missing")
    else:
        if production.get("AEROFORGE_DEPLOYMENT_PROFILE") != "production":
            hard.append("AEROFORGE_DEPLOYMENT_PROFILE must be production")
        for key in ("AEROFORGE_PUBLIC_ORIGIN", "AEROFORGE_OIDC_ISSUER"):
            value = str(production.get(key, ""))
            if not value.startswith("https://"):
                hard.append(f"{key} must use an https:// URL")
        for key in (
            "AEROFORGE_SOLVER_NETWORK_DISABLED",
            "AEROFORGE_WORKER_ROOTLESS",
            "AEROFORGE_WORKER_READ_ONLY_ROOT",
        ):
            if production.get(key) != "true":
                hard.append(f"{key} must be true")
        if not production.get("AEROFORGE_WORKER_SECCOMP_PROFILE"):
            hard.append("AEROFORGE_WORKER_SECCOMP_PROFILE is required")
        if "AEROFORGE_STORAGE_URL" in production:
            hard.append("AEROFORGE_STORAGE_URL must come from a Secret, not aeroforge-production-config")
        image = str(production.get("AEROFORGE_WORKER_IMAGE", ""))
        digest = str(production.get("AEROFORGE_WORKER_IMAGE_DIGEST", ""))
        if not PLACEHOLDER.search(image) and not IMMUTABLE_IMAGE.search(image):
            hard.append("AEROFORGE_WORKER_IMAGE must be pinned to a complete immutable digest")
        if not PLACEHOLDER.search(digest) and not IMMUTABLE_DIGEST.match(digest):
            hard.append("AEROFORGE_WORKER_IMAGE_DIGEST must be an immutable sha256 digest")

    web = config_maps.get("aeroforge-web-config")
    if web is None:
        hard.append("ConfigMap aeroforge-web-config is missing")
        return
    origin = str(web.get("AEROFORGE_PUBLIC_ORIGIN", ""))
    if not origin.startswith("https://"):
        hard.append("web AEROFORGE_PUBLIC_ORIGIN must use https://")
    api_upstream = str(web.get("AEROFORGE_API_UPSTREAM", ""))
    if not (api_upstream.startswith("http://") or api_upstream.startswith("https://")):
        hard.append("web AEROFORGE_API_UPSTREAM must be an http(s) upstream")
    oidc_upstream = str(web.get("AEROFORGE_OIDC_UPSTREAM", ""))
    if not oidc_upstream.startswith("https://"):
        hard.append("web AEROFORGE_OIDC_UPSTREAM must use https://")

    raw_job_config = web.get("job-service-config.json")
    if not isinstance(raw_job_config, str):
        hard.append("web job-service-config.json is missing")
        return
    try:
        job_config = json.loads(raw_job_config)
    except json.JSONDecodeError as exc:
        hard.append(f"web job-service-config.json is not valid JSON: {exc}")
        return
    if not isinstance(job_config, dict):
        hard.append("web job-service-config.json must be a JSON object")
        return
    if job_config.get("schemaVersion") != "aeroforge.job-service.v1":
        hard.append("web job-service-config.json schemaVersion must be aeroforge.job-service.v1")
    project_id = str(job_config.get("projectId", ""))
    if not PLACEHOLDER.search(project_id) and not UUID.match(project_id):
        hard.append("web job-service-config.json projectId must be a UUID")
    issuer = str(job_config.get("issuer", ""))
    if not issuer.startswith("https://"):
        hard.append("web job-service-config.json issuer must use https://")
    if production is not None and job_config.get("audience") != production.get("AEROFORGE_OIDC_AUDIENCE"):
        hard.append("web job-service-config.json audience must match AEROFORGE_OIDC_AUDIENCE")
    if production is not None and issuer != production.get("AEROFORGE_OIDC_ISSUER"):
        hard.append("web job-service-config.json issuer must match AEROFORGE_OIDC_ISSUER")
    for key in ("authorizationEndpoint", "tokenEndpoint"):
        value = str(job_config.get(key, ""))
        if not value.startswith("/") or value.startswith("//"):
            hard.append(f"web job-service-config.json {key} must be a same-origin absolute path")
    redirect_uri = str(job_config.get("redirectUri", ""))
    if not redirect_uri.startswith("https://"):
        hard.append("web job-service-config.json redirectUri must use https://")
    if origin.startswith("https://") and not redirect_uri.startswith(origin.rstrip("/") + "/"):
        hard.append("web job-service-config.json redirectUri must use the web public origin")
    scopes = job_config.get("scopes")
    if not isinstance(scopes, list) or "openid" not in scopes:
        hard.append("web job-service-config.json scopes must include openid")


def _check_workloads(docs: list[tuple[Path, dict[str, Any]]], hard: list[str]) -> None:
    deployment_names: set[str] = set()
    services: set[str] = set()
    ingress_docs: list[dict[str, Any]] = []
    migration_jobs: list[dict[str, Any]] = []

    for path, doc in docs:
        kind = doc.get("kind")
        name = _name(doc)
        if kind == "Deployment":
            deployment_names.add(name)
            pod = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
            _check_security_context(f"Deployment/{name}", pod, hard)
        elif kind == "Job":
            pod = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
            _check_security_context(f"Job/{name}", pod, hard)
            if (doc.get("metadata") or {}).get("labels", {}).get("app.kubernetes.io/component") == "migration":
                migration_jobs.append(doc)
        elif kind == "Service":
            services.add(name)
        elif kind == "Ingress":
            ingress_docs.append(doc)

    for required in ("aeroforge-api", "aeroforge-worker", "aeroforge-web"):
        if required not in deployment_names:
            hard.append(f"Deployment/{required} is missing")
    for required in ("aeroforge-api", "aeroforge-web"):
        if required not in services:
            hard.append(f"Service/{required} is missing")

    if not ingress_docs:
        hard.append("Ingress is missing")
    else:
        for ingress in ingress_docs:
            spec = ingress.get("spec") or {}
            tls = spec.get("tls") or []
            if not tls:
                hard.append(f"Ingress/{_name(ingress)} must configure TLS")
            for rule in spec.get("rules") or []:
                for path_rule in ((rule.get("http") or {}).get("paths") or []):
                    backend = (path_rule.get("backend") or {}).get("service") or {}
                    if backend.get("name") == "aeroforge-web":
                        break
                else:
                    continue
                break
            else:
                hard.append(f"Ingress/{_name(ingress)} must route to Service aeroforge-web")

    if not migration_jobs:
        hard.append("migration Job is missing")
    else:
        found_migration = False
        for job in migration_jobs:
            pod = ((job.get("spec") or {}).get("template") or {}).get("spec") or {}
            for container in pod.get("containers") or []:
                command = container.get("command") or []
                if any("run-production-migrations.py" in str(part) for part in command):
                    found_migration = True
        if not found_migration:
            hard.append(
                "migration Job must run scripts/run-production-migrations.py in the immutable API image"
            )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", default=Path("deploy/k8s/production"))
    parser.add_argument("--allow-placeholders", action="store_true")
    args = parser.parse_args()
    files = sorted(args.directory.glob("*.yaml"))
    if not files:
        print("no production YAML files found", file=sys.stderr)
        return 2

    hard_failures: list[str] = []
    placeholder_failures: list[str] = []
    texts: list[str] = []
    docs: list[tuple[Path, dict[str, Any]]] = []
    images: list[tuple[Path, str]] = []

    for path in files:
        text = path.read_text(encoding="utf-8")
        texts.append(text)
        if PLACEHOLDER.search(text):
            placeholder_failures.append(f"{path}: unresolved operator placeholder")
        for line in text.splitlines():
            if re.match(r"\s+image:\s+", line):
                image = line.split(":", 1)[1].strip().strip("\"'")
                images.append((path, image))
                if not IMMUTABLE_IMAGE.search(image):
                    if PLACEHOLDER.search(image):
                        placeholder_failures.append(f"{path}: container image digest is an operator placeholder: {image}")
                    else:
                        hard_failures.append(
                            f"{path}: container image is not pinned to a complete immutable digest: {image}"
                        )
        for pattern, message in BAD_TEXT_PATTERNS:
            if pattern.search(text):
                hard_failures.append(f"{path}: {message}")
        if "configmap" in path.name.lower() and re.search(r"AEROFORGE_STORAGE_URL:\s*", text):
            hard_failures.append(
                f"{path}: PostgreSQL DSN is stored in a ConfigMap; use a Secret"
            )
        if yaml is not None:
            try:
                parsed = _documents(text)
                docs.extend((path, doc) for doc in parsed)
            except yaml.YAMLError as exc:
                hard_failures.append(f"{path}: invalid YAML: {exc}")

    if not images:
        hard_failures.append("no container images found")

    if yaml is not None:
        _check_workloads(docs, hard_failures)
        _check_network_policies(docs, hard_failures)
        _check_config_maps(docs, hard_failures)
    else:
        combined = "\n".join(texts)
        for marker in TEXT_REQUIRED_MARKERS:
            if marker not in combined:
                hard_failures.append(f"required production control is missing (PyYAML disabled): {marker}")

    # De-duplicate while keeping order: comments and overlapping patterns can
    # report the same finding more than once.
    hard_failures = list(dict.fromkeys(hard_failures))
    placeholder_failures = list(dict.fromkeys(placeholder_failures))

    if hard_failures:
        print("production manifests: FAIL")
        for failure in hard_failures:
            print(f"- {failure}")
        if placeholder_failures and args.allow_placeholders:
            print(f"- note: {len(placeholder_failures)} placeholder finding(s) also present")
        return 1
    if placeholder_failures:
        if args.allow_placeholders:
            print("production manifests: INCOMPLETE (operator placeholders allowed for skeleton checks)")
            for failure in placeholder_failures:
                print(f"- {failure}")
            return 0
        print("production manifests: FAIL")
        for failure in placeholder_failures:
            print(f"- {failure}")
        return 1
    print(f"production manifests: PASS ({len(files)} YAML files, {len(images)} digest-pinned images)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
