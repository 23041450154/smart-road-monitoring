import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Camera, TrafficSnapshot, TrafficStatus
from app.schemas.api import (
    AreaHourlyInsight,
    CityHourlyInsightsResponse,
    HourlyProfileItem,
    HourlyProfileResponse,
    PeakAreaHighlight,
    TrafficCurrent,
    TrafficPredictionResponse,
)

WIB = ZoneInfo("Asia/Jakarta")

# PKJI 2023 (SE Dirjen Bina Marga No. 21/2023) passenger car equivalents (EMP/ekr)
EMP_WEIGHTS: dict[str, float] = {
    "motorcycle": 0.25,
    "car": 1.0,
    "bus": 1.3,
    "truck": 1.3,
}

STATUS_WEIGHT = {
    TrafficStatus.LANCAR: 0,
    TrafficStatus.SEDANG: 1,
    TrafficStatus.PADAT: 2,
    TrafficStatus.MACET: 3,
}


@dataclass(frozen=True)
class Classification:
    status: TrafficStatus
    score: float


def calculate_smp(
    motorcycle_count: int, car_count: int, bus_count: int, truck_count: int
) -> float:
    """Convert vehicle counts into Satuan Mobil Penumpang (SMP) using PKJI 2023 EMP weights."""
    return round(
        motorcycle_count * EMP_WEIGHTS["motorcycle"]
        + car_count * EMP_WEIGHTS["car"]
        + bus_count * EMP_WEIGHTS["bus"]
        + truck_count * EMP_WEIGHTS["truck"],
        2,
    )


def should_allow_gridlock_override(
    is_signalized: bool,
    telemetry_windows: list[tuple[float, float | None, float | None]],
) -> bool:
    """For signalized intersections (APILL), allow gridlock override only if queues persist across cycles (>120s)."""
    if not is_signalized:
        return True
    if not telemetry_windows:
        return False

    total_observed = sum(duration for duration, _, _ in telemetry_windows)
    if total_observed < 120.0 or len(telemetry_windows) < 2:
        return False

    queue_cleared = any(
        (spd is not None and spd >= 40.0) or (sr is not None and sr <= 0.25)
        for _, spd, sr in telemetry_windows
    )
    if queue_cleared:
        return False

    return all(
        (spd is None or spd <= 20.0) and (sr is None or sr >= 0.55)
        for _, spd, sr in telemetry_windows
    )


def classify_traffic(
    volume: float | int,
    low: int,
    medium: int,
    high: int,
    *,
    avg_speed_px: float | None = None,
    avg_occupancy: float | None = None,
    stopped_ratio: float | None = None,
    allow_gridlock_override: bool = True,
) -> Classification:
    """Classify traffic state from SMP volume (PM 96/2015 LOS) with speed/occupancy gating."""
    if not 0 <= low < medium < high:
        raise ValueError("Thresholds must satisfy 0 <= low < medium < high")
    if volume < low:
        status = TrafficStatus.LANCAR
    elif volume < medium:
        status = TrafficStatus.SEDANG
    elif volume < high:
        status = TrafficStatus.PADAT
    else:
        status = TrafficStatus.MACET
    score = round(min(100.0, (volume / high) * 100.0), 2)

    if avg_speed_px is None and avg_occupancy is None and stopped_ratio is None:
        return Classification(status=status, score=score)

    # Greenshields / HCM hybrid gating:
    # 1. Gridlock / severe jam override (handles standstill paradox where line-crossing flow drops)
    if allow_gridlock_override and avg_occupancy is not None and avg_occupancy >= 8.0 and (
        (avg_speed_px is not None and avg_speed_px <= 15.0)
        or (stopped_ratio is not None and stopped_ratio >= 0.65)
    ):
        status = TrafficStatus.MACET
        score = round(max(score, min(100.0, 88.0 + (avg_occupancy - 8.0) * 1.5)), 2)
    elif allow_gridlock_override and avg_occupancy is not None and avg_occupancy >= 5.0 and (
        (avg_speed_px is not None and avg_speed_px <= 24.0)
        or (stopped_ratio is not None and stopped_ratio >= 0.40)
    ):
        if STATUS_WEIGHT[status] < STATUS_WEIGHT[TrafficStatus.PADAT]:
            status = TrafficStatus.PADAT
        score = round(max(score, 72.0), 2)
    # 2. Smooth free-flow cap (prevents high-throughput smooth traffic from reading as MACET)
    elif avg_speed_px is not None and avg_speed_px >= 45.0 and (
        stopped_ratio is None or stopped_ratio < 0.20
    ):
        if status == TrafficStatus.MACET:
            status = TrafficStatus.PADAT
            score = round(min(score, 85.0), 2)
        if (
            status == TrafficStatus.PADAT
            and avg_speed_px >= 65.0
            and (stopped_ratio is None or stopped_ratio < 0.15)
            and avg_occupancy is not None
            and avg_occupancy < 6.0
            and volume < high
        ):
            status = TrafficStatus.SEDANG
            score = round(min(score, 72.0), 2)

    return Classification(status=status, score=score)


