from django.test import SimpleTestCase, override_settings


@override_settings(API_DOCS_ENABLED=True)
class CatalogContractTests(SimpleTestCase):
    def test_catalog_contract_documents_binary_media_and_staff_security(self):
        response = self.client.get(
            "/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json"
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        paths = data["paths"]
        public = "/api/v1/catalog/"
        staff = "/api/v1/staff/catalog/"
        self.assertEqual(
            sum(
                len(ops)
                for path, ops in paths.items()
                if path.startswith(public) and not path.endswith("/food-information/")
            ),
            7,
        )
        self.assertEqual(
            sum(
                len(ops)
                for path, ops in paths.items()
                if path.startswith(staff) and "/food-profiles/" not in path
            ),
            27,
        )
        upload = paths[staff + "products/{product_id}/media/"]["post"]
        self.assertEqual(upload["security"], [{"staffSession": []}])
        self.assertIn("X-CSRFToken", {p["name"] for p in upload["parameters"]})
        self.assertIn("multipart/form-data", upload["requestBody"]["content"])
        body = upload["requestBody"]["content"]["multipart/form-data"]["schema"]
        upload_fields = data["components"]["schemas"][body["$ref"].split("/")[-1]][
            "properties"
        ]
        self.assertEqual(upload_fields["file"]["format"], "binary")
        image = paths[public + "products/{slug}/media/{media_id}/content/"]["get"]
        self.assertEqual(
            set(image["responses"]["200"]["content"]),
            {"image/jpeg", "image/png", "image/webp"},
        )
        self.assertEqual(paths[public + "products/"]["get"].get("security", []), [])
