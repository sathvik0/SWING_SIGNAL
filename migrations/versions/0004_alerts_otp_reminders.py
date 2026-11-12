"""SMS verification codes, reservation reminders

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("reservations", sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_reservations_reminder_due",
        "reservations",
        ["starts_at"],
        postgresql_where=sa.text("status = 'confirmed' AND reminder_sent_at IS NULL"),
    )
    op.create_table(
        "verification_codes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "business_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("call_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("calls.id", ondelete="CASCADE")),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("phone_e164", sa.String(20), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_verification_codes_phone_created",
        "verification_codes",
        ["business_id", "phone_e164", "created_at"],
    )
    op.execute("ALTER TABLE verification_codes ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON verification_codes
        USING (business_id = app_current_business())
        WITH CHECK (business_id = app_current_business())
    """)


def downgrade() -> None:
    op.drop_table("verification_codes")
    op.drop_index("ix_reservations_reminder_due", table_name="reservations")
    op.drop_column("reservations", "reminder_sent_at")
