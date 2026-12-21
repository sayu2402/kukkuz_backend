import re

from django.test import SimpleTestCase, override_settings
from django.urls import reverse

JSON_SCHEMA = "application/vnd.oai.openapi+json"


class SwaggerTests(SimpleTestCase):
    @override_settings(API_DOCS_ENABLED=True, DEBUG=False)
    def test_swagger_and_all_assets_are_local(self):
        response = self.client.get(reverse("swagger"))
        self.assertContains(response, "Kukkuz Food Product API")
        self.assertNotContains(response, "cdn.jsdelivr.net")
        assets = re.findall(
            r'["](/api-docs-assets/[^"]+)["]', response.content.decode()
        )
        self.assertEqual(len(set(assets)), 4)
        for asset in assets:
            with self.subTest(asset=asset):
                result = self.client.get(asset)
                self.assertEqual(result.status_code, 200)
                self.assertTrue(b"".join(result.streaming_content))
        script = self.client.get(reverse("swagger"), {"script": ""})
        self.assertContains(script, reverse("schema"))
        self.assertContains(script, '"persistAuthorization": false')
        self.assertContains(script, '"validatorUrl": null')
        self.assertIn("no-store", script.headers["Cache-Control"])

    @override_settings(API_DOCS_ENABLED=True)
    def test_schema_documents_all_implemented_operations(self):
        response = self.client.get(reverse("schema"), HTTP_ACCEPT=JSON_SCHEMA)
        self.assertEqual(response.status_code, 200)
        schema = response.json()
        self.assertEqual(schema["info"]["version"], "v1")
        operations = {
            (method, path.removeprefix("/api/v1/auth/").rstrip("/"))
            for path, methods in schema["paths"].items()
            if path.startswith("/api/v1/auth/")
            for method in methods
        }
        self.assertEqual(
            operations,
            {
                ("get", "csrf"),
                ("post", "register"),
                ("post", "verify-email"),
                ("post", "resend-verification"),
                ("post", "login"),
                ("post", "logout"),
                ("get", "me"),
                ("patch", "me"),
                ("post", "change-password"),
                ("post", "forgot-password"),
                ("post", "reset-password"),
                ("post", "sessions/revoke"),
            },
        )
        for path, methods in schema["paths"].items():
            for method, operation in methods.items():
                with self.subTest(path=path, method=method):
                    self.assertTrue(operation["summary"])
                    self.assertTrue(operation["description"])
                    self.assertTrue(operation["tags"])
        registration = schema["paths"]["/api/v1/auth/register/"]["post"]
        self.assertIn(
            "X-CSRFToken", {param["name"] for param in registration["parameters"]}
        )
        for code in ("202", "400"):
            self.assertIn(
                "examples",
                registration["responses"][code]["content"]["application/json"],
            )
        self.assertEqual(
            schema["paths"]["/api/v1/auth/me/"]["get"]["security"],
            [{"customerSession": []}],
        )
        self.assertNotIn("/api/v1/docs/", schema["paths"])

    @override_settings(API_DOCS_ENABLED=False)
    def test_production_policy_hides_ui_bootstrap_schema_and_assets(self):
        for url in (
            reverse("swagger"),
            reverse("swagger") + "?script=",
            reverse("schema"),
            reverse("swagger-asset", kwargs={"filename": "swagger-ui.css"}),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(b"status_code", response.content)
        self.assertEqual(
            self.client.get("/api/v1/health/live/").json(), {"status": "live"}
        )

    @override_settings(API_DOCS_ENABLED=True)
    def test_unrelated_static_files_are_not_served(self):
        response = self.client.get(
            reverse("swagger-asset", kwargs={"filename": "oauth2-redirect.html"})
        )
        self.assertEqual(response.status_code, 404)
