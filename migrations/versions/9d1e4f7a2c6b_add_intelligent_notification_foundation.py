"""add opt-in intelligent notification foundation

Revision ID: 9d1e4f7a2c6b
Revises: c4e8a2f1d7b3
Create Date: 2026-11-29 00:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "9d1e4f7a2c6b"
down_revision = "c4e8a2f1d7b3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "intelligent_notification_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("creation_time", sa.DateTime(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("updated_by_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["company_id"], ["company.id"]),
        sa.ForeignKeyConstraint(["updated_by_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id"),
    )
    op.create_index(
        "ix_intelligent_notification_settings_company_id",
        "intelligent_notification_settings",
        ["company_id"],
    )

    op.create_table(
        "intelligent_notification_event",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("creation_time", sa.DateTime(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="scheduled",
        ),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("responded_at", sa.DateTime(), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["company_id"], ["company.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        "ix_intelligent_notification_event_company_id",
        "intelligent_notification_event",
        ["company_id"],
    )
    op.create_index(
        "ix_intelligent_notification_event_user_id",
        "intelligent_notification_event",
        ["user_id"],
    )


def downgrade():
    op.drop_index(
        "ix_intelligent_notification_event_user_id",
        table_name="intelligent_notification_event",
    )
    op.drop_index(
        "ix_intelligent_notification_event_company_id",
        table_name="intelligent_notification_event",
    )
    op.drop_table("intelligent_notification_event")
    op.drop_index(
        "ix_intelligent_notification_settings_company_id",
        table_name="intelligent_notification_settings",
    )
    op.drop_table("intelligent_notification_settings")
