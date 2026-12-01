"""ext: client / internal visibility on assets

Every existing asset stays public, so live client reviews do not change. The
partial index serves the visibility filter, which looks up the internal assets
on every client-tier query.

Revision ID: e4h2c6d8f0a1
Revises: e3f9c1d5a7b2
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e4h2c6d8f0a1"
down_revision: Union[str, Sequence[str], None] = "e3f9c1d5a7b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "assets",
        sa.Column("visibility", sa.String(20), server_default="public", nullable=False),
    )
    op.create_check_constraint(
        "ck_assets_visibility", "assets", "visibility in ('public', 'internal')",
    )
    op.create_index(
        "ix_assets_internal", "assets", ["project_id", "folder_id"],
        postgresql_where=sa.text("visibility = 'internal'"),
    )


def downgrade() -> None:
    op.drop_index("ix_assets_internal", table_name="assets")
    op.drop_constraint("ck_assets_visibility", "assets", type_="check")
    op.drop_column("assets", "visibility")