def calculate_trend(current: int, previous: int, tolerance: float = 0.1) -> str:
    if previous == 0:
        return "MENINGKAT" if current > 0 else "STABIL"
    change = (current - previous) / previous
    if change >= tolerance:
        return "MENINGKAT"
    if change <= -tolerance:
        return "MENURUN"
    return "STABIL"


def camera_metrics(db: Session, camera: Camera, now: datetime | None = None) -> TrafficCurrent:
    eval_now = now or datetime.now(UTC)
    snapshots = list(
        db.scalars(
            select(TrafficSnapshot)
            .where(
                TrafficSnapshot.camera_id == camera.id,
                TrafficSnapshot.timestamp >= eval_now - timedelta(minutes=25),
            )
            .order_by(TrafficSnapshot.timestamp.desc())
        )
    )
    if not snapshots:
        latest_snap = db.scalar(
            select(TrafficSnapshot)
            .where(TrafficSnapshot.camera_id == camera.id)
            .order_by(TrafficSnapshot.timestamp.desc())
            .limit(1)
        )
        if latest_snap is not None:
            anchor_now = _aware(latest_snap.timestamp)
            snapshots = list(
                db.scalars(
                    select(TrafficSnapshot)
                    .where(
                        TrafficSnapshot.camera_id == camera.id,
                        TrafficSnapshot.timestamp >= anchor_now - timedelta(minutes=25),
                    )
                    .order_by(TrafficSnapshot.timestamp.desc())
                )
            )
        else:
            anchor_now = eval_now
    else:
        latest_ts = _aware(snapshots[0].timestamp)
        # If latest snapshot is older than 5 minutes and now was not explicitly passed,
        # anchor to the latest recorded activity so traffic volume doesn't drop to zero.
        if now is None and (eval_now - latest_ts) > timedelta(minutes=5):
            anchor_now = latest_ts
        else:
            anchor_now = eval_now

    recent_5 = [s for s in snapshots if anchor_now - timedelta(minutes=5) <= _aware(s.timestamp) <= anchor_now]
    recent_15 = [s for s in snapshots if anchor_now - timedelta(minutes=15) <= _aware(s.timestamp) <= anchor_now]
    previous_5 = [
        s
        for s in snapshots
        if anchor_now - timedelta(minutes=10) <= _aware(s.timestamp) < anchor_now - timedelta(minutes=5)
    ]

    raw_total_5 = sum(s.total_count for s in recent_5)
    total_15 = sum(s.total_count for s in recent_15)

    # Ensure vehicle category breakdown matches raw_total_5
    m_count = sum(s.motorcycle_count for s in recent_5)
    c_count = sum(s.car_count for s in recent_5)
    b_count = sum(s.bus_count for s in recent_5)
    t_count = sum(s.truck_count for s in recent_5)
    category_sum = m_count + c_count + b_count + t_count

    if category_sum != raw_total_5 and category_sum > 0:
        m_count = int(round(raw_total_5 * m_count / category_sum))
        c_count = int(round(raw_total_5 * c_count / category_sum))
        b_count = int(round(raw_total_5 * b_count / category_sum))
        t_count = max(0, raw_total_5 - (m_count + c_count + b_count))
    elif raw_total_5 > 0 and category_sum == 0:
        m_count = int(round(raw_total_5 * 0.50))
        c_count = int(round(raw_total_5 * 0.35))
        b_count = int(round(raw_total_5 * 0.05))
        t_count = max(0, raw_total_5 - (m_count + c_count + b_count))

    has_durations = any(
        s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
        for s in recent_5
    )
    if has_durations:
        observed_seconds = sum(
            s.sample_duration_seconds
            for s in recent_5
            if s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
        ) + sum(
            60.0
            for s in recent_5
            if s.sample_duration_seconds is None or s.sample_duration_seconds <= 0
        )
        scale = 300.0 / max(15.0, observed_seconds)
        m_count = int(round(m_count * scale))
        c_count = int(round(c_count * scale))
        b_count = int(round(b_count * scale))
        t_count = int(round(t_count * scale))
        total_5 = m_count + c_count + b_count + t_count
    else:
        total_5 = raw_total_5

    # Standardize rate: vehicles per minute is exactly the 5-minute rolling accumulation divided by 5.0
    vehicles_per_minute = round(total_5 / 5.0, 1) if total_5 > 0 else 0.0

    avg_speed_px = _weighted_avg_metric(recent_5, "avg_speed_px")
    avg_speed_kmh = _weighted_avg_metric(recent_5, "avg_speed_kmh")
    avg_occupancy = _weighted_avg_metric(recent_5, "avg_occupancy")
    stopped_ratio = _weighted_avg_metric(recent_5, "stopped_ratio")

    telemetry_windows = [
        (
            s.sample_duration_seconds
            if s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
            else 60.0,
            s.avg_speed_px,
            s.stopped_ratio,
        )
        for s in recent_5
        if s.avg_speed_px is not None or s.stopped_ratio is not None
    ]
    allow_gridlock = should_allow_gridlock_override(
        bool(getattr(camera, "is_signalized", False)),
        telemetry_windows,
    )

    smp_5 = calculate_smp(m_count, c_count, b_count, t_count)
    vc_ratio = round(smp_5 / camera.high_threshold, 2) if camera.high_threshold > 0 else 0.0

    classification = classify_traffic(
        smp_5,
        camera.low_threshold,
        camera.medium_threshold,
        camera.high_threshold,
        avg_speed_px=avg_speed_px,
        avg_occupancy=avg_occupancy,
        stopped_ratio=stopped_ratio,
        allow_gridlock_override=allow_gridlock,
    )
    latest = snapshots[0] if snapshots else None

    return TrafficCurrent(
        camera_id=camera.id,
        camera_name=camera.name,
        road_name=camera.road_name,
        timestamp=latest.timestamp if latest else None,
        motorcycle_count=m_count,
        car_count=c_count,
        bus_count=b_count,
        truck_count=t_count,
        total_count=total_5,
        vehicles_per_minute=vehicles_per_minute,
        rolling_5_minute=total_5,
        rolling_15_minute=total_15,
        smp_5_minute=smp_5,
        vc_ratio=vc_ratio,
        avg_speed_px=avg_speed_px,
        avg_speed_kmh=round(avg_speed_kmh, 1) if avg_speed_kmh is not None else None,
        avg_occupancy=avg_occupancy,
        congestion_score=classification.score,
        traffic_status=classification.status,
        trend=calculate_trend(raw_total_5, sum(s.total_count for s in previous_5)),
        is_demo=camera.is_demo,
    )


