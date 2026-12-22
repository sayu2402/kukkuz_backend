from pathlib import Path

from django.db import migrations

from apps.recalls.sql import SAFETY, inventory_hooks


class Migration(migrations.Migration):
    dependencies = [
        ("recalls", "0001_initial"),
        ("inventory", "0005_reservation_integrity"),
    ]
    operations = [
        migrations.RunSQL(
            SAFETY
            + inventory_hooks()
            + (Path(__file__).parent.parent / "commands.sql").read_text(
                encoding="utf-8"
            )
        )
    ]
