from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from apps.food_profiles.tests.helpers import approve_fixture
from apps.staff.tests.helpers import create_staff, session_for

from ..models import Product

BASE = "/api/v1/staff/catalog/"
PUBLIC = "/api/v1/catalog/"


def image_file(image_format="PNG", size=(8, 8), **options):
    output = BytesIO()
    with Image.new("RGB", size, (247, 11, 40)) as image:
        image.save(output, format=image_format, **options)
    return SimpleUploadedFile(f"synthetic.{image_format.lower()}", output.getvalue())


@override_settings(CATALOG_SYNTHETIC_PUBLICATION=True)
class CatalogTestCase(TestCase):
    def setUp(self):
        super().setUp()
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(CATALOG_MEDIA_ROOT=directory))
        self.owner = create_staff()
        self.client = APIClient(enforce_csrf_checks=True)
        self.session = session_for(self.owner, self.client)

    def write(
        self,
        path,
        body,
        status,
        *,
        method="post",
        client=None,
        csrf=True,
        multipart=False,
    ):
        client = self.client if client is None else client
        headers = {}
        if csrf:
            response = client.get("/api/v1/staff/csrf/")
            headers["HTTP_X_CSRFTOKEN"] = response.json()["data"]["csrf_token"]
        response = getattr(client, method)(
            BASE + path, body, format="multipart" if multipart else "json", **headers
        )
        return self.envelope(response, status)

    def envelope(self, response, status):
        self.assertEqual(response.status_code, status)
        data = response.json()
        self.assertEqual(
            set(data), {"status", "status_code", "message", "data", "errors"}
        )
        self.assertIs(data["status"], status < 300)
        self.assertEqual(data["status_code"], status)
        return data

    def revision(self, product):
        return {"expected_revision": Product.objects.get(pk=product["id"]).revision}

    def category(self, slug="synthetic"):
        return self.write(
            "categories/", {"slug": slug, "name": "Synthetic category"}, 201
        )["data"]

    def product(self, slug="synthetic-product", **values):
        data = {
            "name": "Synthetic plum",
            "description": "Synthetic kitchen sample",
            "source_reference": "test record",
            "slug": slug,
            **values,
        }
        return self.write("products/", data, 201)["data"]

    def variant(self, product, sku="SYNTHETIC-1", *, value="100", unit="g", status=201):
        body = {
            **self.revision(product),
            "sku": sku,
            "label": "Synthetic pack",
            "net_weight": {"value": value, "unit": unit},
            "packaging_type": "jar",
        }
        return self.write(f"products/{product['id']}/variants/", body, status)["data"]

    def image(self, product, *, file=None, status=201, **values):
        return self.write(
            f"products/{product['id']}/media/",
            {
                **self.revision(product),
                "file": image_file() if file is None else file,
                "alt_text": "Synthetic image",
                **values,
            },
            status,
            multipart=True,
        )["data"]

    def primary(self, product, entry):
        return self.write(
            f"products/{product['id']}/media/{entry['id']}/make-primary/",
            self.revision(product),
            200,
        )["data"]

    def draft_ready(self, slug="synthetic-product", category=None):
        category = self.category() if category is None else category
        product = self.product(slug, category_ids=[category["id"]])
        variant = self.variant(product, sku=slug.upper())
        image = self.primary(product, self.image(product))
        return product, variant, image

    def publish(self, product):
        binding = self.approve_food(product)
        for action in ("submit", "publish"):
            self.write(
                f"products/{product['id']}/{action}/",
                {**self.revision(product), **binding},
                200,
            )

    def approve_food(self, product):
        version = approve_fixture(Product.objects.get(pk=product["id"]), self.session)
        return {"food_profile_version_id": str(version.pk)}
