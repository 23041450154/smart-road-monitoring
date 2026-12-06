import argparse
import logging
import os
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models import Camera, TrafficSnapshot, VehicleEvent
from app.traffic.analytics import calculate_smp, classify_traffic, should_allow_gridlock_override
from vision.shared.stream_sources import StreamError, create_stream
from vision.traffic_worker.tracking import (
    CAMERA_EXCLUSION_ZONES,
    LineCrossingCounter,
    Track,
    TrafficFlowMeter,
    YoloByteTrackProcessor,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("traffic-worker")


def save_window(
    db: Session,
    camera: Camera,
    counts: Counter[str],
    events: list[tuple[Track, str]],
    sample_duration_seconds: float | None = None,
    avg_speed_px: float | None = None,
    avg_speed_kmh: float | None = None,
    avg_occupancy: float | None = None,
    stopped_ratio: float | None = None,
) -> None:
    total = sum(counts.values())
    now = datetime.now(timezone.utc)
    recent_snaps = list(
        db.scalars(
            select(TrafficSnapshot).where(
                TrafficSnapshot.camera_id == camera.id,
                TrafficSnapshot.timestamp >= now - timedelta(minutes=5),
            )
        )
    )
    m = sum(s.motorcycle_count for s in recent_snaps) + counts["motorcycle"]
    c = sum(s.car_count for s in recent_snaps) + counts["car"]
    b = sum(s.bus_count for s in recent_snaps) + counts["bus"]
    t = sum(s.truck_count for s in recent_snaps) + counts["truck"]

    has_durations = (
        sample_duration_seconds is not None and sample_duration_seconds > 0
    ) or any(
        s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
        for s in recent_snaps
    )
    if has_durations:
        curr_dur = (
            sample_duration_seconds
            if sample_duration_seconds is not None and sample_duration_seconds > 0
            else 60.0
        )
        observed_seconds = curr_dur + sum(
            s.sample_duration_seconds
            if s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
            else 60.0
            for s in recent_snaps
        )
        scale = 300.0 / max(15.0, observed_seconds)
    else:
        scale = 1.0

    effective_5min_smp = calculate_smp(m, c, b, t) * scale
    telemetry_windows: list[tuple[float, float | None, float | None]] = [
        (
            s.sample_duration_seconds
            if s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
            else 60.0,
            s.avg_speed_px,
            s.stopped_ratio,
        )
        for s in recent_snaps
        if s.avg_speed_px is not None or s.stopped_ratio is not None
    ]
    if avg_speed_px is not None or stopped_ratio is not None:
        curr_dur = (
            sample_duration_seconds
            if sample_duration_seconds is not None and sample_duration_seconds > 0
            else 60.0
        )
        telemetry_windows.append((curr_dur, avg_speed_px, stopped_ratio))
    allow_gridlock = should_allow_gridlock_override(
        bool(getattr(camera, "is_signalized", False)),
        telemetry_windows,
    )
    result = classify_traffic(
        effective_5min_smp,
        camera.low_threshold,
        camera.medium_threshold,
        camera.high_threshold,
        avg_speed_px=avg_speed_px,
        avg_occupancy=avg_occupancy,
        stopped_ratio=stopped_ratio,
        allow_gridlock_override=allow_gridlock,
    )
    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now,
            motorcycle_count=counts["motorcycle"],
            car_count=counts["car"],
            bus_count=counts["bus"],
            truck_count=counts["truck"],
            total_count=total,
            sample_duration_seconds=(
                round(sample_duration_seconds, 2) if sample_duration_seconds is not None else None
            ),
            avg_speed_px=avg_speed_px,
            avg_speed_kmh=avg_speed_kmh,
            avg_occupancy=avg_occupancy,
            stopped_ratio=stopped_ratio,
            congestion_score=result.score,
            traffic_status=result.status,
        )
    )
    for track, direction in events:
        db.add(
            VehicleEvent(
                camera_id=camera.id,
                tracker_id=track.tracker_id,
                vehicle_type=track.vehicle_type,
                direction=direction,
                first_seen=now,
                last_seen=now,
            )
        )
    db.commit()
    log.info(
        "[TRAFFIC] status=%s total=%d [DATABASE] snapshot_saved",
        result.status.value,
        total,
    )


