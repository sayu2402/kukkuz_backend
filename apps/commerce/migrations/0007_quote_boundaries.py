from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("commerce", "0006_quotesnapshot_quoteline_fulfilmentcoverage_and_more"),
        ("recalls", "0002_posting"),
    ]

    operations = [
        migrations.RunSQL(
            Path(__file__)
            .with_name("quote_boundaries.sql")
            .read_text(encoding="utf-8"),
            """
            DROP TRIGGER commerce_quote_lines_reconcile ON public.commerce_quoteline;
            DROP TRIGGER commerce_quote_header_reconciles ON public.commerce_quotesnapshot;
            DROP FUNCTION public.commerce_validate_quote_totals();
            DROP TRIGGER commerce_quote_line_immutable ON public.commerce_quoteline;
            DROP TRIGGER commerce_quote_snapshot_immutable ON public.commerce_quotesnapshot;
            DROP FUNCTION public.commerce_purge_quotes();
            DROP FUNCTION public.inventory_quote_availability(uuid,timestamptz,jsonb);
            """,
        )
    ]
