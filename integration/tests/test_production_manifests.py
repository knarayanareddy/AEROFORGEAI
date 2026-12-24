from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION = ROOT / "deploy" / "k8s" / "production"


def load_docs(name: str) -> list[dict]:
    return [doc for doc in yaml.safe_load_all((PRODUCTION / name).read_text(encoding="utf-8")) if doc]


def by_name(docs: list[dict]) -> dict[str, dict]:
    return {doc["metadata"]["name"]: doc for doc in docs}


class ProductionManifestPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policies = by_name(load_docs("networkpolicy.yaml"))

    def test_default_deny_and_solver_sandbox_deny_all(self):
        default = self.policies["aeroforge-default-deny"]["spec"]
        self.assertEqual(default["podSelector"], {})
        self.assertEqual(set(default["policyTypes"]), {"Ingress", "Egress"})
        self.assertNotIn("ingress", default)
        self.assertNotIn("egress", default)

        sandbox = self.policies["aeroforge-solver-sandbox"]["spec"]
        self.assertEqual(
            sandbox["podSelector"]["matchLabels"],
            {"app.kubernetes.io/component": "solver-sandbox"},
        )
        self.assertEqual(set(sandbox["policyTypes"]), {"Ingress", "Egress"})
        self.assertEqual(sandbox["ingress"], [])
        self.assertEqual(sandbox["egress"], [])

    def test_worker_has_no_ingress_and_scoped_egress_with_api_server(self):
        spec = self.policies["aeroforge-worker-egress"]["spec"]
        self.assertEqual(spec["podSelector"]["matchLabels"], {"app.kubernetes.io/component": "worker"})
        self.assertEqual(set(spec["policyTypes"]), {"Ingress", "Egress"})
        self.assertEqual(spec["ingress"], [])
        ip_ports = {}
        ports = set()
        for rule in spec["egress"]:
            for port in rule.get("ports", []):
                ports.add((port["protocol"], port["port"]))
            for peer in rule.get("to", []):
                if "ipBlock" in peer:
                    ip_ports[peer["ipBlock"]["cidr"]] = {
                        (port["protocol"], port["port"]) for port in rule.get("ports", [])
                    }
        self.assertIn(("UDP", 53), ports)
        self.assertIn(("TCP", 53), ports)
        self.assertEqual(ip_ports["192.0.2.0/24"], {("TCP", 5432)})
        self.assertEqual(ip_ports["198.51.100.0/24"], {("TCP", 443)})
        self.assertEqual(ip_ports["203.0.113.0/24"], {("TCP", 443)})

    def test_migration_job_has_scoped_dns_and_postgres_egress(self):
        spec = self.policies["aeroforge-migration-egress"]["spec"]
        self.assertEqual(
            spec["podSelector"]["matchLabels"],
            {"app.kubernetes.io/component": "migration"},
        )
        self.assertEqual(spec["policyTypes"], ["Egress"])
        ip_ports = {}
        ports = set()
        for rule in spec["egress"]:
            for port in rule.get("ports", []):
                ports.add((port["protocol"], port["port"]))
            for peer in rule.get("to", []):
                if "ipBlock" in peer:
                    ip_ports[peer["ipBlock"]["cidr"]] = {
                        (port["protocol"], port["port"]) for port in rule.get("ports", [])
                    }
        self.assertIn(("UDP", 53), ports)
        self.assertIn(("TCP", 53), ports)
        self.assertEqual(ip_ports["192.0.2.0/24"], {("TCP", 5432)})
        self.assertNotIn("198.51.100.0/24", ip_ports)
        self.assertNotIn("203.0.113.0/24", ip_ports)

    def test_api_keeps_scoped_egress_and_ingress_only_on_http_port(self):
        egress = self.policies["aeroforge-api-egress"]["spec"]
        ip_ports = {}
        ports = set()
        for rule in egress["egress"]:
            for port in rule.get("ports", []):
                ports.add((port["protocol"], port["port"]))
            for peer in rule.get("to", []):
                if "ipBlock" in peer:
                    ip_ports[peer["ipBlock"]["cidr"]] = {
                        (port["protocol"], port["port"]) for port in rule.get("ports", [])
                    }
        self.assertIn(("UDP", 53), ports)
        self.assertIn(("TCP", 53), ports)
        self.assertEqual(ip_ports["192.0.2.0/24"], {("TCP", 5432)})
        self.assertEqual(ip_ports["198.51.100.0/24"], {("TCP", 443)})
        self.assertNotIn("203.0.113.0/24", ip_ports)

        ingress = self.policies["aeroforge-api-ingress"]["spec"]
        self.assertEqual(len(ingress["ingress"]), 1)
        rule = ingress["ingress"][0]
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8000}])
        self.assertEqual(
            rule["from"][0]["namespaceSelector"]["matchLabels"],
            {"kubernetes.io/metadata.name": "ingress-nginx"},
        )

    def test_worker_manifest_uses_token_rbac_and_shared_work_volume(self):
        deployment = load_docs("worker-deployment.yaml")[0]
        pod = deployment["spec"]["template"]["spec"]
        self.assertIs(pod["automountServiceAccountToken"], True)
        self.assertEqual(pod["serviceAccountName"], "aeroforge-worker")
        self.assertEqual(pod["securityContext"]["fsGroup"], 10001)
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        self.assertEqual(volumes["work"]["persistentVolumeClaim"]["claimName"], "aeroforge-work")
        self.assertNotIn("emptyDir", volumes["work"])
        container = pod["containers"][0]
        self.assertEqual(container["name"], "worker")
        self.assertEqual(container["volumeMounts"], [{"name": "work", "mountPath": "/work"}])
        self.assertEqual(container["command"], ["python", "-m", "aeroforge_integration.worker"])

        rbac_docs = load_docs("rbac.yaml")
        roles = [doc for doc in rbac_docs if doc["kind"] == "Role"]
        bindings = [doc for doc in rbac_docs if doc["kind"] == "RoleBinding"]
        self.assertEqual(len(roles), 1)
        self.assertEqual(len(bindings), 1)
        role = roles[0]
        self.assertEqual(role["metadata"]["name"], "aeroforge-worker-solver-jobs")
        rule = role["rules"][0]
        self.assertEqual(rule["apiGroups"], ["batch"])
        self.assertEqual(rule["resources"], ["jobs"])
        self.assertTrue({"create", "delete", "get", "list", "watch"}.issubset(set(rule["verbs"])))
        binding = bindings[0]
        self.assertEqual(binding["subjects"][0], {
            "kind": "ServiceAccount",
            "name": "aeroforge-worker",
            "namespace": "aeroforge",
        })

        work = load_docs("work-volume.yaml")[0]
        self.assertEqual(work["kind"], "PersistentVolumeClaim")
        self.assertEqual(work["metadata"]["name"], "aeroforge-work")
        self.assertEqual(work["spec"]["accessModes"], ["ReadWriteMany"])

    def test_runner_image_includes_pipeline_entrypoint(self):
        dockerfile = (ROOT / "integration" / "container" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn(
            "COPY integration/run_wedge_pipeline.sh /opt/aeroforge/integration/run_wedge_pipeline.sh",
            dockerfile,
        )
        self.assertIn(
            "COPY scripts/build-su2-wedge.py /opt/aeroforge/scripts/build-su2-wedge.py",
            dockerfile,
        )

    def test_configmap_aligns_network_flag_with_solver_split(self):
        config = load_docs("configmap.yaml")[0]["data"]
        self.assertEqual(config["AEROFORGE_SOLVER_NETWORK_DISABLED"], "true")
        self.assertNotIn("AEROFORGE_WORKER_NETWORK_DISABLED", config)
        self.assertEqual(config["AEROFORGE_WORKER_WORK_ROOT"], "/work/jobs")
        self.assertEqual(config["AEROFORGE_SOLVER_WORK_PVC"], "aeroforge-work")
        self.assertEqual(config["AEROFORGE_SOLVER_WORK_MOUNT"], "/work")
        self.assertEqual(config["AEROFORGE_REPO_ROOT"], "/opt/aeroforge")
        self.assertEqual(config["AEROFORGE_KUBERNETES_NAMESPACE"], "aeroforge")
        self.assertEqual(config["SU2_BIN"], "/opt/su2/bin/SU2_CFD")

        service_accounts = by_name(load_docs("serviceaccount.yaml"))
        self.assertIs(service_accounts["aeroforge-api"]["automountServiceAccountToken"], False)
        self.assertIsNot(service_accounts["aeroforge-worker"].get("automountServiceAccountToken"), False)


if __name__ == "__main__":
    unittest.main()
