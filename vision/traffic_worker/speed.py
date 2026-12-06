"""Road-plane homography & perspective-aware vehicle speed estimator (km/h).

Pure-stdlib math (zero OpenCV/NumPy dependency) so it runs identically in both
vision workers and lightweight backend/CI test environments with <0.05 ms/frame overhead.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

Point2D = tuple[float, float]


@dataclass(frozen=True)
class CameraSpeedCalibration:
    """Four-point road-plane homography calibration for a CCTV camera.

    src_norm: 4 clockwise normalized (x, y) points on the flat road plane [0..1].
    dst_meters: 4 corresponding (X_m, Y_m) ground coordinates in meters.
    """

    src_norm: tuple[Point2D, Point2D, Point2D, Point2D]
    dst_meters: tuple[Point2D, Point2D, Point2D, Point2D]
    min_valid_y: float = 0.16
    max_speed_kmh: float = 110.0


# Calibrated from live 16:9 frames of Palembang's 8 arterial CCTV cameras using
# standard Indonesian arterial road dimensions (3.5m/lane, ~4.3m car length, ~8m dash pitch).
CAMERA_SPEED_CALIBRATIONS: dict[int, CameraSpeedCalibration] = {
    # Cam #1: CCTV SP Charitas (Jl. Jenderal Sudirman) - wide intersection & zebra approach
    1: CameraSpeedCalibration(
        src_norm=((0.30, 0.41), (0.84, 0.42), (0.74, 0.70), (0.05, 0.70)),
        dst_meters=((0.0, 0.0), (22.0, 0.0), (22.0, 18.0), (0.0, 18.0)),
        min_valid_y=0.30,
    ),
    # Cam #2: CCTV Simpang Polda (Jl. Demang Lebar Daun) - oblique multi-lane approach
    2: CameraSpeedCalibration(
        src_norm=((0.30, 0.36), (0.62, 0.38), (0.95, 0.78), (0.30, 0.78)),
        dst_meters=((0.0, 0.0), (12.0, 0.0), (12.0, 14.0), (0.0, 14.0)),
        min_valid_y=0.25,
    ),
    # Cam #3: CCTV Simpang Macan Lindungan (Jl. Soekarno-Hatta)
    3: CameraSpeedCalibration(
        src_norm=((0.45, 0.42), (0.90, 0.42), (0.98, 0.90), (0.05, 0.90)),
        dst_meters=((0.0, 0.0), (15.0, 0.0), (15.0, 18.0), (0.0, 18.0)),
        min_valid_y=0.30,
    ),
    # Cam #4: CCTV Masjid Agung (Jl. Jenderal Sudirman / Bundaran Air Mancur)
    4: CameraSpeedCalibration(
        src_norm=((0.57, 0.58), (0.65, 0.58), (0.74, 0.92), (0.49, 0.92)),
        dst_meters=((0.0, 0.0), (10.0, 0.0), (10.0, 35.0), (0.0, 35.0)),
        min_valid_y=0.45,
    ),
    # Cam #5: CCTV Simpang Angkatan 45 (Jl. Angkatan 45 / POM IX)
    5: CameraSpeedCalibration(
        src_norm=((0.45, 0.32), (0.83, 0.32), (0.96, 0.80), (0.05, 0.80)),
        dst_meters=((0.0, 0.0), (14.0, 0.0), (14.0, 24.0), (0.0, 24.0)),
        min_valid_y=0.22,
    ),
    # Cam #6: CCTV SP Samsat (Jl. POM IX / Angkatan 45)
    6: CameraSpeedCalibration(
        src_norm=((0.15, 0.25), (0.74, 0.25), (0.90, 0.75), (0.02, 0.75)),
        dst_meters=((0.0, 0.0), (24.0, 0.0), (24.0, 18.0), (0.0, 18.0)),
        min_valid_y=0.18,
    ),
    # Cam #7: CCTV KM 12 (Jl. Kolonel H. Burlian KM 12) - straight 2-lane road with markings
    7: CameraSpeedCalibration(
        src_norm=((0.12, 0.25), (0.33, 0.25), (0.88, 0.80), (0.29, 0.80)),
        dst_meters=((0.0, 0.0), (7.5, 0.0), (7.5, 24.0), (0.0, 24.0)),
        min_valid_y=0.16,
    ),
    # Cam #8: CCTV Punti Kayu (Jl. Kolonel H. Burlian) - straight dual carriageway
    8: CameraSpeedCalibration(
        src_norm=((0.65, 0.30), (0.86, 0.34), (0.76, 0.92), (0.05, 0.90)),
        dst_meters=((0.0, 0.0), (7.5, 0.0), (7.5, 28.0), (0.0, 28.0)),
        min_valid_y=0.18,
    ),
}

# Fallback effective vehicle diagonal (meters) used only when no homography exists
# or a vehicle is near the far horizon outside the calibrated ground plane.
_VEHICLE_DIAG_METERS: dict[str, float] = {
    "motorcycle": 1.6,
    "car": 3.4,
    "bus": 6.2,
    "truck": 5.6,
}


def compute_homography(
    src: tuple[Point2D, Point2D, Point2D, Point2D],
    dst: tuple[Point2D, Point2D, Point2D, Point2D],
) -> tuple[float, ...] | None:
    """Solve 3x3 projective homography mapping src points -> dst points via Gaussian elimination."""
    matrix: list[list[float]] = []
    for (u, v), (x, y) in zip(src, dst, strict=True):
        matrix.append([u, v, 1.0, 0.0, 0.0, 0.0, -x * u, -x * v, x])
        matrix.append([0.0, 0.0, 0.0, u, v, 1.0, -y * u, -y * v, y])

    n = 8
    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(matrix[r][col]))
        if abs(matrix[pivot_row][col]) < 1e-12:
            return None
        matrix[col], matrix[pivot_row] = matrix[pivot_row], matrix[col]
        pivot = matrix[col][col]
        for j in range(col, n + 1):
            matrix[col][j] /= pivot
        for r in range(n):
            if r == col:
                continue
            factor = matrix[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                matrix[r][j] -= factor * matrix[col][j]

    h = [matrix[i][n] for i in range(n)]
    h.append(1.0)
    # Orient H so the calibrated road plane always has positive projective denominator (denom > 0)
    cu = sum(p[0] for p in src) / 4.0
    cv = sum(p[1] for p in src) / 4.0
    if (h[6] * cu + h[7] * cv + h[8]) < 0.0:
        h = [-v for v in h]
    return tuple(h)


def project_point(h: tuple[float, ...], u: float, v: float) -> Point2D | None:
    """Project normalized image point (u, v) into ground-plane meters (X, Y)."""
    denom = h[6] * u + h[7] * v + h[8]
    if abs(denom) < 1e-4 or denom <= 0.0:
        return None
    x = (h[0] * u + h[1] * v + h[2]) / denom
    y = (h[3] * u + h[4] * v + h[5]) / denom
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    if abs(x) > 250.0 or abs(y) > 250.0:
        return None
    return (x, y)


class VehicleSpeedEstimator:
    """Per-track smoothed vehicle speed estimator in km/h.

    Uses road-plane homography when calibrated for the camera, with automatic
    bounding-box scale fallback for uncalibrated cameras or near-horizon tracks.
    """

    def __init__(
        self,
        camera_id: int | None = None,
        calibration: CameraSpeedCalibration | None = None,
        window_seconds: float = 1.0,
        min_dt: float = 0.25,
        ema_alpha: float = 0.32,
        max_speed_kmh: float = 110.0,
    ) -> None:
        self.camera_id = camera_id
        self.calibration = calibration or (
            CAMERA_SPEED_CALIBRATIONS.get(camera_id) if camera_id is not None else None
        )
        self._homography: tuple[float, ...] | None = (
            compute_homography(self.calibration.src_norm, self.calibration.dst_meters)
            if self.calibration is not None
            else None
        )
        self.window_seconds = window_seconds
        self.min_dt = min_dt
        self.ema_alpha = ema_alpha
        self.max_speed_kmh = (
            self.calibration.max_speed_kmh if self.calibration is not None else max_speed_kmh
        )

        # tracker_id -> deque of (ts, x_m, y_m, px_cx, px_bottom, diag_px)
        self._history: dict[str, deque[tuple[float, float | None, float | None, float, float, float]]] = {}
        self._smoothed_kmh: dict[str, float] = {}
        self._last_seen: dict[str, float] = {}

    def _project_ground(self, u: float, v: float) -> Point2D | None:
        if self._homography is None or self.calibration is None:
            return None
        if v < self.calibration.min_valid_y:
            return None
        return project_point(self._homography, u, v)

    def update(
        self,
        tracker_id: str,
        box: list[float],
        vehicle_type: str,
        frame_width: int,
        frame_height: int,
        timestamp: float,
        *,
        is_stationary: bool = False,
    ) -> float | None:
        """Record track observation and return smoothed speed in km/h (or None if warming up)."""
        fw = max(1.0, float(frame_width))
        fh = max(1.0, float(frame_height))
        cx = (box[0] + box[2]) * 0.5
        bottom = box[3]
        bw = max(1.0, box[2] - box[0])
        bh = max(1.0, box[3] - box[1])
        diag_px = math.hypot(bw, bh)

        world = self._project_ground(cx / fw, bottom / fh)
        wx = world[0] if world is not None else None
        wy = world[1] if world is not None else None

        hist = self._history.get(tracker_id)
        if hist is None:
            hist = deque(maxlen=16)
            self._history[tracker_id] = hist

        hist.append((timestamp, wx, wy, cx, bottom, diag_px))
        self._last_seen[tracker_id] = timestamp

        while len(hist) > 2 and (timestamp - hist[0][0]) > self.window_seconds:
            hist.popleft()

        if is_stationary:
            self._smoothed_kmh[tracker_id] = 0.0
            return 0.0

        # Pick the oldest sample inside the window that satisfies min_dt
        ref = None
        for sample in hist:
            dt = timestamp - sample[0]
            if dt >= self.min_dt:
                ref = sample
                break

        if ref is None:
            return self._smoothed_kmh.get(tracker_id)

        dt = timestamp - ref[0]
        raw_kmh: float | None = None

        # Prefer homography ground-plane displacement when both endpoints project cleanly
        if wx is not None and wy is not None and ref[1] is not None and ref[2] is not None:
            dist_m = math.hypot(wx - ref[1], wy - ref[2])
            raw_kmh = (dist_m / dt) * 3.6
        else:
            # Fallback: estimate meters/pixel from vehicle's own bounding box diagonal
            avg_diag_px = max(8.0, (diag_px + ref[5]) * 0.5)
            ref_meters = _VEHICLE_DIAG_METERS.get(vehicle_type, 3.2)
            dist_px = math.hypot(cx - ref[3], bottom - ref[4])
            dist_m = (dist_px / avg_diag_px) * ref_meters
            raw_kmh = (dist_m / dt) * 3.6

        if raw_kmh is None or not math.isfinite(raw_kmh):
            return self._smoothed_kmh.get(tracker_id)

        # Reject unphysical teleport jumps (e.g. abrupt tracker ID reassignment)
        if raw_kmh > self.max_speed_kmh * 1.35:
            return self._smoothed_kmh.get(tracker_id)

        clamped = min(self.max_speed_kmh, max(0.0, raw_kmh))
        if clamped < 2.5:
            clamped = 0.0

        prev = self._smoothed_kmh.get(tracker_id)
        if prev is None:
            smoothed = clamped
        else:
            smoothed = (1.0 - self.ema_alpha) * prev + self.ema_alpha * clamped

        if smoothed < 2.0:
            smoothed = 0.0

        rounded = round(smoothed, 1)
        self._smoothed_kmh[tracker_id] = rounded
        return rounded

    def get_speed(self, tracker_id: str) -> float | None:
        return self._smoothed_kmh.get(tracker_id)

    def prune(self, now: float, max_age: float = 5.0) -> None:
        stale = [tid for tid, ts in self._last_seen.items() if now - ts > max_age]
        for tid in stale:
            self._last_seen.pop(tid, None)
            self._history.pop(tid, None)
            self._smoothed_kmh.pop(tid, None)
