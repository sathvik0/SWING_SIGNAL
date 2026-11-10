"""default privileges for future tables; remove grants the API role never needs

Revision ID: 0003
Revises: 0002

0002 granted DML on the tables that existed at the time. Without default privileges, a table added
by a later migration would be unreadable by the API until someone remembered to grant it. This
migration makes grants automatic for new tables, and narrows two grants: the API role never creates
or deletes businesses or users (provisioning and sign-up run under the system role).
"""

from alembic import op

from app.core.config import get_settings

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _if_role(role: str, sql: str) -> str:
    return (
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN {sql} END IF; END $$;"
    )


def upgrade() -> None:
    s = get_settings()
    for role in (s.db_app_role, s.db_system_role):
        op.execute(
            _if_role(
                role,
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role};",
            )
        )
    op.execute(
        _if_role(
            s.db_app_role,
            f"REVOKE INSERT, DELETE ON businesses FROM {s.db_app_role}; "
            f"REVOKE INSERT, DELETE ON users FROM {s.db_app_role};",
        )
    )
    op.execute("DROP POLICY IF EXISTS user_insert ON users")


def downgrade() -> None:
    s = get_settings()
    op.execute("CREATE POLICY user_insert ON users FOR INSERT WITH CHECK (true)")
    op.execute(
        _if_role(
            s.db_app_role,
            f"GRANT INSERT, DELETE ON businesses TO {s.db_app_role}; GRANT INSERT, DELETE ON users TO {s.db_app_role};",
        )
    )
    for role in (s.db_app_role, s.db_system_role):
        op.execute(
            _if_role(
                role,
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {role};",
            )
        )
