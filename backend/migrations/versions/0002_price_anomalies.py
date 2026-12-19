"""price anomalies (auto-adjusted splits, unexplained jumps)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "price_anomalies",
        sa.Column(
            "symbol",
            sa.String(32),
            sa.ForeignKey("symbols.symbol", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("value", sa.Float, nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("price_anomalies")
