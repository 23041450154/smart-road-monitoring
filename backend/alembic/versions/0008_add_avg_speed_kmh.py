"""Add avg_speed_kmh column to traffic_snapshots for calibrated vehicle speed telemetry.

Revision ID: 0008_add_avg_speed_kmh
Revises: 0007_add_comments
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_add_avg_speed_kmh"
down_revision: str | None = "0007_add_comments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("traffic_snapshots", sa.Column("avg_speed_kmh", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("traffic_snapshots", "avg_speed_kmh")
