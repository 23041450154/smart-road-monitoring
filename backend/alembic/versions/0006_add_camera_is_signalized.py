"""Add is_signalized flag to cameras for signalized intersection queue-clear rules.

Revision ID: 0006_add_camera_is_signalized
Revises: 0005_add_traffic_flow_metrics
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_add_camera_is_signalized"
down_revision: str | None = "0005_add_traffic_flow_metrics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIGNALIZED_STREAM_URLS = (
    "https://stream.palembang.go.id/cam8/index.m3u8",
    "https://stream.palembang.go.id/cam3/index.m3u8",
    "https://stream.palembang.go.id/cam4/index.m3u8",
    "https://stream.palembang.go.id/cam5/index.m3u8",
    "https://stream.palembang.go.id/cam21/index.m3u8",
)


def upgrade() -> None:
    op.add_column(
        "cameras",
        sa.Column("is_signalized", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    conn = op.get_bind()
    cameras = sa.table(
        "cameras",
        sa.column("stream_url", sa.Text()),
        sa.column("is_signalized", sa.Boolean()),
    )
    conn.execute(
        cameras.update()
        .where(cameras.c.stream_url.in_(SIGNALIZED_STREAM_URLS))
        .values(is_signalized=True)
    )


def downgrade() -> None:
    op.drop_column("cameras", "is_signalized")
