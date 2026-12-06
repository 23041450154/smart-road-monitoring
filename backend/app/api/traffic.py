from datetime import UTC, datetime, timedelta
import threading
import time

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import Camera, Pothole, PotholeStatus, Route, TrafficSnapshot, TrafficStatus, User
from app.schemas.api import CityHourlyInsightsResponse, TrafficCurrent, TrafficSummary
from app.traffic.analytics import camera_metrics, get_city_hourly_insights

router = APIRouter(prefix="/traffic", tags=["traffic"])

_CURRENT_CACHE_LOCK = threading.Lock()
_CURRENT_CACHE: tuple[float, list[TrafficCurrent]] | None = None
_CURRENT_CACHE_TTL = 5.0


@router.get("/hourly-insights", response_model=CityHourlyInsightsResponse)
def city_hourly_insights(db: Session = Depends(get_db)) -> CityHourlyInsightsResponse:
    """Return citywide hourly traffic matrix, peak hours, and congested area highlights."""
    return get_city_hourly_insights(db)


@router.get("/current", response_model=list[TrafficCurrent])
def current_traffic(db: Session = Depends(get_db)) -> list[TrafficCurrent]:
    global _CURRENT_CACHE
    now = time.monotonic()
    with _CURRENT_CACHE_LOCK:
        if _CURRENT_CACHE is not None and (now - _CURRENT_CACHE[0]) < _CURRENT_CACHE_TTL:
            return _CURRENT_CACHE[1]

    cameras = db.scalars(select(Camera).where(Camera.is_active.is_(True)).order_by(Camera.name))
    result = [camera_metrics(db, camera) for camera in cameras]

    with _CURRENT_CACHE_LOCK:
        _CURRENT_CACHE = (time.monotonic(), result)
    return result


@router.get("/summary", response_model=TrafficSummary)
def traffic_summary(
    db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
) -> TrafficSummary:
    now = datetime.now(UTC)
    current = [
        camera_metrics(db, camera, now)
        for camera in db.scalars(select(Camera).where(Camera.is_active.is_(True)))
    ]
    vehicles = db.scalar(
        select(func.coalesce(func.sum(TrafficSnapshot.total_count), 0)).where(
            TrafficSnapshot.timestamp >= now - timedelta(minutes=5)
        )
    )
    total_users = db.scalar(select(func.count(User.id))) or 0
    total_routes = db.scalar(select(func.count(Route.id))) or 0
    active_users = db.scalar(
        select(func.count(User.id)).where(User.is_verified.is_(True))
    ) or total_users

    speeds = [item.avg_speed_kmh for item in current if item.avg_speed_kmh is not None]
    city_avg_speed_kmh = round(sum(speeds) / len(speeds), 1) if speeds else None

    return TrafficSummary(
        cctv_online=len(current),
        vehicles_last_5_minutes=int(vehicles or 0),
        congested_roads=sum(
            item.traffic_status in {TrafficStatus.PADAT, TrafficStatus.MACET} for item in current
        ),
        detected_potholes=int(
            db.scalar(
                select(func.count(Pothole.id)).where(Pothole.status != PotholeStatus.REPAIRED)
            )
            or 0
        ),
        avg_speed_kmh=city_avg_speed_kmh,
        total_users=int(total_users),
        total_routes=int(total_routes),
        active_users=int(active_users),
        generated_at=now,
        demo_mode=settings.demo_mode,
    )
