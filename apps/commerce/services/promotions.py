from dataclasses import dataclass
from uuid import UUID

UNIT_PRICE_MAX = 10**9
TOTAL_MAX = 10**13
MAX_SKUS = 100
MAX_UNITS_PER_SKU = 1000
MAX_UNITS = 10000
POLICY_VERSION = "inr-merchandise-v1"


@dataclass(frozen=True)
class MerchandiseLine:
    sku_id: UUID
    quantity: int
    price_version_id: UUID
    unit_price: int

    @property
    def subtotal(self) -> int:
        return self.unit_price * self.quantity


@dataclass(frozen=True)
class Candidate:
    promotion_id: UUID
    version_id: UUID
    priority: int
    fixed: int | None
    basis_points: int | None
    cap: int | None
    minimum: int | None
    matches: dict[UUID, list[dict[str, str]]]


def normalize_quantities(lines: list[dict]) -> dict[UUID, int]:
    if not 1 <= len(lines) <= MAX_SKUS:
        raise ValueError("Supply between 1 and 100 input lines.")
    quantities: dict[UUID, int] = {}
    for line in lines:
        sku = line["sku_id"]
        quantity = line["quantity"]
        if type(quantity) is not int or not 1 <= quantity <= MAX_UNITS_PER_SKU:
            raise ValueError("Quantity must be an integer from 1 to 1000.")
        quantities[sku] = quantities.get(sku, 0) + quantity
    if (
        max(quantities.values()) > MAX_UNITS_PER_SKU
        or sum(quantities.values()) > MAX_UNITS
    ):
        raise ValueError("Combined SKU or total quantity exceeds the limit.")
    return quantities


def calculate(lines: list[MerchandiseLine], candidates: list[Candidate]) -> dict:
    if (
        not 1 <= len(lines) <= MAX_SKUS
        or any(
            type(line.quantity) is not int
            or not 1 <= line.quantity <= MAX_UNITS_PER_SKU
            or type(line.unit_price) is not int
            or not 1 <= line.unit_price <= UNIT_PRICE_MAX
            for line in lines
        )
        or sum(line.quantity for line in lines) > MAX_UNITS
    ):
        raise ValueError("Invalid merchandise inputs.")
    amounts = {line.sku_id: line.subtotal for line in lines}
    subtotal = sum(amounts.values())
    if len(amounts) != len(lines) or subtotal > TOTAL_MAX:
        raise ValueError("Invalid merchandise amounts.")

    discounts = dict.fromkeys(amounts, 0)
    selected = None
    winner = min(
        (
            (-amount, -candidate.priority, candidate.promotion_id, candidate, eligible)
            for candidate in candidates
            if (eligible := sum(amounts[sku] for sku in candidate.matches))
            and eligible >= (candidate.minimum or 0)
            and (
                amount := min(
                    eligible,
                    candidate.cap if candidate.cap is not None else eligible,
                    (
                        candidate.fixed
                        if candidate.fixed is not None
                        else (eligible * candidate.basis_points + 5000) // 10000
                    ),
                )
            )
        ),
        key=lambda item: item[:3],
        default=None,
    )
    if winner:
        negative, _, _, candidate, eligible = winner
        amount = -negative
        remainders = []
        for sku in candidate.matches:
            discounts[sku], remainder = divmod(amount * amounts[sku], eligible)
            remainders.append((-remainder, sku))
        for _, sku in sorted(remainders)[: amount - sum(discounts.values())]:
            discounts[sku] += 1
        selected = {
            "promotion_id": candidate.promotion_id,
            "version_id": candidate.version_id,
            "matches": candidate.matches,
        }

    total_discount = sum(discounts.values())
    return {
        "subtotal_minor": str(subtotal),
        "discount_minor": str(total_discount),
        "net_minor": str(subtotal - total_discount),
        "promotion": selected,
        "lines": [
            {
                "sku_id": line.sku_id,
                "quantity": line.quantity,
                "price_version_id": line.price_version_id,
                "unit_price_minor": str(line.unit_price),
                "subtotal_minor": str(amounts[line.sku_id]),
                "discount_minor": str(discounts[line.sku_id]),
                "net_minor": str(amounts[line.sku_id] - discounts[line.sku_id]),
            }
            for line in sorted(lines, key=lambda line: line.sku_id)
        ],
    }
