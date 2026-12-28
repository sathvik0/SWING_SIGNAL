"""F&O futures, delivery, ban list, corporate actions, board meetings, file log

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

COMPACT = {"sqlite_with_rowid": False}


def _key(name: str, type_: sa.types.TypeEngine) -> sa.Column:
    return sa.Column(name, type_, primary_key=True, nullable=False)


def upgrade() -> None:
    op.create_table(
        "fno_futures",
        _key("symbol", sa.String(32)), _key("date", sa.Date), _key("expiry", sa.Date),
        sa.Column("open", sa.Float), sa.Column("high", sa.Float), sa.Column("low", sa.Float),
        sa.Column("close", sa.Float, nullable=False), sa.Column("settle", sa.Float),
        sa.Column("contracts", sa.BigInteger), sa.Column("value", sa.Float),
        sa.Column("oi", sa.BigInteger, nullable=False), sa.Column("lot", sa.Integer),
        **COMPACT,
    )
    for t in ("fno_members", "fno_ban"):
        op.create_table(t, _key("date", sa.Date), _key("symbol", sa.String(32)), **COMPACT)
    op.create_table(
        "nse_cash",
        _key("symbol", sa.String(32)), _key("date", sa.Date),
        *[sa.Column(c, sa.Float, nullable=False) for c in ("open", "high", "low", "close")],
        sa.Column("prev_close", sa.Float), sa.Column("volume", sa.BigInteger, nullable=False),
        sa.Column("turnover", sa.Float),
        **COMPACT,
    )
    op.create_table(
        "nse_delivery",
        _key("symbol", sa.String(32)), _key("date", sa.Date),
        sa.Column("traded_qty", sa.BigInteger, nullable=False),
        sa.Column("deliv_qty", sa.BigInteger, nullable=False),
        **COMPACT,
    )
    op.create_table(
        "nse_actions",
        _key("symbol", sa.String(32)), _key("ex_date", sa.Date), _key("purpose", sa.String(200)),
        sa.Column("kind", sa.String(20), nullable=False), sa.Column("factor", sa.Float),
        **COMPACT,
    )
    op.create_table(
        "nse_meetings",
        _key("symbol", sa.String(32)), _key("meeting_date", sa.Date),
        sa.Column("announced", sa.Date, nullable=False),
        sa.Column("results", sa.Boolean, nullable=False), sa.Column("purpose", sa.String(300)),
        **COMPACT,
    )
    op.create_table(
        "symbol_changes",
        _key("old", sa.String(32)), _key("new", sa.String(32)), _key("date", sa.Date),
    )
    op.create_table(
        "nse_files",
        _key("source", sa.String(12)), _key("date", sa.Date),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("rows", sa.Integer, nullable=False),
        sa.Column("origin", sa.String(10), nullable=False), sa.Column("detail", sa.Text),
        sa.Column("fetched_at", sa.DateTime(timezone=True)),
        **COMPACT,
    )


def downgrade() -> None:
    for t in ("nse_files", "symbol_changes", "nse_meetings", "nse_actions", "nse_delivery",
              "nse_cash", "fno_ban", "fno_members", "fno_futures"):
        op.drop_table(t)
