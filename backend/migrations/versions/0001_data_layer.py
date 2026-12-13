"""data layer: symbols, prices, update_runs

Revision ID: 0001
Revises:
Create Date: 2026-12-13
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "symbols",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(200)),
        sa.Column("industry", sa.String(100)),
        sa.Column("isin", sa.String(20)),
        sa.Column("kind", sa.String(10), nullable=False, server_default="equity"),
        sa.Column("universes", sa.String(200), nullable=False, server_default=""),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("first_date", sa.Date),
        sa.Column("last_date", sa.Date),
        sa.Column("last_error", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "prices",
        sa.Column(
            "symbol",
            sa.String(32),
            sa.ForeignKey("symbols.symbol", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("date", sa.Date, primary_key=True),
        sa.Column("open", sa.Float, nullable=False),
        sa.Column("high", sa.Float, nullable=False),
        sa.Column("low", sa.Float, nullable=False),
        sa.Column("close", sa.Float, nullable=False),
        sa.Column("adj_close", sa.Float, nullable=False),
        sa.Column("volume", sa.BigInteger, nullable=False),
    )
    op.create_index("ix_prices_date", "prices", ["date"])
    op.create_table(
        "update_runs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("universe", sa.String(32), nullable=False),
        sa.Column("symbols_total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("symbols_updated", sa.Integer, nullable=False, server_default="0"),
        sa.Column("symbols_resynced", sa.Integer, nullable=False, server_default="0"),
        sa.Column("symbols_failed", sa.Integer, nullable=False, server_default="0"),
        sa.Column("rows_written", sa.Integer, nullable=False, server_default="0"),
        sa.Column("errors", sa.Text),
    )


def downgrade() -> None:
    op.drop_table("update_runs")
    op.drop_index("ix_prices_date", table_name="prices")
    op.drop_table("prices")
    op.drop_table("symbols")
