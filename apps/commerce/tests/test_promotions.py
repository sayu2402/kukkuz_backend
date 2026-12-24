from uuid import UUID

from django.test import SimpleTestCase
from drf_spectacular.generators import SchemaGenerator
from rest_framework.exceptions import ValidationError

from ..pricing_api import PreviewLine, PromotionTerms
from ..services.promotions import (
    Candidate,
    MerchandiseLine,
    calculate,
    normalize_quantities,
)


class PromotionArithmeticTests(SimpleTestCase):
    def line(self, index, amount):
        identifier = UUID(int=index)
        return MerchandiseLine(identifier, 1, identifier, amount)

    def candidate(
        self,
        fixed=None,
        points=None,
        cap=None,
        minimum=None,
        *,
        index=1,
        priority=0,
        skus=(1,),
    ):
        identifier = UUID(int=index)
        return Candidate(
            identifier,
            identifier,
            priority,
            fixed,
            points,
            cap,
            minimum,
            {
                UUID(int=sku): [{"kind": "sku", "id": str(UUID(int=sku))}]
                for sku in skus
            },
        )

    def test_approved_vectors(self):
        for prices, candidate, expected in (
            ([800, 1200], self.candidate(fixed=300, skus=(1, 2)), [120, 180]),
            ([105], self.candidate(points=1000), [11]),
            ([100, 100, 100], self.candidate(fixed=2, skus=(1, 2, 3)), [1, 1, 0]),
            ([300], self.candidate(fixed=500, cap=250), [250]),
        ):
            with self.subTest(expected=expected):
                result = calculate(
                    [self.line(i, price) for i, price in enumerate(prices, 1)],
                    [candidate],
                )
                self.assertEqual(
                    [int(line["discount_minor"]) for line in result["lines"]], expected
                )
                self.assertEqual(int(result["net_minor"]), sum(prices) - sum(expected))

    def test_realized_discount_priority_and_stable_id(self):
        line = self.line(1, 500)
        candidates = [
            self.candidate(fixed=400, cap=199, index=1, priority=10),
            self.candidate(fixed=200, index=2, priority=5),
            self.candidate(fixed=200, index=3, priority=5),
            self.candidate(fixed=200, index=4, priority=1),
            self.candidate(fixed=500, minimum=501, index=5),
        ]
        result = calculate([line], candidates)
        self.assertEqual(result["promotion"]["promotion_id"], UUID(int=2))
        self.assertEqual(result["discount_minor"], "200")

    def test_combines_duplicate_quantities_before_limits(self):
        sku = UUID(int=1)
        self.assertEqual(
            normalize_quantities([{"sku_id": sku, "quantity": 2}] * 2), {sku: 4}
        )
        with self.assertRaises(ValueError):
            normalize_quantities([{"sku_id": sku, "quantity": 600}] * 2)

    def test_integer_fields_reject_coercion(self):
        for value in (True, 1.0, "1"):
            with self.subTest(value=value):
                line = PreviewLine(data={"sku_id": str(UUID(int=1)), "quantity": value})
                self.assertFalse(line.is_valid())
                self.assertIn("quantity", line.errors)
                with self.assertRaises(ValidationError):
                    PromotionTerms().fields["basis_points"].run_validation(value)

    def test_calculator_rejects_noninteger_and_out_of_range_lines(self):
        sku = UUID(int=1)
        for quantity, price in ((1.0, 20), (1, 20.0), (True, 20), (0, 20), (1001, 20)):
            with (
                self.subTest(quantity=quantity, price=price),
                self.assertRaises(ValueError),
            ):
                calculate([MerchandiseLine(sku, quantity, sku, price)], [])
        with self.assertRaises(ValueError):
            calculate(
                [MerchandiseLine(UUID(int=i), 1000, sku, 20) for i in range(11)], []
            )

    def test_openapi_preserves_food_evidence_enum_name(self):
        components = SchemaGenerator().get_schema(public=True)["components"]["schemas"]
        self.assertEqual(
            components["Evidence"]["properties"]["kind"],
            {"$ref": "#/components/schemas/KindEnum"},
        )
        self.assertEqual(
            components["PromotionScopeKind"]["enum"],
            ["sku", "product", "category"],
        )
