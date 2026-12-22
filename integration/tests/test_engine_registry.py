"""Contract tests for the server-side engine registry."""
from __future__ import annotations

import unittest

from aeroforge_integration.engines import (
    CAD_ENGINE_SPEC,
    DEFAULT_ENGINE_REGISTRY,
    WEDGE_ENGINE_SPEC,
    WEDGE_REQUEST_SCHEMA,
    EngineRegistry,
    EngineResources,
    EngineSpec,
    UnknownEngineError,
    is_valid_engine_id,
    validate_wedge_request,
)


def validate_cad_request(request):
    if not isinstance(request, dict) or set(request) != {"part_id"}:
        raise ValueError("cad request fields do not match")
    part_id = request["part_id"]
    if not isinstance(part_id, str) or not 1 <= len(part_id) <= 64:
        raise ValueError("part_id must be a short string")
    return {"part_id": part_id}


def cad_spec() -> EngineSpec:
    return EngineSpec(
        engine_id="cad-step-v1",
        display_name="CAD STEP export",
        version="2.1.0",
        request_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["part_id"],
            "properties": {"part_id": {"type": "string", "minLength": 1, "maxLength": 64}},
        },
        request_validator=validate_cad_request,
        runner_entrypoint="example_cad.runner:run",
        runner_command=("python", "-m", "example_cad.runner"),
        image_ref="registry.test/aeroforge/cad@sha256:" + "b" * 64,
        resources=EngineResources(cpu_request="250m", memory_request="512Mi", cpu_limit="1", memory_limit="2Gi"),
        environment=(("CAD_EXPORT_MODE", "batch"),),
    )