def _weighted_avg_metric(snapshots: list[TrafficSnapshot], attr: str) -> float | None:
    pairs: list[tuple[float, float]] = []
    for snap in snapshots:
        val = getattr(snap, attr, None)
        if val is not None:
            weight = (
                snap.sample_duration_seconds
                if snap.sample_duration_seconds is not None and snap.sample_duration_seconds > 0
                else 1.0
            )
            pairs.append((float(val), float(weight)))
    if not pairs:
        return None
    total_w = sum(w for _, w in pairs)
    if total_w <= 0:
        return None
    return round(sum(v * w for v, w in pairs) / total_w, 2)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


_HOURLY_PROFILE_CACHE_LOCK = threading.Lock()
_HOURLY_PROFILE_CACHE: dict[int, tuple[float, HourlyProfileResponse]] = {}
_HOURLY_PROFILE_CACHE_TTL = 60.0


def get_camera_hourly_profile(db: Session, camera: Camera) -> HourlyProfileResponse:
    now_mono = time.monotonic()
    with _HOURLY_PROFILE_CACHE_LOCK:
        cached = _HOURLY_PROFILE_CACHE.get(camera.id)
        if cached is not None and (now_mono - cached[0]) < _HOURLY_PROFILE_CACHE_TTL:
            return cached[1]

    since = datetime.now(UTC) - timedelta(days=7)
    snapshots = list(
        db.scalars(
            select(TrafficSnapshot)
            .where(
                TrafficSnapshot.camera_id == camera.id,
                TrafficSnapshot.timestamp >= since,
            )
            .order_by(TrafficSnapshot.timestamp.desc())
            .limit(2000)
        )
    )

    hour_buckets: dict[int, list[TrafficSnapshot]] = {h: [] for h in range(24)}
    for s in snapshots:
        ts = _aware(s.timestamp).astimezone(WIB)
        hour_buckets[ts.hour].append(s)

    profile_items: list[HourlyProfileItem] = []

    # Typical daily pattern curve as baseline (urban traffic Palembang)
    typical_factors = [
        0.10, 0.07, 0.05, 0.05, 0.08, 0.25, 0.55, 0.90, 0.85, 0.65, 0.60, 0.65,
        0.70, 0.65, 0.65, 0.75, 0.95, 1.00, 0.85, 0.70, 0.55, 0.40, 0.25, 0.15
    ]

    for h in range(24):
        bucket = hour_buckets[h]
        if bucket:
            per_min_rates = [
                (
                    s.total_count / (s.sample_duration_seconds / 60.0)
                    if s.sample_duration_seconds is not None and s.sample_duration_seconds > 0
                    else float(s.total_count)
                )
                for s in bucket
            ]
            avg_count = sum(per_min_rates) / len(per_min_rates)
            avg_score = sum(s.congestion_score for s in bucket) / len(bucket)
            # Volume scaled to 5-minute window equivalent to match camera thresholds
            scaled_volume = (avg_score / 100.0) * camera.high_threshold
            classification = classify_traffic(
                scaled_volume, camera.low_threshold, camera.medium_threshold, camera.high_threshold
            )
            vpm = round(avg_count, 1) if avg_count > 0 else 0.0
            score = round(avg_score, 1)
            status = classification.status
            sample_count = len(bucket)
        else:
            factor = typical_factors[h]
            estimated_volume = int(camera.high_threshold * factor)
            classification = classify_traffic(
                estimated_volume, camera.low_threshold, camera.medium_threshold, camera.high_threshold
            )
            avg_count = float(estimated_volume)
            vpm = round(estimated_volume / 5.0, 1)
            score = classification.score
            status = classification.status
            sample_count = 0

        profile_items.append(
            HourlyProfileItem(
                hour=h,
                hour_label=f"{h:02d}:00",
                avg_total_count=round(avg_count, 1),
                avg_vehicles_per_minute=vpm,
                avg_congestion_score=score,
                traffic_status=status,
                sample_count=sample_count,
                is_peak_hour=False,
            )
        )

    morning_candidates = [item for item in profile_items if 6 <= item.hour <= 9]
    evening_candidates = [item for item in profile_items if 16 <= item.hour <= 19]

    morning_peak = max(morning_candidates, key=lambda x: x.avg_congestion_score) if morning_candidates else None
    evening_peak = max(evening_candidates, key=lambda x: x.avg_congestion_score) if evening_candidates else None

    morning_label = None
    evening_label = None
    if morning_peak and morning_peak.avg_congestion_score >= 50:
        morning_peak.is_peak_hour = True
        morning_label = f"{morning_peak.hour:02d}:00 - {morning_peak.hour + 1:02d}:00"
    if evening_peak and evening_peak.avg_congestion_score >= 50:
        evening_peak.is_peak_hour = True
        evening_label = f"{evening_peak.hour:02d}:00 - {evening_peak.hour + 1:02d}:00"

    res = HourlyProfileResponse(
        camera_id=camera.id,
        camera_name=camera.name,
        road_name=camera.road_name,
        profile=profile_items,
        morning_peak=morning_label,
        evening_peak=evening_label,
        total_samples=len(snapshots),
    )
    with _HOURLY_PROFILE_CACHE_LOCK:
        _HOURLY_PROFILE_CACHE[camera.id] = (time.monotonic(), res)
    return res


