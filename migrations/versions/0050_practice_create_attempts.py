"""Register Practice creation attempts. Existing sessions stay authoritative."""
import os

import sqlalchemy as sa
from alembic import op

revision = "0050_practice_create_attempts"
down_revision = "0049_workspace_mail_attempts"
branch_labels = None
depends_on = None


def _guard():
    db = op.get_bind()
    if db.dialect.name == "sqlite" and os.environ.get("ASK4MO_DISPOSABLE_SQLITE_MIGRATION") != "1":
        raise RuntimeError("SQLite migration requires an isolated disposable database")
    if db.dialect.name == "sqlite" and not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    return db


def upgrade():
    _guard()
    op.create_table(
        "practice_create_attempts",
        sa.Column("attempt_id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("open_owner", sa.Integer),
        sa.Column("nonce_hash", sa.String(64), nullable=False),
        sa.Column("binding", sa.String(64)),
        sa.Column("origin", sa.String(12), nullable=False),
        sa.Column("opportunity_id", sa.Integer),
        sa.Column("session_id", sa.String(64)),
        sa.Column("report_id", sa.Integer),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "nonce_hash", name="uq_practice_admission"),
        sa.UniqueConstraint("open_owner", name="uq_practice_open"),
        sa.UniqueConstraint("session_id", name="uq_practice_runtime"),
        sa.CheckConstraint("open_owner IS NULL OR open_owner = user_id", name="ck_practice_owner"),
    )
    op.create_index("ix_practice_create_attempts_user_id", "practice_create_attempts", ["user_id"])


def downgrade():
    db = _guard()
    if db.execute(sa.text("SELECT 1 FROM practice_create_attempts LIMIT 1")).first():
        raise RuntimeError("Practice operation evidence must be preserved")
    op.drop_table("practice_create_attempts")
