"""Owner-approved brand names and end cards."""

import sqlalchemy as sa
from alembic import op

revision = "59c55ad7ee5c"
down_revision = "2a027fa06668"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "brand_changes",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "owner_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column("kind", sa.String(15), nullable=False),
        sa.Column("previous_id", sa.String(32)),
        sa.Column("name", sa.String(100)),
        sa.Column("storage_key", sa.String(500)),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_brand_active", "brand_changes", ["owner_id", "kind", "confirmed_at"]
    )


def downgrade():
    op.drop_table("brand_changes")