class EngineRegistryTests(unittest.TestCase):
    def test_default_registry_exposes_wedge_and_cad_engines(self):
        self.assertEqual(DEFAULT_ENGINE_REGISTRY.list_ids(), ("su2-wedge", "cad-parametric"))
        spec = DEFAULT_ENGINE_REGISTRY.require("su2-wedge")
        self.assertIs(spec, WEDGE_ENGINE_SPEC)
        self.assertEqual(spec.version, "1")
        self.assertEqual(spec.request_schema, WEDGE_REQUEST_SCHEMA)
        self.assertEqual(spec.resources, EngineResources())
        self.assertIsNone(spec.image_ref)
        cad_spec = DEFAULT_ENGINE_REGISTRY.require("cad-parametric")
        self.assertIs(cad_spec, CAD_ENGINE_SPEC)
        self.assertEqual(cad_spec.version, "1")
        self.assertEqual(cad_spec.runner_entrypoint, "aeroforge_integration.cad_runner:run_cad_engine")
        self.assertEqual(cad_spec.runner_command, ("python", "-m", "aeroforge_integration.solver_runner"))
        self.assertEqual(cad_spec.resources, EngineResources())
        self.assertIsNone(cad_spec.image_ref)
        self.assertIsNone(DEFAULT_ENGINE_REGISTRY.get("browser-euler"))
        with self.assertRaises(UnknownEngineError):
            DEFAULT_ENGINE_REGISTRY.require("not-registered")

    def test_wedge_request_validator_matches_the_documented_schema(self):
        self.assertEqual(
            validate_wedge_request(
                {"kind": "wedge", "mach": 5, "theta_deg": 10, "target_mesh_size_m": 0.04}
            ),
            {"kind": "wedge", "mach": 5.0, "theta_deg": 10.0, "target_mesh_size_m": 0.04},
        )
        self.assertEqual(
            set(WEDGE_REQUEST_SCHEMA["required"]),
            {"kind", "mach", "theta_deg", "target_mesh_size_m"},
        )
        self.assertFalse(WEDGE_REQUEST_SCHEMA["additionalProperties"])
        invalid_requests = [
            ({"kind": "wedge", "mach": 5.5, "theta_deg": 10, "target_mesh_size_m": 0.04, "extra": 1}, "fields"),
            ({"kind": "other", "mach": 5.5, "theta_deg": 10, "target_mesh_size_m": 0.04}, "kind"),
            ({"kind": "wedge", "mach": 1.0, "theta_deg": 10, "target_mesh_size_m": 0.04}, "range"),
            ({"kind": "wedge", "mach": 5.5, "theta_deg": 0, "target_mesh_size_m": 0.04}, "range"),
            ({"kind": "wedge", "mach": 5.5, "theta_deg": 10, "target_mesh_size_m": 0.25 + 1e-6}, "range"),
            ({"kind": "wedge", "mach": True, "theta_deg": 10, "target_mesh_size_m": 0.04}, "finite"),
            ({"kind": "wedge", "mach": float("nan"), "theta_deg": 10, "target_mesh_size_m": 0.04}, "finite"),
            ("not-an-object", "object"),
        ]
        for request, expected in invalid_requests:
            with self.subTest(request=request):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_wedge_request(request)

    def test_custom_registry_supports_independent_engines_and_specs(self):
        spec = cad_spec()
        registry = EngineRegistry((WEDGE_ENGINE_SPEC, spec))
        self.assertEqual(set(registry.list_ids()), {"su2-wedge", "cad-step-v1"})
        self.assertIn("cad-step-v1", registry)
        self.assertEqual(spec.validate_request({"part_id": "wing-01"}), {"part_id": "wing-01"})
        self.assertEqual(spec.image_ref, "registry.test/aeroforge/cad@sha256:" + "b" * 64)
        self.assertEqual(spec.resources.cpu_request, "250m")
        self.assertEqual(spec.environment, (("CAD_EXPORT_MODE", "batch"),))
        with self.assertRaisesRegex(ValueError, "fields"):
            spec.validate_request({"part_id": "wing-01", "command": "rm -rf /"})
        with self.assertRaisesRegex(ValueError, "short string"):
            spec.validate_request({"part_id": ""})

    def test_registry_and_specs_fail_closed_on_unsafe_configuration(self):
        spec = cad_spec()
        with self.assertRaisesRegex(ValueError, "duplicate engine id"):
            EngineRegistry((spec, spec))
        with self.assertRaises(TypeError):
            EngineRegistry(("not-a-spec",))  # type: ignore[arg-type]
        self.assertFalse(is_valid_engine_id("Bad Engine"))
        self.assertFalse(is_valid_engine_id("ab"))
        self.assertFalse(is_valid_engine_id("../su2-wedge"))
        self.assertTrue(is_valid_engine_id("su2-wedge"))
        self.assertTrue(is_valid_engine_id("cad-step-v1"))

        for bad_resources in (
            {"cpu_request": "0"},
            {"cpu_request": "0.0"},
            {"cpu_request": "0m"},
            {"memory_request": "-1Gi"},
            {"memory_limit": "0.00Gi"},
            {"cpu_limit": "lots"},
        ):
            with self.subTest(bad_resources=bad_resources):
                with self.assertRaises(ValueError):
                    EngineResources(**bad_resources)
        replacements = [
            {"engine_id": "Bad Engine"},
            {"version": "bad version!"},
            {"request_schema": []},
            {"request_validator": "not-callable"},
            {"runner_entrypoint": "missing-colon"},
            {"runner_command": ()},
            {"runner_command": ("python", "bad\nargument")},
            {"image_ref": "registry.test/aeroforge/cad:latest"},
            {"resources": "not-resources"},
            {"environment": (("AEROFORGE_SOLVER_WORKDIR", "/tmp"),)},
            {"environment": (("AEROFORGE_ENGINE_TIMEOUT", "30"),)},
            {"environment": (("BAD-NAME", "x"),)},
            {"environment": (("CAD_MODE", "a"), ("CAD_MODE", "b"))},
        ]
        for change in replacements:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    EngineSpec(
                        **{
                            "engine_id": spec.engine_id,
                            "display_name": spec.display_name,
                            "version": spec.version,
                            "request_schema": spec.request_schema,
                            "request_validator": spec.request_validator,
                            "runner_entrypoint": spec.runner_entrypoint,
                            "runner_command": spec.runner_command,
                            "image_ref": spec.image_ref,
                            "resources": spec.resources,
                            "environment": spec.environment,
                            **change,
                        }
                    )


if __name__ == "__main__":
    unittest.main()
