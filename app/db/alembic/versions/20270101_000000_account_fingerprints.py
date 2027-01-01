"""Store fingerprint summaries without upstream response contents."""

import sqlalchemy as sa
from alembic import op

revision = "20270101_000000_account_fingerprints"
down_revision = "20261221_000000_merge_pool_share_and_main_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_fingerprints",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tested_at", sa.DateTime(), nullable=False),
        sa.Column("result", sa.Text(), nullable=False),
    )
    op.create_index("ix_fingerprint_history", "account_fingerprints", ["account_id", "tested_at"])


def downgrade() -> None:
    op.drop_table("account_fingerprints")
