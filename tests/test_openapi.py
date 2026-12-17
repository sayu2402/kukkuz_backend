from django.test import SimpleTestCase


class PublicContractTests(SimpleTestCase):
    def test_schema_exposes_both_probes(self):
        response = self.client.get(
            "/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json"
        )
        self.assertEqual(response.status_code, 200)
        paths = response.json()["paths"]
        self.assertIn("/api/v1/health/live/", paths)
        self.assertIn("503", paths["/api/v1/health/ready/"]["get"]["responses"])

    def test_schema_models_customer_envelopes_and_bodyless_responses(self):
        response = self.client.get(
            "/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json"
        )
        contract = response.json()
        paths = contract["paths"]
        schemas = contract["components"]["schemas"]
        for name, payload in (
            ("CustomerCsrfResponse", "Csrf"),
            ("CustomerProfileResponse", "CustomerProfile"),
            ("CustomerRequestAccepted", None),
            ("ErrorEnvelope", None),
        ):
            with self.subTest(name=name):
                properties = schemas[name]["properties"]
                self.assertEqual(
                    set(schemas[name]["required"]),
                    {"status", "status_code", "message", "data", "errors"},
                )
                if payload:
                    self.assertEqual(
                        properties["data"]["$ref"], f"#/components/schemas/{payload}"
                    )
                else:
                    self.assertIs(properties["data"]["additionalProperties"], False)
        errors = schemas["ErrorEnvelope"]["properties"]["errors"]
        self.assertEqual(
            errors["additionalProperties"],
            {"type": "array", "items": {"type": "string"}},
        )
        auth = "/api/v1/auth/"
        for suffix in (
            "verify-email",
            "login",
            "logout",
            "change-password",
            "reset-password",
            "sessions/revoke",
        ):
            self.assertNotIn(
                "content", paths[f"{auth}{suffix}/"]["post"]["responses"]["204"]
            )
        login = paths[f"{auth}login/"]["post"]
        self.assertEqual(
            set(login["responses"]),
            {"204", "400", "403", "406", "415", "429", "500", "503"},
        )
        self.assertIn("Retry-After", login["responses"]["429"]["headers"])
        self.assertIn("Set-Cookie", login["responses"]["204"]["headers"])
        self.assertIn(
            "X-CSRFToken", {parameter["name"] for parameter in login["parameters"]}
        )
        profile = paths[f"{auth}me/"]["get"]
        self.assertEqual(profile["security"], [{"customerSession": []}])
        self.assertIn("Cache-Control", profile["responses"]["200"]["headers"])
