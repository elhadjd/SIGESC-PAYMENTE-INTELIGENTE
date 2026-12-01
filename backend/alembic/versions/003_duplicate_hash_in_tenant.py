"""Sprint A1.1: dedicated antifraud flag duplicate_hash_in_tenant

Revision ID: 003
Revises: 002
Create Date: 2026-12-01

Changes:
- ADD documents.duplicate_hash_in_tenant (BOOLEAN NOT NULL DEFAULT 0)
- Migrate legacy A1 marker from error_message ('hash_reused_in_tenant')
  into the new column and clear that marker from error_message when it was
  the sole operational message
- Does not edit migrations 001 or 002

Downgrade:
- Drops the column. The boolean signal is not written back into
  error_message (would re-mix antifraud with operational errors).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "003"
down_revision: str | None = "002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LEGACY_MARKER = "hash_reused_in_tenant"


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column(
            "duplicate_hash_in_tenant",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    conn = op.get_bind()
    # Promote legacy A1 intake marker into the dedicated column
    conn.execute(
        sa.text(
            """
            UPDATE documents
            SET duplicate_hash_in_tenant = 1
            WHERE error_message IS NOT NULL
              AND error_message LIKE :pattern
            """
        ),
        {"pattern": f"%{_LEGACY_MARKER}%"},
    )
    # Clear marker-only error_message rows (pure antifraud, not a real failure)
    conn.execute(
        sa.text(
            """
            UPDATE documents
            SET error_message = NULL
            WHERE error_message = :marker
            """
        ),
        {"marker": _LEGACY_MARKER},
    )


def downgrade() -> None:
    """
    Drop duplicate_hash_in_tenant.

    Limitation: antifraud flags are not restored into error_message on
    downgrade (that mixing was the A1.1 defect). After downgrade, workers
    relying only on the boolean must re-detect via SHA lookup.
    """
    op.drop_column("documents", "duplicate_hash_in_tenant")