def predict_camera_traffic(db: Session, camera: Camera, hour: int) -> TrafficPredictionResponse:
    if not 0 <= hour <= 23:
        raise ValueError("Hour must be between 0 and 23")

    profile_res = get_camera_hourly_profile(db, camera)
    target = profile_res.profile[hour]

    confidence = "TINGGI" if target.sample_count >= 10 else ("SEDANG" if target.sample_count > 0 else "MODEL")
    time_label = f"{hour:02d}:00"

    if target.traffic_status == TrafficStatus.MACET:
        recommendation = (
            f"Lalu lintas pada pukul {time_label} di {camera.road_name} diprediksi MACET (puncak kemacetan). "
            f"Disarankan menunda keberangkatan atau mencari jalur alternatif."
        )
    elif target.traffic_status == TrafficStatus.PADAT:
        recommendation = (
            f"Lalu lintas pada pukul {time_label} di {camera.road_name} diprediksi PADAT merayap. "
            f"Estimasi waktu tempuh bertambah ~15-20 menit. Berangkat lebih awal disarankan."
        )
    elif target.traffic_status == TrafficStatus.SEDANG:
        recommendation = (
            f"Lalu lintas pada pukul {time_label} cukup ramai namun kendaraan masih mengalir normal. "
            f"Waktu tempuh relatif aman dan lancar."
        )
    else:
        recommendation = (
            f"Lalu lintas pada pukul {time_label} diprediksi LANCAR tanpa hambatan berarti. "
            f"Waktu yang sangat ideal untuk melintasi ruas {camera.road_name}."
        )

    return TrafficPredictionResponse(
        camera_id=camera.id,
        camera_name=camera.name,
        road_name=camera.road_name,
        queried_hour=hour,
        queried_time_label=time_label,
        predicted_status=target.traffic_status,
        congestion_score=target.avg_congestion_score,
        avg_vehicles_per_minute=target.avg_vehicles_per_minute,
        confidence_level=confidence,
        is_peak_hour=target.is_peak_hour,
        sample_count=target.sample_count,
        recommendation=recommendation,
    )


