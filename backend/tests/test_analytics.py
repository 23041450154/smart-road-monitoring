from datetime import UTC, datetime, timedelta

import pytest

from app.models import Camera, TrafficSnapshot, TrafficStatus
from app.traffic.analytics import calculate_smp, calculate_trend, camera_metrics, classify_traffic


@pytest.mark.parametrize(
    ("volume", "expected"),
    [
        (0, TrafficStatus.LANCAR),
        (20, TrafficStatus.SEDANG),
        (45, TrafficStatus.PADAT),
        (75, TrafficStatus.MACET),
    ],
)
def test_camera_specific_classification(volume, expected):
    assert classify_traffic(volume, 20, 45, 75).status == expected


def test_invalid_thresholds_are_rejected():
    with pytest.raises(ValueError):
        classify_traffic(10, 30, 20, 50)


def test_trend():
    assert calculate_trend(30, 20) == "MENINGKAT"
    assert calculate_trend(10, 20) == "MENURUN"
    assert calculate_trend(21, 20) == "STABIL"


def test_rolling_windows(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Rolling test",
        road_name="Test road",
        latitude=-2.9,
        longitude=104.7,
        stream_type="local",
        low_threshold=20,
        medium_threshold=45,
        high_threshold=75,
    )
    db.add(camera)
    db.flush()
    for minutes, count in [(1, 10), (4, 8), (7, 20), (14, 5), (18, 99)]:
        db.add(
            TrafficSnapshot(
                camera_id=camera.id,
                timestamp=now - timedelta(minutes=minutes),
                motorcycle_count=count,
                car_count=0,
                bus_count=0,
                truck_count=0,
                total_count=count,
                congestion_score=0,
                traffic_status=TrafficStatus.LANCAR,
            )
        )
    db.commit()
    metrics = camera_metrics(db, camera, now)
    assert metrics.rolling_5_minute == 18
    assert metrics.vehicles_per_minute == 3.6
    assert metrics.total_count == 18
    assert (
        metrics.motorcycle_count + metrics.car_count + metrics.bus_count + metrics.truck_count
        == 18
    )
    assert metrics.rolling_15_minute == 43
    assert metrics.trend == "MENURUN"


def test_5_minute_accumulation_consistency(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Consistency test",
        road_name="Jl. Sudirman",
        latitude=-2.9,
        longitude=104.7,
        stream_type="local",
        low_threshold=20,
        medium_threshold=45,
        high_threshold=75,
    )
    db.add(camera)
    db.flush()
    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now - timedelta(minutes=2),
            motorcycle_count=26,
            car_count=18,
            bus_count=2,
            truck_count=4,
            total_count=50,
            congestion_score=0,
            traffic_status=TrafficStatus.SEDANG,
        )
    )
    db.commit()
    metrics = camera_metrics(db, camera, now)
    assert metrics.rolling_5_minute == 50
    assert metrics.vehicles_per_minute == 10.0
    assert metrics.total_count == 50
    assert (
        metrics.motorcycle_count + metrics.car_count + metrics.bus_count + metrics.truck_count
        == 50
    )


def test_calculate_smp_pkji_2023():
    # 40 motorcycles (10.0) + 20 cars (20.0) + 2 buses (2.6) + 3 trucks (3.9) = 36.5 SMP
    assert calculate_smp(40, 20, 2, 3) == 36.5


def test_smooth_high_flow_capped_below_macet():
    result = classify_traffic(
        240,
        120,
        160,
        200,
        avg_speed_px=75.0,
        avg_occupancy=4.0,
        stopped_ratio=0.05,
    )
    assert result.status == TrafficStatus.PADAT
    assert result.score <= 85.0


def test_standstill_gridlock_classified_as_macet():
    # Low crossing volume due to standstill, but high road occupancy and near-zero speed
    result = classify_traffic(
        10,
        120,
        160,
        200,
        avg_speed_px=8.0,
        avg_occupancy=10.0,
        stopped_ratio=0.80,
    )
    assert result.status == TrafficStatus.MACET
    assert result.score >= 88.0


def test_camera_metrics_emp_and_duration_normalization(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Macan Lindungan Test",
        road_name="Jl. Soekarno-Hatta",
        latitude=-2.97,
        longitude=104.73,
        stream_type="hls",
        low_threshold=126,
        medium_threshold=168,
        high_threshold=210,
    )
    db.add(camera)
    db.flush()

    # 50 motorcycles + 30 cars over a full 300s -> 12.5 + 30.0 = 42.5 SMP -> LANCAR
    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now - timedelta(minutes=1),
            motorcycle_count=50,
            car_count=30,
            bus_count=0,
            truck_count=0,
            total_count=80,
            sample_duration_seconds=300.0,
            avg_speed_px=70.0,
            avg_occupancy=3.5,
            stopped_ratio=0.04,
            congestion_score=20.2,
            traffic_status=TrafficStatus.LANCAR,
        )
    )
    db.commit()

    metrics_full = camera_metrics(db, camera, now)
    assert metrics_full.total_count == 80
    assert metrics_full.smp_5_minute == 42.5
    assert metrics_full.traffic_status == TrafficStatus.LANCAR

    # Partial 45s round-robin window should scale to 5-min equivalent (300 / 45 = 6.6667x)
    cam_rr = Camera(
        name="RR Partial Test",
        road_name="Jl. Sudirman",
        latitude=-2.98,
        longitude=104.75,
        stream_type="hls",
        low_threshold=120,
        medium_threshold=160,
        high_threshold=200,
    )
    db.add(cam_rr)
    db.flush()
    db.add(
        TrafficSnapshot(
            camera_id=cam_rr.id,
            timestamp=now - timedelta(seconds=30),
            motorcycle_count=6,
            car_count=6,
            bus_count=0,
            truck_count=0,
            total_count=12,
            sample_duration_seconds=45.0,
            avg_speed_px=65.0,
            avg_occupancy=2.0,
            stopped_ratio=0.0,
            congestion_score=25.0,
            traffic_status=TrafficStatus.LANCAR,
        )
    )
    db.commit()

    metrics_rr = camera_metrics(db, cam_rr, now)
    assert metrics_rr.rolling_5_minute == 80
    assert metrics_rr.smp_5_minute == 50.0
    assert metrics_rr.traffic_status == TrafficStatus.LANCAR


