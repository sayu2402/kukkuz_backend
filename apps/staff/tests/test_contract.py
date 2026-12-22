from .helpers import BASE, StaffAPITestCase


class StaffContractTests(StaffAPITestCase):
    def test_openapi_documents_staff_cookie_envelopes_and_pagination(self):
        contract = self.client.get(
            "/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json"
        ).json()
        paths = contract["paths"]
        self.assertEqual(paths[BASE + "me/"]["get"]["security"], [{"staffSession": []}])
        self.assertEqual(
            paths["/api/v1/auth/me/"]["get"]["security"], [{"customerSession": []}]
        )
        staff_operations = [
            (method, operation)
            for path, methods in paths.items()
            if path.startswith(BASE)
            and not path.startswith(
                (
                    f"{BASE}catalog/",
                    f"{BASE}inventory/",
                    f"{BASE}recalls/",
                    f"{BASE}commerce/",
                )
            )
            for method, operation in methods.items()
        ]
        self.assertEqual(len(staff_operations), 14)
        for method, operation in staff_operations:
            with self.subTest(operation=operation["operationId"]):
                self.assertEqual(operation["tags"], ["staff-access"])
                self.assertTrue(operation["summary"])
                self.assertTrue(operation["description"])
                if method in {"post", "patch"}:
                    self.assertIn(
                        "X-CSRFToken",
                        {parameter["name"] for parameter in operation["parameters"]},
                    )
        login = paths[BASE + "login/"]["post"]["responses"]
        self.assertNotIn("content", login["204"])
        self.assertIn("Retry-After", login["429"]["headers"])
        self.assertIn("Set-Cookie", login["204"]["headers"])
        ref = paths[BASE + "audit/"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        schema = contract["components"]["schemas"][ref.split("/")[-1]]
        self.assertEqual(
            set(schema["properties"]),
            {"status", "status_code", "message", "data", "errors"},
        )
        self.assertIn("results", schema["properties"]["data"]["properties"])
