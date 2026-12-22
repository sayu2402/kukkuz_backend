from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.test import override_settings
from django.utils import timezone

from apps.catalog.models import (
    Category,
    Product,
    ProductCategory,
    ProductMedia,
    ProductVariant,
)
from apps.catalog.services.publication import Action, transition
from apps.food_profiles.tests.helpers import approve_fixture
from apps.staff.tests.helpers import create_staff, session_for

from .. import models as m
from .. import services
from ..reservations import command

POLICY = "Synthetic storage policy"
BASE = "/api/v1/staff/inventory/reservations/"


class ReservationFixture:
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(
                CATALOG_SYNTHETIC_PUBLICATION=True,
                INVENTORY_RESERVATIONS_ENABLED=True,
                INVENTORY_CONSUMPTION_ENABLED=True,
                INVENTORY_LOCK_WAIT_MS=5000,
            )
        )
        self.owner = create_staff()
        self.session = session_for(self.owner)
        self.location = m.Location.objects.create(
            code="reservation-site",
            name="Synthetic site",
            timezone="UTC",
            storage_policy_reference=POLICY,
        )
        self.policy = m.ReservationPolicy.objects.create(
            location=self.location,
            storage_policy_reference=POLICY,
            valid_until=timezone.now() + timedelta(days=1),
            minimum_remaining_seconds=60,
            allow_reserve=True,
            allow_consume=True,
        )
        self.category = Category.objects.create(
            name="Synthetic category", slug="reservation-stock"
        )
        m.Reviewer.objects.create(
            staff=self.owner,
            synthetic=True,
            policy_reference=POLICY,
            qualification_reference="Synthetic test qualification",
            valid_until=self.policy.valid_until,
        )

    def product(self, slug="reservation-sku"):
        product = Product.objects.create(
            name="Synthetic product",
            description="Test quantity only",
            slug=slug,
            source_reference="Synthetic fixture",
        )
        ProductCategory.objects.create(product=product, category=self.category)
        variant = ProductVariant.objects.create(
            product=product,
            sku=slug.upper(),
            label="Synthetic jar",
            net_weight_value=100,
            net_weight_unit="g",
            packaging_type="jar",
        )
        ProductMedia.objects.create(
            product=product,
            storage_key=uuid4().hex + ".png",
            content_type="image/png",
            width=8,
            height=8,
            byte_size=100,
            alt_text="Synthetic image record",
            is_primary=True,
        )
        version = approve_fixture(product, self.session)
        for action in (Action.SUBMIT, Action.PUBLISH):
            product = transition(
                self.session,
                product.pk,
                action,
                product.revision,
                food_profile_version_id=version.pk,
            )
        return variant, version

    def stock(self, variant, version, *, units=5, cutoff=None, batch=None):
        if batch is None:
            code = uuid4().hex
            cutoff = cutoff or timezone.now() + timedelta(hours=4)
            batch = m.Batch.objects.create(
                variant=variant,
                label=version.labels.get(variant=variant),
                source_key="synthetic",
                original_lot_code=code,
                lot_key=code,
                synthetic=True,
                date_kind="use_by",
                marked_date=cutoff.date().isoformat(),
                expiry_at=cutoff,
                date_policy_reference=POLICY,
                provenance_reference="Synthetic fixture",
            )
        receipt = self.stock_action(
            batch,
            "receive",
            quantity=units,
            source_document="synthetic",
            source_line=uuid4().hex,
        ).receipt
        if batch.quarantined:
            self.stock_action(
                batch,
                "release_batch",
                evidence_reference="Synthetic review",
                policy_reference=POLICY,
            )
        balance = m.Balance.objects.get(receipt=receipt, location=self.location)
        self.stock_action(
            batch,
            "release_hold",
            receipt_id=receipt.pk,
            quantity=units,
            expected_balance_revision=balance.revision,
            evidence_reference="Synthetic release",
            policy_reference=POLICY,
        )
        balance.refresh_from_db()
        return batch, balance

    def stock_action(self, batch, action, *, session=None, **values):
        batch.refresh_from_db()
        return services.execute(
            session or self.session,
            action,
            uuid4().hex,
            dict(
                batch_id=batch.pk,
                location_id=self.location.pk,
                expected_revision=batch.revision,
                reason="Synthetic fixture",
                **values,
            ),
        )[0]

    def reserve(self, *items, session=None, key=None):
        return command(
            session or self.session,
            "reserve",
            key or uuid4().hex,
            {
                "location_id": self.location.pk,
                "reason": "Synthetic fixture",
                "lines": [
                    dict(variant_id=variant.pk, quantity=quantity)
                    for variant, quantity in items
                ],
            },
        )

    def action(self, action, res, *, session=None):
        return command(
            session or self.session,
            action,
            uuid4().hex,
            dict(expected_revision=res.revision, reason="Synthetic fixture"),
            res.pk,
        )

    def cleanup(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.inventory_cleanup_reservations(25, 5000)")
            return cursor.fetchone()[0]

    def elapsed(self, res):
        # A custodian-only fixture shortcut. Deadline race tests exercise the actual clock.
        m.Reservation.objects.filter(pk=res.pk).update(
            created_at=timezone.now() - timedelta(minutes=2),
            expires_at=timezone.now() - timedelta(seconds=1),
        )
