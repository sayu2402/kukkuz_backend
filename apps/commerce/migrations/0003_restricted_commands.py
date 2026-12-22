from pathlib import Path

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commerce", "0002_guards")]

    operations = [
        migrations.RunSQL(
            Path(__file__)
            .with_name("synthetic_commands.sql")
            .read_text(encoding="utf-8"),
            """
            DROP FUNCTION public.commerce_synthetic_command(text,text,text,uuid,text,jsonb);
            DROP FUNCTION public.commerce_current_label(uuid,bigint,timestamptz);
            """,
        )
    ]
