"""Add traffic flow telemetry columns and calibrate PKJI 2023 camera thresholds.

Revision ID: 0005_add_traffic_flow_metrics
Revises: 0004_add_email_verification
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_add_traffic_flow_metrics"
down_revision: str | None = "0004_add_email_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CAMERA_URL_THRESHOLDS: dict[str, tuple[int, int, int]] = {
    "https://stream.palembang.go.id/cam8/index.m3u8": (120, 160, 200),
    "https://stream.palembang.go.id/cam3/index.m3u8": (114, 152, 190),
    "https://stream.palembang.go.id/cam4/index.m3u8": (126, 168, 210),
    "https://stream.palembang.go.id/cam9/index.m3u8": (108, 144, 180),
    "https://stream.palembang.go.id/cam5/index.m3u8": (114, 152, 190),
    "https://stream.palembang.go.id/cam21/index.m3u8": (114, 152, 190),
    "https://stream.palembang.go.id/cam13/index.m3u8": (114, 152, 190),
    "https://stream.palembang.go.id/cam14/index.m3u8": (108, 144, 180),
}


def upgrade() -> None:
    op.add_column("traffic_snapshots", sa.Column("sample_duration_seconds", sa.Float(), nullable=True))
    op.add_column("traffic_snapshots", sa.Column("avg_speed_px", sa.Float(), nullable=True))
    op.add_column("traffic_snapshots", sa.Column("avg_occupancy", sa.Float(), nullable=True))
    op.add_column("traffic_snapshots", sa.Column("stopped_ratio", sa.Float(), nullable=True))

    conn = op.get_bind()
    cameras = sa.table(
        "cameras",
        sa.column("id", sa.Integer()),
        sa.column("stream_url", sa.Text()),
        sa.column("low_threshold", sa.Integer()),
        sa.column("medium_threshold", sa.Integer()),
        sa.column("high_threshold", sa.Integer()),
    )

    rows = conn.execute(
        sa.select(cameras.c.id, cameras.c.stream_url, cameras.c.high_threshold).where(
            cameras.c.high_threshold <= 85
        )
    ).fetchall()
    for cam_id, stream_url, _high in rows:
        low, med, high = CAMERA_URL_THRESHOLDS.get(stream_url or "", (110, 150, 190))
        conn.execute(
            cameras.update()
            .where(cameras.c.id == cam_id)
            .values(low_threshold=low, medium_threshold=med, high_threshold=high)
        )


def downgrade() -> None:
    op.drop_column("traffic_snapshots", "stopped_ratio")
    op.drop_column("traffic_snapshots", "avg_occupancy")
    op.drop_column("traffic_snapshots", "avg_speed_px")
    op.drop_column("traffic_snapshots", "sample_duration_seconds")
