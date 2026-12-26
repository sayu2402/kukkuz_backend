from datetime import datetime
from json import dumps
from uuid import UUID

from django.db import connection


def quote_availability(
    location_id: UUID,
    quantities: dict[UUID, int],
    at: datetime,
) -> datetime | None:
    """Return the limiting inventory deadline for a single location."""
    lines = [
        {"sku_id": str(sku), "quantity": quantity}
        for sku, quantity in quantities.items()
    ]
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.inventory_quote_availability(%s,%s,%s::jsonb)",
            [location_id, at, dumps(lines)],
        )
        return cursor.fetchone()[0]
