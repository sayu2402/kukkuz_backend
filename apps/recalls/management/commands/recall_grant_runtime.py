from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql


class Command(BaseCommand):
    help = (
        "Grant a restricted login recall API access or synthetic notification delivery."
    )

    def add_arguments(self, parser):
        parser.add_argument("role")
        parser.add_argument("--notices", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        role = options["role"]
        principal = sql.Identifier(role)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                  AND NOT has_schema_privilege(oid,'public','CREATE')
                  AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
                FROM pg_roles WHERE rolname=%s
            """,
                [role],
            )
            if cursor.fetchone() != (True,):
                raise CommandError("Use a dedicated restricted runtime role.")
            cursor.execute(
                """
                SELECT EXISTS (
                  SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                  WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')
                    AND (%s OR starts_with(c.relname,'recalls_')) AND (
                         has_table_privilege(%s,c.oid,'DELETE,TRUNCATE,TRIGGER')
                         OR has_any_column_privilege(%s,c.oid,'INSERT,UPDATE')
                         OR (%s AND has_any_column_privilege(%s,c.oid,'SELECT')))
                ) OR EXISTS (
                  SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                  WHERE n.nspname='public' AND p.prorettype<>'trigger'::regtype
                    AND ((%s AND (p.prosecdef OR starts_with(p.proname,'recall_'))
                              AND p.oid <> 'public.recall_deliver_synthetic(integer)'::regprocedure)
                        OR (NOT %s AND p.oid='public.recall_deliver_synthetic(integer)'::regprocedure))
                    AND has_function_privilege(%s,p.oid,'EXECUTE')
                )
            """,
                [
                    options["notices"],
                    role,
                    role,
                    options["notices"],
                    role,
                    options["notices"],
                    options["notices"],
                    role,
                ],
            )
            if cursor.fetchone()[0]:
                raise CommandError("Existing privileges exceed recall authority.")
            if options["notices"]:
                cursor.execute(
                    sql.SQL(
                        "GRANT EXECUTE ON FUNCTION public.recall_deliver_synthetic(integer) TO {}"
                    ).format(principal)
                )
            else:
                cursor.execute(
                    sql.SQL(
                        "GRANT SELECT ON public.recalls_incident,public.recalls_event,public.recalls_rule,public.recalls_restriction,public.recalls_impact TO {}"
                    ).format(principal)
                )
                cursor.execute(
                    sql.SQL(
                        "GRANT EXECUTE ON FUNCTION public.recall_command(uuid,uuid,text,bigint,text,text,text,jsonb),public.recall_blocked(uuid,uuid,uuid) TO {}"
                    ).format(principal)
                )
