from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.accounts.services.identity import SESSION_GENERATION_KEY
from apps.food_profiles.tests.helpers import approve_fixture
from apps.staff.models import StaffIdentity
from apps.staff.tests.helpers import create_staff, session_for

from ..models import Category, Product, ProductMedia, ProductVariant
from .helpers import BASE, PUBLIC, CatalogTestCase


class PermissionsTests(CatalogTestCase):
    def test_staff_role_matrix_and_audit_scope(self):
        product, _, _ = self.draft_ready()
        role = StaffIdentity.Role
        for code, may_read, may_edit, may_audit in [
            (role.OPERATOR, True, True, False),
            (role.MANAGER, True, False, False),
            (role.AUDITOR, False, False, True),
        ]:
            with self.subTest(role=code):
                staff = create_staff(code)
                browser = APIClient(enforce_csrf_checks=True)
                session_for(staff, browser)
                self.envelope(
                    browser.get(BASE + f"products/{product['id']}/"),
                    200 if may_read else 403,
                )
                self.write(
                    "categories/",
                    {"slug": f"synthetic-{code}", "name": "Synthetic fixture"},
                    201 if may_edit else 403,
                    client=browser,
                )
                self.write(
                    f"products/{product['id']}/publish/",
                    self.revision(product),
                    403,
                    client=browser,
                )
                self.envelope(browser.get(BASE + "audit/"), 200 if may_audit else 403)
        self.publish(product)
        feed = self.envelope(
            self.client.get(
                BASE + f"audit/?subject_id={product['id']}&action=product_publish"
            ),
            200,
        )["data"]
        self.assertEqual(feed["count"], 1)
        event = feed["results"][0]
        self.assertEqual(event["actor_id"], str(self.owner.pk))
        self.assertEqual(
            event["details"],
            {
                "previous": "in_review",
                "status": "published",
                "reason": "",
                "self_approved": True,
            },
        )

    def test_customer_cookie_does_not_authorize_staff_and_csrf_is_required(self):
        browser = APIClient(enforce_csrf_checks=True)
        user = User.objects.create_user(
            username="synthetic-customer",
            email="customer@example.invalid",
            email_verified_at=timezone.now(),
            password="Synthetic-Catalog24",
        )
        browser.force_login(user)
        session = browser.session
        session[SESSION_GENERATION_KEY] = user.session_generation
        session.save()
        self.assertIn(settings.SESSION_COOKIE_NAME, browser.cookies)
        self.assertEqual(browser.get("/api/v1/auth/me/").status_code, 200)
        self.envelope(browser.get(BASE + "categories/"), 403)
        self.write(
            "categories/", {"slug": "csrf", "name": "Missing CSRF"}, 403, csrf=False
        )


class BrowseTests(CatalogTestCase):
    def test_filter_matches_one_active_variant_and_hides_drafts(self):
        category = self.category("synthetic-plums")
        product, _, _ = self.draft_ready("sample-one", category)
        self.variant(product, "EXACT-KILO", value="1", unit="kg")
        self.publish(product)
        self.product(
            "sample-draft", name="Synthetic plum draft", category_ids=[category["id"]]
        )
        public = APIClient()
        for query, expected in [
            ({"q": "plum", "category": category["slug"]}, 1),
            ({"sku": "EXACT-KILO", "min_weight_g": "1000", "max_weight_g": "1000"}, 1),
            ({"sku": "EXACT-KILO", "max_weight_g": "100"}, 0),
            ({"q": "draft"}, 0),
        ]:
            with self.subTest(query=query):
                self.assertEqual(
                    self.envelope(public.get(PUBLIC + "products/", query), 200)["data"][
                        "count"
                    ],
                    expected,
                )
        self.envelope(
            public.get(PUBLIC + "products/?min_weight_g=100&max_weight_g=20"), 400
        )
        self.envelope(public.get(PUBLIC + "products/?ordering=relevance"), 400)

    def test_stable_pages_and_hidden_rows_do_not_affect_counts(self):
        category = self.category()
        now = timezone.now()
        products = [
            Product.objects.create(
                name="Synthetic",
                slug=f"synthetic-{i}",
                status=Product.State.PUBLISHED,
                published_at=now,
                first_published_at=now,
                published_by=self.owner,
            )
            for i in range(26)
        ]
        Category.objects.get(pk=category["id"]).products.add(*products)
        ProductVariant.objects.bulk_create(
            [
                ProductVariant(
                    product=product,
                    sku=f"SYNTH-{index}",
                    label="Fixture",
                    net_weight_value=100,
                    net_weight_unit="g",
                    packaging_type="jar",
                )
                for index, product in enumerate(products)
            ]
        )
        ProductMedia.objects.bulk_create(
            [
                ProductMedia(
                    product=product,
                    storage_key=f"images/{index:032x}.png",
                    content_type="image/png",
                    byte_size=120,
                    width=8,
                    height=8,
                    alt_text="Fixture",
                    is_primary=True,
                )
                for index, product in enumerate(products)
            ]
        )
        for product in products:
            version = approve_fixture(product, self.session)
            Product.objects.filter(pk=product.pk).update(food_profile_version=version)
        public = APIClient()
        first = self.envelope(public.get(PUBLIC + "products/?ordering=name"), 200)[
            "data"
        ]
        second = self.envelope(
            public.get(PUBLIC + "products/?ordering=name&page=2"), 200
        )["data"]
        self.assertEqual(first["count"], 26)
        self.assertEqual(len(first["results"]), 25)
        self.assertIsNotNone(first["next"])
        self.assertIsNotNone(second["previous"])
        self.assertEqual(
            [row["id"] for row in first["results"] + second["results"]],
            sorted(str(product.pk) for product in products),
        )
        self.envelope(public.get(PUBLIC + "products/?page=3"), 404)

    def test_audit_date_filter_has_bounded_range(self):
        now = timezone.now()
        args = {
            "since": (now - timedelta(days=91)).isoformat(),
            "until": now.isoformat(),
        }
        self.envelope(self.client.get(BASE + "audit/", args), 400)
