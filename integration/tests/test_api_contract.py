from pathlib import Path
import unittest

import yaml

from aeroforge_integration.production_api import PROJECT_HEADER, WedgeJobRequest

ROOT = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((ROOT / "openapi" / "aeroforge-v1.yaml").read_text(encoding="utf-8"))


class OpenApiContractTests(unittest.TestCase):
    def test_oidc_bearer_auth_header_is_documented(self):
        scheme = SPEC["components"]["securitySchemes"]["oidcBearer"]
        self.assertEqual(scheme["type"], "http")
        self.assertEqual(scheme["scheme"], "bearer")
        self.assertEqual(scheme["bearerFormat"], "JWT")
        description = scheme["description"]
        self.assertIn("Authorization: Bearer <token>", description)
        self.assertIn("project_ids", description)
        self.assertIn("exactly one project", description)
        self.assertIn({"oidcBearer": []}, SPEC["security"])
        unauthorized = SPEC["components"]["responses"]["Unauthorized"]
        self.assertIn("WWW-Authenticate", unauthorized["headers"])
        self.assertEqual(unauthorized["headers"]["WWW-Authenticate"]["schema"]["const"], "Bearer")

    def test_project_scope_header_is_required_on_all_job_operations(self):
        scope = SPEC["components"]["parameters"]["ProjectScope"]
        self.assertEqual(scope["name"], PROJECT_HEADER)
        self.assertEqual(scope["in"], "header")
        self.assertTrue(scope["required"])
        self.assertEqual(scope["schema"]["format"], "uuid")
        operations = {
            ("/v1/jobs", "post"),
            ("/v1/jobs/{jobId}", "get"),
            ("/v1/jobs/{jobId}/cancel", "post"),
            ("/v1/jobs/{jobId}/events", "get"),
            ("/v1/jobs/{jobId}/artifacts/{name}", "get"),
        }
        for path, method in operations:
            with self.subTest(path=path, method=method):
                operation = SPEC["paths"][path][method]
                refs = [param.get("$ref") for param in operation.get("parameters", [])]
                self.assertIn("#/components/parameters/ProjectScope", refs)
                self.assertIn("401", operation["responses"])

    def test_single_project_submit_rule_and_body_schema_match_runtime(self):
        submit = SPEC["paths"]["/v1/jobs"]["post"]
        submit_description = " ".join(submit["description"].split())
        self.assertIn("exactly one project", submit_description)
        self.assertIn(PROJECT_HEADER, submit_description)
        self.assertIn("403", submit["responses"])
        forbidden = SPEC["components"]["responses"]["Forbidden"]
        self.assertIn("exactly one project", " ".join(forbidden["description"].split()))
        wedge = SPEC["components"]["schemas"]["WedgeJob"]
        self.assertFalse(wedge["additionalProperties"])
        self.assertEqual(set(wedge["required"]), set(WedgeJobRequest.model_fields))
        self.assertEqual(wedge["properties"]["kind"]["const"], "wedge")


if __name__ == "__main__":
    unittest.main()
