from django.test import SimpleTestCase


class PublicContractTests(SimpleTestCase):
    def test_schema_exposes_both_probes(self):
        response = self.client.get("/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json")
        self.assertEqual(response.status_code, 200)
        paths = response.json()["paths"]
        self.assertIn("/api/v1/health/live/", paths)
        self.assertIn("503", paths["/api/v1/health/ready/"]["get"]["responses"])
