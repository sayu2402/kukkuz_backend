from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql


class Command(BaseCommand):
    help = "Provision a restricted synthetic quote runtime or retention worker."

    def add_arguments(self, parser):
        parser.add_argument("role")
        parser.add_argument("--cleanup", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.CATALOG_SYNTHETIC_PUBLICATION:
            raise CommandError("Synthetic commerce is disabled.")
        name = options["role"]
        cleanup = options["cleanup"]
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
                            AND (%s OR c.relname LIKE 'inventory_%%' OR c.relname LIKE 'recalls_%%'
                                OR c.relname IN ('commerce_fulfilmentcoverage','commerce_quotesnapshot','commerce_quoteline'))
                            AND (
                                has_table_privilege(r.oid,c.oid,'UPDATE,DELETE,TRUNCATE,TRIGGER')
                                OR has_any_column_privilege(r.oid,c.oid,'UPDATE')
                                OR ((%s OR c.relname NOT IN ('commerce_quotesnapshot','commerce_quoteline'))
                                    AND has_any_column_privilege(r.oid,c.oid,'INSERT'))
                                OR (%s AND has_any_column_privilege(r.oid,c.oid,'SELECT'))
                            )
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                        WHERE n.nspname='public' AND p.prosecdef AND p.prorettype<>'trigger'::regtype
                            AND (%s OR p.proname LIKE 'inventory_%%' OR p.proname LIKE 'recall%%'
                                    OR p.proname LIKE 'commerce_%%')
                            AND p.proname <> CASE WHEN %s THEN 'commerce_purge_quotes'
                                                 ELSE 'inventory_quote_availability' END
                            AND has_function_privilege(r.oid,p.oid,'EXECUTE')
                    )
                FROM pg_roles r WHERE r.rolname=%s
                """,
                [cleanup, cleanup, cleanup, cleanup, cleanup, name],
            )
            if cursor.fetchone() != (True,):
                raise CommandError("Use a dedicated restricted quote database role.")
            role = sql.Identifier(name)
            if cleanup:
                cursor.execute(
                    sql.SQL(
                        "GRANT EXECUTE ON FUNCTION public.commerce_purge_quotes() TO {}"
                    ).format(role)
                )
                return
            for grant in (
                "GRANT EXECUTE ON FUNCTION public.inventory_quote_availability(uuid,timestamptz,jsonb) TO {}",
                "GRANT SELECT ON public.commerce_fulfilmentcoverage TO {}",
                "GRANT SELECT (id, active) ON public.inventory_location TO {}",
                "GRANT SELECT, INSERT ON public.commerce_quotesnapshot, public.commerce_quoteline TO {}",
                "GRANT USAGE ON SEQUENCE public.commerce_quoteline_id_seq TO {}",
            ):
                cursor.execute(sql.SQL(grant).format(role))
