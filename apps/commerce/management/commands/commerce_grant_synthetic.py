from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql


class Command(BaseCommand):
    help = "Provision a dedicated development role for synthetic commerce commands."

    def add_arguments(self, parser):
        parser.add_argument("role")

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.CATALOG_SYNTHETIC_PUBLICATION:
            raise CommandError("Synthetic commerce is disabled.")
        role = options["role"]
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                            OR r.rolbypassrls OR r.rolreplication)
                    AND NOT has_schema_privilege(r.oid,'public','CREATE')
                    AND NOT has_database_privilege(r.oid,current_database(),'CREATE')
                    AND NOT EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member=r.oid)
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname='public' AND c.relkind IN ('r','p')
                        AND (
                            has_table_privilege(r.oid,c.oid,'DELETE,TRUNCATE,TRIGGER')
                            OR has_any_column_privilege(r.oid,c.oid,'INSERT,UPDATE')
                            OR (c.relname='staff_staffsession'
                                AND has_column_privilege(r.oid,c.oid,'digest','SELECT'))
                        )
                    )
                FROM pg_roles r WHERE r.rolname=%s
                """,
                [role],
            )
            if cursor.fetchone() != (True,):
                raise CommandError(
                    "Use a dedicated restricted synthetic commerce role."
                )
            cursor.execute(
                sql.SQL(
                    "GRANT EXECUTE ON FUNCTION public.commerce_synthetic_command("
                    "text,text,text,uuid,text,jsonb), public.commerce_offer_command(text,text,text,uuid,text,jsonb) TO {}"
                ).format(sql.Identifier(role))
            )