def test_signalized_single_red_light_stop_stays_lancar(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Signalized Red Light Test",
        road_name="Jl. Demang Lebar Daun",
        latitude=-2.97,
        longitude=104.74,
        stream_type="hls",
        is_signalized=True,
        low_threshold=114,
        medium_threshold=152,
        high_threshold=190,
    )
    db.add(camera)
    db.flush()

    # Single 45s red-light snapshot: high stopped occupancy, near-zero speed, low crossing volume
    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now - timedelta(seconds=20),
            motorcycle_count=2,
            car_count=2,
            bus_count=0,
            truck_count=0,
            total_count=4,
            sample_duration_seconds=45.0,
            avg_speed_px=5.0,
            avg_occupancy=10.0,
            stopped_ratio=0.85,
            congestion_score=8.8,
            traffic_status=TrafficStatus.LANCAR,
        )
    )
    db.commit()

    metrics = camera_metrics(db, camera, now)
    assert metrics.traffic_status == TrafficStatus.LANCAR


def test_signalized_queue_cleared_on_green_does_not_override_macet(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Signalized Green Clear Test",
        road_name="Jl. Sudirman",
        latitude=-2.98,
        longitude=104.75,
        stream_type="hls",
        is_signalized=True,
        low_threshold=120,
        medium_threshold=160,
        high_threshold=200,
    )
    db.add(camera)
    db.flush()

    # Window 1 (90s): stopped at red light
    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now - timedelta(seconds=120),
            motorcycle_count=4,
            car_count=3,
            bus_count=0,
            truck_count=0,
            total_count=7,
            sample_duration_seconds=90.0,
            avg_speed_px=6.0,
            avg_occupancy=11.0,
            stopped_ratio=0.85,
            congestion_score=10.0,
            traffic_status=TrafficStatus.LANCAR,
        )
    )
    # Window 2 (90s): green phase clears queue cleanly
    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now - timedelta(seconds=20),
            motorcycle_count=16,
            car_count=12,
            bus_count=0,
            truck_count=0,
            total_count=28,
            sample_duration_seconds=90.0,
            avg_speed_px=55.0,
            avg_occupancy=6.0,
            stopped_ratio=0.10,
            congestion_score=20.0,
            traffic_status=TrafficStatus.LANCAR,
        )
    )
    db.commit()

    metrics = camera_metrics(db, camera, now)
    assert metrics.traffic_status == TrafficStatus.LANCAR


def test_signalized_multi_cycle_persistent_jam_overrides_to_macet(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Signalized Residual Jam Test",
        road_name="Jl. Angkatan 45",
        latitude=-2.97,
        longitude=104.74,
        stream_type="hls",
        is_signalized=True,
        low_threshold=114,
        medium_threshold=152,
        high_threshold=190,
    )
    db.add(camera)
    db.flush()

    # 3 consecutive 60s windows (180s total > 120s): queue never clears across signal cycles
    for offset in (180, 120, 60):
        db.add(
            TrafficSnapshot(
                camera_id=camera.id,
                timestamp=now - timedelta(seconds=offset),
                motorcycle_count=2,
                car_count=2,
                bus_count=0,
                truck_count=0,
                total_count=4,
                sample_duration_seconds=60.0,
                avg_speed_px=8.0,
                avg_occupancy=10.0,
                stopped_ratio=0.80,
                congestion_score=90.0,
                traffic_status=TrafficStatus.MACET,
            )
        )
    db.commit()

    metrics = camera_metrics(db, camera, now)
    assert metrics.traffic_status == TrafficStatus.MACET
    assert metrics.congestion_score >= 88.0


def test_non_signalized_standstill_overrides_to_macet(db):
    now = datetime.now(UTC)
    camera = Camera(
        name="Non-Signalized Jam Test",
        road_name="Jl. Kolonel H. Burlian",
        latitude=-2.94,
        longitude=104.72,
        stream_type="hls",
        is_signalized=False,
        low_threshold=108,
        medium_threshold=144,
        high_threshold=180,
    )
    db.add(camera)
    db.flush()

    db.add(
        TrafficSnapshot(
            camera_id=camera.id,
            timestamp=now - timedelta(seconds=20),
            motorcycle_count=2,
            car_count=2,
            bus_count=0,
            truck_count=0,
            total_count=4,
            sample_duration_seconds=45.0,
            avg_speed_px=6.0,
            avg_occupancy=10.0,
            stopped_ratio=0.85,
            congestion_score=90.0,
            traffic_status=TrafficStatus.MACET,
        )
    )
    db.commit()

    metrics = camera_metrics(db, camera, now)
    assert metrics.traffic_status == TrafficStatus.MACET
