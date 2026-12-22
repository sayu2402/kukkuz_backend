from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql

TABLES = (
    "location",
    "locationgrant",
    "scope",
    "batch",
    "reviewer",
    "receipt",
    "operation",
    "balance",
    "movement",
    "posted",
    "reservation",
    "reservationline",
    "allocation",
    "eligibilitystop",
    "reservationpolicy",
)
INSERTABLE = ("location", "locationgrant", "scope", "batch", "receipt", "operation")
RUNTIME_FUNCTIONS = (
    "public.inventory_apply_posting(uuid)",
    "public.inventory_reservation_command(uuid,text,text,text,text,uuid,uuid,bigint,jsonb,integer)",
    "public.inventory_effective_reservations(timestamptz,uuid,uuid)",
)
CLEANUP_FUNCTION = "public.inventory_cleanup_reservations(integer,integer)"


def grant_inventory_runtime(cursor, role: str, *, cleanup: bool = False) -> None:
    cursor.execute(
        """
        SELECT NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb
               AND NOT r.rolreplication AND NOT r.rolbypassrls
               AND NOT has_schema_privilege(r.oid, 'public', 'CREATE')
               AND NOT EXISTS (
                   SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid AND m.set_option
               )
               AND NOT EXISTS (
                   SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                   WHERE n.nspname = 'public' AND starts_with(c.relname, 'inventory_')
                     AND pg_has_role(r.oid, c.relowner, 'MEMBER')
               )
               AND NOT EXISTS (
                   SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                   WHERE n.nspname = 'public' AND starts_with(p.proname, 'inventory_')
                     AND pg_has_role(r.oid, p.proowner, 'MEMBER')
               )
        FROM pg_roles r WHERE r.rolname = %s
    """,
        [role],
    )
    if cursor.fetchone() != (True,):
        raise CommandError(
            "Use a restricted runtime role with no ability to assume another role, "
            "inventory ownership, or public schema CREATE privilege."
        )
    principal = sql.Identifier(role)
    tables = sql.SQL(", ").join(
        sql.Identifier("public", f"inventory_{name}") for name in TABLES
    )
    cursor.execute(sql.SQL("REVOKE ALL ON TABLE {} FROM {}").format(tables, principal))
    cleanup_function = sql.SQL(CLEANUP_FUNCTION)
    commands = sql.SQL(", ").join(map(sql.SQL, RUNTIME_FUNCTIONS))
    if cleanup:
        cursor.execute(
            sql.SQL("REVOKE ALL ON FUNCTION {} FROM {}").format(commands, principal)
        )
        cursor.execute(
            sql.SQL("GRANT EXECUTE ON FUNCTION {} TO {}").format(
                cleanup_function, principal
            )
        )
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_roles r JOIN pg_auth_members m ON m.member = r.oid
                WHERE r.rolname = %s
            ) OR EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                    AND (has_any_column_privilege(%s, c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
                        OR has_table_privilege(%s, c.oid, 'DELETE, TRUNCATE, TRIGGER'))
            ) OR EXISTS (
                SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public' AND (starts_with(p.proname, 'inventory_') OR p.prosecdef)
                  AND p.prorettype <> 'trigger'::regtype AND p.oid <> %s::regprocedure
                  AND has_function_privilege(%s, p.oid, 'EXECUTE')
            )
            """,
            [role, role, role, CLEANUP_FUNCTION, role],
        )
        if cursor.fetchone()[0]:
            raise CommandError(
                "The cleanup role has permissions beyond reservation finalization."
            )
        return
    cursor.execute(
        sql.SQL("REVOKE ALL ON FUNCTION {} FROM {}").format(cleanup_function, principal)
    )
    readable = sql.SQL(", ").join(
        sql.Identifier("public", f"inventory_{name}")
        for name in TABLES
        if name not in {"reviewer", "reservationpolicy"}
    )
    cursor.execute(
        sql.SQL("GRANT SELECT ON TABLE {} TO {}").format(readable, principal)
    )
    inserts = sql.SQL(", ").join(
        sql.Identifier("public", f"inventory_{name}") for name in INSERTABLE
    )
    cursor.execute(sql.SQL("GRANT INSERT ON TABLE {} TO {}").format(inserts, principal))
    for table, permissions in (
        ("inventory_location", "UPDATE"),
        ("inventory_locationgrant", "DELETE"),
        ("inventory_scope", "UPDATE"),
        (
            "inventory_batch",
            "UPDATE (label_id, manufactured_on, packed_on, marked_date, date_kind, expiry_at, date_policy_reference, provenance_reference, revision)",
        ),
    ):
        cursor.execute(
            sql.SQL("GRANT {} ON TABLE {} TO {}").format(
                sql.SQL(permissions), sql.Identifier("public", table), principal
            )
        )
    cursor.execute(
        sql.SQL(
            "GRANT USAGE ON SEQUENCE public.inventory_scope_id_seq, public.inventory_locationgrant_id_seq TO {}"
        ).format(principal)
    )
    cursor.execute(
        sql.SQL("GRANT EXECUTE ON FUNCTION {} TO {}").format(commands, principal)
    )
    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM unnest(%s::text[]) name
            WHERE has_table_privilege(%s, 'public.inventory_' || name, 'TRUNCATE, TRIGGER')
        ) OR EXISTS (
            SELECT 1 FROM unnest(ARRAY['balance','movement','posted','reviewer','receipt','operation',
                'reservation','reservationline','allocation','eligibilitystop','reservationpolicy']) name
            WHERE has_table_privilege(%s, 'public.inventory_' || name, 'DELETE')
                OR has_any_column_privilege(%s, 'public.inventory_' || name, 'UPDATE')
                OR (name NOT IN ('receipt','operation') AND
                    has_any_column_privilege(%s, 'public.inventory_' || name, 'INSERT'))
        ) OR has_column_privilege(%s, 'public.inventory_batch', 'quarantined', 'UPDATE')
          OR has_any_column_privilege(%s, 'public.inventory_reviewer', 'SELECT')
          OR has_any_column_privilege(%s, 'public.inventory_reservationpolicy', 'SELECT')
          OR EXISTS (
              SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
              WHERE n.nspname = 'public' AND starts_with(p.proname, 'inventory_')
                AND p.prorettype <> 'trigger'::regtype AND p.oid <> ALL(%s::regprocedure[])
                AND has_function_privilege(%s, p.oid, 'EXECUTE')
          )
    """,
        [
            list(TABLES),
            role,
            role,
            role,
            role,
            role,
            role,
            role,
            list(RUNTIME_FUNCTIONS),
            role,
        ],
    )
    if cursor.fetchone()[0]:
        raise CommandError(
            "The runtime role still inherits unsafe inventory privileges."
        )


class Command(BaseCommand):
    help = "Provision inventory-only grants for an existing restricted PostgreSQL runtime role."

    def add_arguments(self, parser):
        parser.add_argument("role")
        parser.add_argument("--cleanup", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            grant_inventory_runtime(cursor, options["role"], cleanup=options["cleanup"])
        self.stdout.write("Inventory runtime grants verified.")
