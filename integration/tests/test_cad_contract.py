"""Contract tests for the typed deterministic CAD request."""
from __future__ import annotations

import unittest

from aeroforge_integration.cad_contract import (
    CAD_REQUEST_SCHEMA,
    CAD_REQUEST_SCHEMA_ID,
    CAD_TEMPLATES,
    validate_cad_request,
)


class CadContractTests(unittest.TestCase):
    def test_schema_and_template_registry_are_fail_closed(self):
        self.assertEqual(CAD_TEMPLATES, ("wedge-2d", "mounting-bracket-3d"))
        self.assertEqual(CAD_REQUEST_SCHEMA["type"], "object")
        self.assertFalse(CAD_REQUEST_SCHEMA["additionalProperties"])
        self.assertEqual(set(CAD_REQUEST_SCHEMA["required"]), {"template", "parameters"})
        self.assertEqual(CAD_REQUEST_SCHEMA["properties"]["schema"]["const"], CAD_REQUEST_SCHEMA_ID)

    def test_wedge_request_normalises_numbers(self):
        self.assertEqual(
            validate_cad_request({"template": "wedge-2d", "parameters": {"theta_deg": 12}}),
            {
                "schema": CAD_REQUEST_SCHEMA_ID,
                "template": "wedge-2d",
                "units": "m",
                "parameters": {"theta_deg": 12.0},
            },
        )
        self.assertEqual(
            validate_cad_request(
                {
                    "schema": CAD_REQUEST_SCHEMA_ID,
                    "units": "m",
                    "template": "wedge-2d",
                    "parameters": {"theta_deg": 10.5},
                }
            )["parameters"]["theta_deg"],
            10.5,
        )

    def test_mounting_bracket_request_normalises_numbers(self):
        result = validate_cad_request(
            {
                "template": "mounting-bracket-3d",
                "parameters": {
                    "length_m": 0.12,
                    "width_m": 0.08,
                    "thickness_m": 0.006,
                    "hole_diameter_m": 0.008,
                    "hole_inset_m": 0.012,
                    "corner_radius_m": 0.004,
                },
            }
        )
        self.assertEqual(result["schema"], CAD_REQUEST_SCHEMA_ID)
        self.assertEqual(result["template"], "mounting-bracket-3d")
        self.assertEqual(result["units"], "m")
        self.assertTrue(all(isinstance(value, float) for value in result["parameters"].values()))
        self.assertEqual(
            result["parameters"],
            {
                "length_m": 0.12,
                "width_m": 0.08,
                "thickness_m": 0.006,
                "hole_diameter_m": 0.008,
                "hole_inset_m": 0.012,
                "corner_radius_m": 0.004,
            },
        )

    def test_mounting_bracket_accepts_zero_fillet_and_minimum_values(self):
        result = validate_cad_request(
            {
                "template": "mounting-bracket-3d",
                "parameters": {
                    "length_m": 0.02,
                    "width_m": 0.02,
                    "thickness_m": 0.002,
                    "hole_diameter_m": 0.001,
                    "hole_inset_m": 0.002,
                    "corner_radius_m": 0.0,
                },
            }
        )
        self.assertEqual(result["parameters"]["corner_radius_m"], 0.0)

    def test_rejects_malformed_or_unsafe_requests(self):
        bracket = {
            "length_m": 0.12,
            "width_m": 0.08,
            "thickness_m": 0.006,
            "hole_diameter_m": 0.008,
            "hole_inset_m": 0.012,
            "corner_radius_m": 0.004,
        }
        invalid = [
            ("not-an-object", "object"),
            ({"template": "wedge-2d"}, "missing"),
            ({"parameters": {"theta_deg": 10}}, "missing"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "extra": 1}, "unexpected"),
            ({"template": "unknown", "parameters": {}}, "unknown"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "schema": "bad"}, "schema"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10}, "units": "mm"}, "units"),
            ({"template": "wedge-2d", "parameters": "bad"}, "object"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 0}}, "range"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 25}}, "range"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": -1}}, "range"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": 10, "extra": 1}}, "fields"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": True}}, "finite"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": float("nan")}}, "finite"),
            ({"template": "wedge-2d", "parameters": {"theta_deg": float("inf")}}, "finite"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "length_m": 0.01}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "width_m": 2.01}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "thickness_m": 0.001}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "thickness_m": 0.201}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "corner_radius_m": 0.03}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_diameter_m": 0.0005}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_diameter_m": 0.03}}, "range"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_inset_m": 0.005}}, "derived"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_inset_m": 0.039}}, "derived"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "hole_inset_m": True}}, "finite"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "extra": 1}}, "fields"),
            ({"template": "mounting-bracket-3d", "parameters": {**bracket, "length_m": float("nan")}}, "finite"),
        ]
        for request, expected in invalid:
            with self.subTest(request=request):
                with self.assertRaisesRegex(ValueError, expected):
                    validate_cad_request(request)


if __name__ == "__main__":
    unittest.main()