def run(camera_id: int, show: bool = False, once: bool = False) -> None:
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            raise SystemExit(f"Camera {camera_id} not found")
        source_type = os.getenv("CAMERA_SOURCE", camera.stream_type)
        source_url = os.getenv("CAMERA_STREAM_URL", camera.stream_url or "")
        exclusion_zones = CAMERA_EXCLUSION_ZONES.get(camera_id, [])
        processor = YoloByteTrackProcessor(
            os.getenv("YOLO_MODEL", "yolo11s.pt"),
            float(os.getenv("YOLO_CONFIDENCE", "0.14")),
            os.getenv("YOLO_DEVICE", "cpu"),
            exclusion_zones=exclusion_zones,
            camera_id=camera_id,
        )
        counter = LineCrossingCounter(
            camera.counting_line or [[0.1, 0.55], [0.9, 0.55]]
        )
        flow_meter = TrafficFlowMeter()
        window_seconds = int(os.getenv("TRAFFIC_SNAPSHOT_SECONDS", "60"))
        backoff = max(1, int(os.getenv("CAMERA_RECONNECT_SECONDS", "2")))
        counts: Counter[str] = Counter()
        events: list[tuple[Track, str]] = []
        window_started = time.monotonic()
        while True:
            source = create_stream(source_type, source_url)
            try:
                source.open()
                backoff = max(1, int(os.getenv("CAMERA_RECONNECT_SECONDS", "2")))
                log.info("[CAMERA] started camera=%s", camera.name)
                while True:
                    ok, frame = source.read()
                    if not ok:
                        if once:
                            if counts or events:
                                avg_spd, avg_occ, stop_r = flow_meter.snapshot_and_reset()
                                save_window(
                                    db,
                                    camera,
                                    counts,
                                    events,
                                    sample_duration_seconds=max(1.0, time.monotonic() - window_started),
                                    avg_speed_px=avg_spd,
                                    avg_speed_kmh=flow_meter.last_avg_speed_kmh,
                                    avg_occupancy=avg_occ,
                                    stopped_ratio=stop_r,
                                )
                            log.info("[CAMERA] single pass complete; exiting (--once)")
                            return
                        raise StreamError("Stream ended or disconnected")
                    height, width = frame.shape[:2]
                    tracks = processor.process(frame)
                    flow_meter.update(tracks, width)
                    for track in tracks:
                        direction = counter.update(track, width, height)
                        if direction:
                            counts[track.vehicle_type] += 1
                            events.append((track, direction))
                    log.debug("[TRACKER] active_tracks=%d", len(tracks))
                    if time.monotonic() - window_started >= window_seconds:
                        avg_spd, avg_occ, stop_r = flow_meter.snapshot_and_reset()
                        save_window(
                            db,
                            camera,
                            counts,
                            events,
                            sample_duration_seconds=max(1.0, time.monotonic() - window_started),
                            avg_speed_px=avg_spd,
                            avg_speed_kmh=flow_meter.last_avg_speed_kmh,
                            avg_occupancy=avg_occ,
                            stopped_ratio=stop_r,
                        )
                        counts, events, window_started = Counter(), [], time.monotonic()
                    if show:
                        _draw(frame, tracks)
            except StreamError as exc:
                if once:
                    log.warning("[CAMERA] %s; exiting (--once)", exc)
                    return
                log.warning("[CAMERA] %s; reconnecting in %ds", exc, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
            finally:
                source.close()


def _draw(frame, tracks: list[Track]) -> None:
    import cv2

    for track in tracks:
        if getattr(track, "is_stationary", False):
            continue
        if not getattr(track, "has_moved", False):
            continue
        left, top, right, bottom = map(int, track.bounding_box)
        cv2.rectangle(frame, (left, top), (right, bottom), (48, 209, 88), 2)
        cv2.putText(
            frame,
            f"{track.vehicle_type.upper()} #{track.tracker_id.split('_')[-1]}",
            (left, max(20, top - 8)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (48, 209, 88),
            2,
        )
    cv2.imshow("Smart Road Monitoring - press q to close", frame)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        raise KeyboardInterrupt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Run authorized/local traffic video analytics"
    )
    parser.add_argument("--camera-id", type=int, default=1)
    parser.add_argument("--show", action="store_true")
    parser.add_argument(
        "--once", action="store_true", help="Process until stream ends once then exit"
    )
    args = parser.parse_args()
    run(args.camera_id, args.show, args.once)

