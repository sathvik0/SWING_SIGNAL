"""row level security, least-privilege grants, append-only audit log, system roles/permissions

Revision ID: 0002
Revises: 0001
"""

import uuid

from alembic import op

from app.core.config import get_settings
from app.modules.auth.permissions import SYSTEM_ROLES

# Frozen at the time of this migration. Never import the live list from app.models here: tables
# added by later migrations don't exist yet when this runs on a fresh database.
TENANT_TABLES = [
    "business_users", "business_locations", "business_configurations", "phone_numbers", "customers",
    "business_customers", "business_knowledge", "calls", "call_recordings", "call_transcripts",
    "call_summaries", "reservation_resources", "availability_slots", "reservations",
    "reservation_change_history", "idempotency_records", "notifications", "notification_deliveries",
    "follow_up_tasks", "usage_records",
]  # fmt: skip

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _role_exists_block(role: str, sql: str) -> str:
    return (
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN {sql} END IF; END $$;"
    )


def upgrade() -> None:
    s = get_settings()
    app_role, system_role = s.db_app_role, s.db_system_role

    op.execute("""
        CREATE OR REPLACE FUNCTION app_current_business() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.current_business_id', true), '')::uuid $$;
        CREATE OR REPLACE FUNCTION app_current_user() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT NULLIF(current_setting('app.current_user_id', true), '')::uuid $$;
    """)

    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        if table == "business_users":
            op.execute("""
                CREATE POLICY tenant_isolation ON business_users
                USING (business_id = app_current_business() OR user_id = app_current_user())
                WITH CHECK (business_id = app_current_business())
            """)
        else:
            op.execute(f"""
                CREATE POLICY tenant_isolation ON {table}
                USING (business_id = app_current_business())
                WITH CHECK (business_id = app_current_business())
            """)

    op.execute("ALTER TABLE businesses ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON businesses
        USING (id = app_current_business() OR EXISTS (
            SELECT 1 FROM business_users bu
            WHERE bu.business_id = businesses.id AND bu.user_id = app_current_user() AND bu.status = 'active'))
        WITH CHECK (id = app_current_business())
    """)

    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY user_visibility ON users FOR SELECT
        USING (id = app_current_user() OR EXISTS (
            SELECT 1 FROM business_users bu WHERE bu.user_id = users.id AND bu.business_id = app_current_business()))
    """)
    op.execute("CREATE POLICY user_insert ON users FOR INSERT WITH CHECK (true)")
    op.execute("CREATE POLICY user_update_self ON users FOR UPDATE USING (id = app_current_user())")

    op.execute("ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON audit_logs
        USING (business_id = app_current_business())
        WITH CHECK (business_id = app_current_business())
    """)

    grants = f"""
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {app_role};
        REVOKE UPDATE, DELETE ON audit_logs FROM {app_role};
        REVOKE INSERT, UPDATE, DELETE ON roles, permissions, role_permissions FROM {app_role};
        REVOKE ALL ON alembic_version FROM {app_role};
    """
    op.execute(_role_exists_block(app_role, grants))
    sys_grants = f"""
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {system_role};
        REVOKE UPDATE, DELETE ON audit_logs FROM {system_role};
        REVOKE ALL ON alembic_version FROM {system_role};
    """
    op.execute(_role_exists_block(system_role, sys_grants))

    # Seed system roles and permissions
    perm_ids: dict[str, uuid.UUID] = {}
    all_perms = sorted({p for perms in SYSTEM_ROLES.values() for p in perms})
    for code in all_perms:
        pid = uuid.uuid4()
        perm_ids[code] = pid
        op.execute(f"INSERT INTO permissions (id, code, description) VALUES ('{pid}', '{code}', '')")
    for role_name, perms in SYSTEM_ROLES.items():
        rid = uuid.uuid4()
        op.execute(
            f"INSERT INTO roles (id, business_id, name, description) VALUES ('{rid}', NULL, '{role_name}', '')"
        )
        for code in sorted(perms):
            op.execute(
                f"INSERT INTO role_permissions (role_id, permission_id) VALUES ('{rid}', '{perm_ids[code]}')"
            )


def downgrade() -> None:
    for table in [*TENANT_TABLES, "businesses", "audit_logs"]:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    for pol in ("user_visibility", "user_insert", "user_update_self"):
        op.execute(f"DROP POLICY IF EXISTS {pol} ON users")
    op.execute("ALTER TABLE users DISABLE ROW LEVEL SECURITY")
    op.execute(
        "DELETE FROM role_permissions; DELETE FROM roles WHERE business_id IS NULL; DELETE FROM permissions;"
    )
    op.execute("DROP FUNCTION IF EXISTS app_current_business(); DROP FUNCTION IF EXISTS app_current_user();")
