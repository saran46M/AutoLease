"""Add login lockout fields on users and idle-timeout timestamp on user_sessions.

Revision ID: 0003_auth_hardening
Revises: 0002_auth_and_ownership
Create Date: 2026-12-19

NOTE: Additive migration only. Preserves all existing users, documents,
extractions, pages, sessions, and risk reports without deleting data.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_auth_hardening"
down_revision: Union[str, None] = "0002_auth_and_ownership"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Additive brute-force protection columns on users
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column("failed_login_attempts", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_index("ix_users_locked_until", ["locked_until"], unique=False)
        batch_op.create_check_constraint(
            "ck_users_failed_login_attempts_non_negative",
            "failed_login_attempts >= 0",
        )

    # 2. Add nullable last_activity_at, backfill safely from created_at, then enforce NOT NULL
    with op.batch_alter_table("user_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True)
        )

    op.execute(
        sa.text(
            "UPDATE user_sessions SET last_activity_at = created_at WHERE last_activity_at IS NULL"
        )
    )

    with op.batch_alter_table("user_sessions") as batch_op:
        batch_op.alter_column(
            "last_activity_at",
            existing_type=sa.DateTime(timezone=True),
            nullable=False,
        )
        batch_op.create_index("ix_user_sessions_last_activity_at", ["last_activity_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("user_sessions") as batch_op:
        batch_op.drop_index("ix_user_sessions_last_activity_at")
        batch_op.drop_column("last_activity_at")

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint("ck_users_failed_login_attempts_non_negative", type_="check")
        batch_op.drop_index("ix_users_locked_until")
        batch_op.drop_column("locked_until")
        batch_op.drop_column("failed_login_attempts")
