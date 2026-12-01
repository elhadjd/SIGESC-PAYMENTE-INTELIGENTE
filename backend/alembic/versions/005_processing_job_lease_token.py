"""Sprint A2.5.2: lease_token fencing for ProcessingJob ownership

Revision ID: 005
Revises: 004
Create Date: 2026-12-01

Adds processing_jobs.lease_token (nullable String(36)).
Each successful claim writes a new UUID; renew / release / finalize CAS
must match the token so a previous owner cannot mutate the job after
another worker has claimed it.

Existing rows keep lease_token=NULL until the next claim. Downgrade drops
the column (non-destructive to job rows otherwise).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "005"
down_revision: str | None = "004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "processing_jobs",
        sa.Column("lease_token", sa.String(36), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("processing_jobs", "lease_token")
