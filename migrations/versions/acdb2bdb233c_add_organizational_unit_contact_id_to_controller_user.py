"""add_organizational_unit_contact_id_to_controller_user

Revision ID: acdb2bdb233c
Revises: 384672f912e4
Create Date: 2026-12-07 10:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "acdb2bdb233c"
down_revision = "384672f912e4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "controller_user",
        sa.Column(
            "organizational_unit_contact_id", sa.Integer(), nullable=True
        ),
    )
    op.create_foreign_key(
        "controller_user_organizational_unit_contact_id_fkey",
        "controller_user",
        "organizational_unit_contact",
        ["organizational_unit_contact_id"],
        ["id"],
    )


def downgrade():
    op.drop_constraint(
        "controller_user_organizational_unit_contact_id_fkey",
        "controller_user",
        type_="foreignkey",
    )
    op.drop_column("controller_user", "organizational_unit_contact_id")