def get_city_hourly_insights(db: Session, now: datetime | None = None) -> CityHourlyInsightsResponse:
    now_local = (now or datetime.now(UTC)).astimezone(WIB) if (now and now.tzinfo) else datetime.now(WIB)
    curr_hour = now_local.hour

    cameras = list(
        db.scalars(
            select(Camera)
            .where(Camera.is_active.is_(True))
            .order_by(Camera.name)
        )
    )

    area_insights: list[AreaHourlyInsight] = []
    morning_highlights: list[PeakAreaHighlight] = []
    evening_highlights: list[PeakAreaHighlight] = []

    for cam in cameras:
        profile_res = get_camera_hourly_profile(db, cam)
        statuses = [item.traffic_status for item in profile_res.profile]
        scores = [item.avg_congestion_score for item in profile_res.profile]
        vpms = [item.avg_vehicles_per_minute for item in profile_res.profile]

        max_score = max(scores) if scores else 0.0

        insight = AreaHourlyInsight(
            camera_id=cam.id,
            camera_name=cam.name,
            road_name=cam.road_name,
            morning_peak=profile_res.morning_peak,
            evening_peak=profile_res.evening_peak,
            peak_score=max_score,
            hourly_status=statuses,
            hourly_scores=scores,
            hourly_vpm=vpms,
        )
        area_insights.append(insight)

        # Morning window (06:00 - 09:00)
        m_slice = profile_res.profile[6:10]
        if m_slice:
            m_peak_item = max(m_slice, key=lambda x: x.avg_congestion_score)
            if m_peak_item.avg_congestion_score >= 35:
                morning_highlights.append(
                    PeakAreaHighlight(
                        camera_id=cam.id,
                        camera_name=cam.name,
                        road_name=cam.road_name,
                        peak_window=f"{m_peak_item.hour:02d}:00 - {m_peak_item.hour + 1:02d}:00",
                        traffic_status=m_peak_item.traffic_status,
                        congestion_score=m_peak_item.avg_congestion_score,
                        avg_vehicles_per_minute=m_peak_item.avg_vehicles_per_minute,
                    )
                )

        # Evening window (16:00 - 19:00)
        e_slice = profile_res.profile[16:20]
        if e_slice:
            e_peak_item = max(e_slice, key=lambda x: x.avg_congestion_score)
            if e_peak_item.avg_congestion_score >= 35:
                evening_highlights.append(
                    PeakAreaHighlight(
                        camera_id=cam.id,
                        camera_name=cam.name,
                        road_name=cam.road_name,
                        peak_window=f"{e_peak_item.hour:02d}:00 - {e_peak_item.hour + 1:02d}:00",
                        traffic_status=e_peak_item.traffic_status,
                        congestion_score=e_peak_item.avg_congestion_score,
                        avg_vehicles_per_minute=e_peak_item.avg_vehicles_per_minute,
                    )
                )

    morning_highlights.sort(key=lambda x: x.congestion_score, reverse=True)
    evening_highlights.sort(key=lambda x: x.congestion_score, reverse=True)

    return CityHourlyInsightsResponse(
        current_hour=curr_hour,
        current_time_label=f"{curr_hour:02d}:00 WIB",
        areas=area_insights,
        city_morning_peak="07:00 - 08:30 WIB",
        city_evening_peak="16:30 - 18:30 WIB",
        morning_peak_areas=morning_highlights[:5],
        evening_peak_areas=evening_highlights[:5],
        quietest_hours=["22:00 - 05:00 WIB", "10:30 - 11:30 WIB"],
    )

