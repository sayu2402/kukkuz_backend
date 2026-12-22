from pathlib import Path

from django.db import migrations

SQL_DIRECTORY = Path(__file__).parent


class Migration(migrations.Migration):
    dependencies = [("inventory", "0003_reservations")]
    operations = [
        migrations.RunSQL(
            "\n".join(
                (SQL_DIRECTORY / name).read_text(encoding="utf-8")
                for name in (
                    "reservations.sql",
                    "reservation_commands.sql",
                    "stock_posting_v4b.sql",
                )
            ),
        )
    ]
