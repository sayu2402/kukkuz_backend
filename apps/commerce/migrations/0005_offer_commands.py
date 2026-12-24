from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("commerce", "0004_offer_offerapproval_offerschedule_offerversion_and_more")
    ]

    operations = [
        migrations.RunSQL(
            Path(__file__).with_name("offer_commands.sql").read_text(encoding="utf-8"),
            """
            DROP FUNCTION public.commerce_offer_command(text,text,text,uuid,text,jsonb);
            DROP TRIGGER commerce_offer_version_sealed ON public.commerce_offerversion;
            DROP TRIGGER commerce_offer_approval_sealed ON public.commerce_offerapproval;
            DROP TRIGGER commerce_offer_scope_sealed ON public.commerce_promotionscope;
            """,
        )
    ]
