"""Explicit card order and a pocket layout for binders (#463)

Revision ID: 0052_add_binder_ordering
Revises: 0051_add_location_icon
Create Date: 2026-12-22

"""
import sqlalchemy as sa
from alembic import op

revision: str = "0052_add_binder_ordering"
down_revision: str | None = "0051_add_location_icon"


def upgrade():
    op.add_column("collection_card", sa.Column("position", sa.Integer(), nullable=True))
    op.add_column("binder", sa.Column("layout", sa.String(length=8), nullable=True))
    # Binders showed their cards in the order they were filed, which is the order of the rows'
    # ids. Number each binder's stacks that way so the order people see does not change.
    op.execute(
        """
        UPDATE collection_card AS cc
        SET position = numbered.position
        FROM (
            SELECT c.id,
                   ROW_NUMBER() OVER (PARTITION BY c.location ORDER BY c.id) AS position
            FROM collection_card AS c
            JOIN location AS l ON l.id = c.location AND l.type = 'binder'
        ) AS numbered
        WHERE cc.id = numbered.id
        """
    )


def downgrade():
    op.drop_column("binder", "layout")
    op.drop_column("collection_card", "position")
