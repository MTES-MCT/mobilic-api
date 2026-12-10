"""add_long_break_duration_double_crew

Revision ID: 75daeb71756c
Revises: c4e8a2f1d7b3
Create Date: 2026-12-03 11:27:43.344592

"""

from alembic import op
from sqlalchemy.orm import Session

from app.services.get_regulation_checks import (
    update_regulation_check_variables,
)

# revision identifiers, used by Alembic.
revision = "75daeb71756c"
down_revision = "c4e8a2f1d7b3"
branch_labels = None
depends_on = None


def upgrade():
    session = Session(bind=op.get_bind())
    update_regulation_check_variables(session)


def downgrade():
    # we don't maintain a history of regulation checks
    pass
