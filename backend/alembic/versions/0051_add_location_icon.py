"""Add an optional icon to boxes, binders and decks (#462)

Revision ID: 0051_add_location_icon
Revises: 0050_add_combined_by_pref
Create Date: 2026-12-22

"""
import sqlalchemy as sa
from alembic import op

revision: str = "0051_add_location_icon"
down_revision: str | None = "0050_add_combined_by_pref"

_TABLES = ("box", "binder", "deck")


def upgrade():
    for table_name in _TABLES:
        op.add_column(table_name, sa.Column("icon", sa.String(length=48), nullable=True))


def downgrade():
    for table_name in _TABLES:
        op.drop_column(table_name, "icon")
