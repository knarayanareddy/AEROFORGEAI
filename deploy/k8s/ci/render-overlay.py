#!/usr/bin/env python3
"""Render a test-only production Kubernetes overlay for the CI smoke test.

The production skeleton contains operator placeholders. This script copies the
manifests to a temporary directory and replaces every placeholder with test-only
values. It never writes into deploy/k8s/production and never stores secrets.

It also checks that the production NetworkPolicies allow the migration Job to
reach DNS and PostgreSQL. The CI smoke test does not add a CI-only migration
egress rule, so a production policy gap fails closed before a cluster is used.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

try:
    import yaml
except ImportError:
    print(
        "render-overlay: PyYAML is required to validate the rendered overlay",
        file=sys.stderr,
    )
    raise SystemExit(2)

IMAGE_REF = re.compile(r"^[A-Za-z0-9./_:-]+@sha256:[0-9a-f]{64}$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
CIDR = re.compile(r"^[0-9a-fA-F:.]+/[0-9]{1,3}$")
TEST_PROJECT_UUID = "11111111-1111-4111-8111-111111111111"


def fail(message: str) -> None:
    print(f"render-overlay: FAIL - {message}", file=sys.stderr)
    raise SystemExit(1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--image-ref", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--origin", default="aeroforge.ci.test")
    parser.add_argument("--oidc-upstream-host", default="idp.aeroforge.ci.test")
    parser.add_argument("--pod-cidr", default="192.168.0.0/16")
    parser.add_argument("--service-cidr", default="10.96.0.0/12")
    return parser.parse_args()


def check_migration_egress(network_policy_text: str) -> None:
    docs = [doc for doc in yaml.safe_load_all(network_policy_text) if isinstance(doc, dict)]
    ports: set[tuple[str, int]] = set()
    for doc in docs:
        if doc.get("kind") != "NetworkPolicy":
            continue
        spec = doc.get("spec") or {}
        selector = ((spec.get("podSelector") or {}).get("matchLabels") or {})
        if selector.get("app.kubernetes.io/component") != "migration":
            continue
        if "Egress" not in (spec.get("policyTypes") or []):
            continue
        for rule in spec.get("egress") or []:
            for port in rule.get("ports") or []:
                value = port.get("port")
                if isinstance(value, int):
                    ports.add((str(port.get("protocol")), value))
    required = {("UDP", 53), ("TCP", 53), ("TCP", 5432)}
    missing = sorted(required - ports)
    if missing:
        fail(
            "production NetworkPolicy has no egress allow rule for the migration Job "
            f"(missing ports: {missing}). Add a NetworkPolicy selecting "
            "app.kubernetes.io/component=migration with DNS (TCP/UDP 53) and "
            "PostgreSQL (TCP 5432) egress; the smoke test will not mask a "
            "production policy gap with a CI-only rule."
        )


def main() -> int:
    args = parse_args()
    if not IMAGE_REF.fullmatch(args.image_ref):
        fail("--image-ref must be an immutable repository@sha256:<64 hex> reference")
    if not DIGEST.fullmatch(args.digest):
        fail("--digest must be sha256:<64 lowercase hex>")
    for name, value in (("pod-cidr", args.pod_cidr), ("service-cidr", args.service_cidr)):
        if not CIDR.fullmatch(value):
            fail(f"--{name} must be a CIDR")
    if not re.fullmatch(r"[a-z0-9.-]+", args.origin) or not re.fullmatch(
        r"[a-z0-9.-]+", args.oidc_upstream_host
    ):
        fail("origin and OIDC upstream host must be DNS-style test hostnames")
    if not args.source.is_dir():
        fail(f"source directory does not exist: {args.source}")
    if args.dest.exists():
        fail(f"destination already exists: {args.dest}")

    args.dest.mkdir(parents=True)
    replacements = [
        (
            "registry.example.invalid/aeroforge/web@sha256:REPLACE_WITH_WEB_IMAGE_DIGEST",
            args.image_ref,
        ),
        (
            "registry.example.invalid/aeroforge/api@sha256:REPLACE_WITH_API_IMAGE_DIGEST",
            args.image_ref,
        ),
        (
            "registry.example.invalid/aeroforge/worker@sha256:REPLACE_WITH_WORKER_IMAGE_DIGEST",
            args.image_ref,
        ),
        ("sha256:REPLACE_WITH_WORKER_IMAGE_DIGEST", args.digest),
        ("REPLACE_WITH_REVIEWED_ORIGIN", args.origin),
        ("REPLACE_WITH_REVIEWED_HOST", args.origin),
        ("REPLACE_WITH_OIDC_UPSTREAM", args.oidc_upstream_host),
        ("REPLACE_WITH_PROJECT_UUID", TEST_PROJECT_UUID),
        ("REPLACE_WITH_REVIEWED_CLUSTER_ISSUER", "ci-selfsigned"),
        ("REPLACE_WITH_REVIEWED_INGRESS_CLASS", "nginx"),
        ("REPLACE_WITH_REVIEWED_RWX_STORAGE_CLASS", "standard"),
        ("REPLACE_WITH_REVIEWED_SIGNING_KEY", "ci-test-signing-key"),
        ("REPLACE_WITH_BUCKET", "ci-aeroforge-artifacts"),
        ("# REPLACE_WITH:", "# CI test value:"),
        # CI-only test cluster networks. Ports stay scoped by the production
        # NetworkPolicies; these CIDRs are not production values.
        ("192.0.2.0/24", args.pod_cidr),
        ("198.51.100.0/24", args.service_cidr),
        ("203.0.113.0/24", args.service_cidr),
    ]

    rendered: list[Path] = []
    rendered_texts: list[str] = []
    for source_file in sorted(args.source.glob("*.yaml")):
        text = source_file.read_text(encoding="utf-8")
        for needle, replacement in replacements:
            text = text.replace(needle, replacement)
        if re.search(r"REPLACE_WITH|PLACEHOLDER|example\.invalid", text, re.I):
            fail(f"unresolved placeholder remains in rendered {source_file.name}")
        target = args.dest / source_file.name
        target.write_text(text, encoding="utf-8")
        rendered.append(target)
        rendered_texts.append(text)

    check_migration_egress("\n---\n".join(rendered_texts))

    print(
        f"render-overlay: wrote {len(rendered)} test overlay files to {args.dest}; "
        f"image={args.image_ref}; migration egress policy present"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
