import math
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vision.traffic_worker.detection import VEHICLE_CLASSES
from vision.traffic_worker.speed import VehicleSpeedEstimator

_GLOBAL_MODELS: dict[str, Any] = {}
_MODEL_LOCK = threading.Lock()


@dataclass(frozen=True)
class Track:
    tracker_id: str
    vehicle_type: str
    confidence: float
    bounding_box: list[float]
    velocity: tuple[float, float] = (0.0, 0.0)
    is_stationary: bool = False
    hits: int = 1
    has_moved: bool = False
    speed_kmh: float | None = None

    @property
    def center(self) -> tuple[float, float]:
        left, top, right, bottom = self.bounding_box
        return ((left + right) / 2, (top + bottom) / 2)


def _box_metrics(b1: list[float], b2: list[float]) -> tuple[float, float]:
    """Returns (iou, io_min) where io_min is intersection / min(area1, area2)."""
    x1 = max(b1[0], b2[0])
    y1 = max(b1[1], b2[1])
    x2 = min(b1[2], b2[2])
    y2 = min(b1[3], b2[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0.0:
        return 0.0, 0.0
    a1 = max(0.0, (b1[2] - b1[0]) * (b1[3] - b1[1]))
    a2 = max(0.0, (b2[2] - b2[0]) * (b2[3] - b2[1]))
    union = a1 + a2 - inter
    iou = inter / union if union > 0 else 0.0
    min_area = min(a1, a2)
    iomin = inter / min_area if min_area > 0 else 0.0
    return iou, iomin


def _box_iou(b1: list[float], b2: list[float]) -> float:
    return _box_metrics(b1, b2)[0]


def _center_dist(b1: list[float], b2: list[float]) -> float:
    c1 = ((b1[0] + b1[2]) / 2, (b1[1] + b1[3]) / 2)
    c2 = ((b2[0] + b2[2]) / 2, (b2[1] + b2[3]) / 2)
    return math.hypot(c1[0] - c2[0], c1[1] - c2[1])


def _same_class_group(cls1: int, cls2: int) -> bool:
    two_wheelers = {0, 1, 3}  # person rider, bicycle, motorcycle
    if cls1 in two_wheelers and cls2 in two_wheelers:
        return True
    four_wheelers = {2, 5, 7}  # car, bus, truck
    if cls1 in four_wheelers and cls2 in four_wheelers:
        return True
    return cls1 == cls2


def _nms(
    boxes: list[list[float]],
    scores: list[float],
    classes: list[int],
    iou_thresh: float = 0.55,
    iomin_thresh: float = 0.75,
) -> list[int]:
    """Non-Maximum Suppression to remove redundant candidate boxes while preserving closely spaced vehicles in traffic."""
    if not boxes:
        return []
    indices = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
    keep: list[int] = []
    while indices:
        current = indices.pop(0)
        keep.append(current)
        curr_box = list(boxes[current])
        new_indices = []
        for i in indices:
            iou, iomin = _box_metrics(curr_box, boxes[i])
            same_grp = _same_class_group(classes[current], classes[i])

            # Check if rider (0: person, 1: bicycle) is sitting on this motorcycle (3)
            is_rider_bike = False
            if same_grp and {classes[current], classes[i]} in ({0, 3}, {1, 3}):
                w_max = max(curr_box[2] - curr_box[0], boxes[i][2] - boxes[i][0])
                cx1 = (curr_box[0] + curr_box[2]) / 2.0
                cx2 = (boxes[i][0] + boxes[i][2]) / 2.0
                y_overlap = min(curr_box[3], boxes[i][3]) - max(curr_box[1], boxes[i][1])
                if abs(cx1 - cx2) <= w_max * 0.60 and y_overlap >= 0.0:
                    is_rider_bike = True

            if same_grp and (iou >= iou_thresh or iomin >= iomin_thresh or is_rider_bike):
                # When rider and motorcycle overlap vertically, encompass the full rider+bike object
                if {classes[current], classes[i]} in ({0, 3}, {1, 3}):
                    curr_box[0] = min(curr_box[0], boxes[i][0])
                    curr_box[1] = min(curr_box[1], boxes[i][1])
                    curr_box[2] = max(curr_box[2], boxes[i][2])
                    curr_box[3] = max(curr_box[3], boxes[i][3])
            else:
                new_indices.append(i)
        boxes[current] = curr_box
        indices = new_indices
    return keep


def _filter_pedestrians_and_merge_riders(
    raw_boxes: list[list[float]],
    raw_confs: list[float],
    raw_clss: list[int],
    native_ids: list[int | None],
) -> tuple[list[list[float]], list[float], list[int], list[int | None]]:
    """Discard standalone pedestrians (cls=0) and merge riders onto overlapping two-wheelers (cls 1 or 3)."""
    bike_indices = [i for i, c in enumerate(raw_clss) if c in (1, 3)]
    merged_boxes = [list(b) for b in raw_boxes]
    merged_confs = list(raw_confs)

    for i, cls_id in enumerate(raw_clss):
        if cls_id != 0 or not bike_indices:
            continue
        p_box = raw_boxes[i]
        p_w = max(1.0, p_box[2] - p_box[0])
        p_cx = (p_box[0] + p_box[2]) / 2.0

        best_bike: int | None = None
        best_dx = float("inf")
        for b_idx in bike_indices:
            b_box = merged_boxes[b_idx]
            b_w = max(1.0, b_box[2] - b_box[0])
            b_cx = (b_box[0] + b_box[2]) / 2.0
            dx = abs(p_cx - b_cx)
            y_overlap = min(p_box[3], b_box[3]) - max(p_box[1], b_box[1])
            if dx <= max(p_w, b_w) * 0.65 and y_overlap >= -8.0 and dx < best_dx:
                best_dx = dx
                best_bike = b_idx

        if best_bike is not None:
            b_box = merged_boxes[best_bike]
            merged_boxes[best_bike] = [
                min(b_box[0], p_box[0]),
                min(b_box[1], p_box[1]),
                max(b_box[2], p_box[2]),
                max(b_box[3], p_box[3]),
            ]
            merged_confs[best_bike] = max(merged_confs[best_bike], raw_confs[i])

    keep = [i for i, c in enumerate(raw_clss) if c != 0 and c in VEHICLE_CLASSES]
    return (
        [merged_boxes[i] for i in keep],
        [merged_confs[i] for i in keep],
        [raw_clss[i] for i in keep],
        [native_ids[i] for i in keep],
    )


def _is_plausible_vehicle_box(
    box: list[float],
    cls_id: int,
    conf: float,
    frame_w: int = 640,
    frame_h: int = 360,
) -> bool:
    """Filter out physically implausible detections (tiny poles/signs, thin curbs, extreme glitches)
    while retaining low-confidence night-time motorcycles/cars for motion-gated tracking."""
    bw = box[2] - box[0]
    bh = box[3] - box[1]
    if bw < 10.0 or bh < 10.0:
        return False
    area = bw * bh
    if area < 100.0:
        return False
    if frame_w > 0 and frame_h > 0 and area > 0.55 * frame_w * frame_h:
        return False

    aspect = bw / bh
    if aspect < 0.22 or aspect > 4.5:
        return False

    # Permissive ingestion floors so ByteTrack tracks dark/distant moving vehicles;
    # static false positives are suppressed downstream via motion gating & static zones.
    if cls_id in (1, 3):  # bicycle / motorcycle
        min_conf = 0.12
    elif cls_id in (5, 7):  # bus / truck
        min_conf = 0.24 if area < 450.0 else 0.18
    else:  # car (cls == 2)
        min_conf = 0.20 if area < 450.0 else 0.15

    return conf >= min_conf


CAMERA_EXCLUSION_ZONES: dict[int, list[list[tuple[float, float]]]] = {
    1: [
        # Cam 1 (SP Charitas) - bottom-right static road barricade / tent
        [(0.66, 0.62), (1.0, 0.62), (1.0, 1.0), (0.66, 1.0)],
    ],
    4: [
        # Cam 4 (Masjid Agung) - bottom-left fountain monument & bright spotlights
        [(0.0, 0.45), (0.36, 0.65), (0.36, 1.0), (0.0, 1.0)],
    ],
    5: [
        # Cam 5 (Simpang Angkatan 45) - raised center median garden / bushes / LRT pillar base
        [(0.32, 0.18), (0.64, 0.18), (0.64, 0.33), (0.32, 0.33)],
    ],
    8: [
        # Cam 8 (Punti Kayu) - far-left pole on median divider [x < 80, y > 270]
        [(0.0, 0.75), (0.13, 0.75), (0.13, 1.0), (0.0, 1.0)],
        # Cam 8 - center median street lamp pole [x: 0.14-0.21, y: 0.40-0.60]
        [(0.14, 0.40), (0.21, 0.40), (0.21, 0.60), (0.14, 0.60)],
    ],
}


def _point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    """Ray casting algorithm to determine if normalized point (x, y) is inside polygon."""
    n = len(polygon)
    inside = False
    p1x, p1y = polygon[0]
    for i in range(1, n + 1):
        p2x, p2y = polygon[i % n]
        if y > min(p1y, p2y):
            if y <= max(p1y, p2y):
                if x <= max(p1x, p2x):
                    if p1y != p2y:
                        xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                    if p1x == p2x or x <= xinters:
                        inside = not inside
        p1x, p1y = p2x, p2y
    return inside


def _compatible_classes(type1: str, type2: str, area1: float = 0.0, area2: float = 0.0) -> bool:
    """Check if two vehicle classes are compatible for tracking identity."""
    if type1 == type2:
        return True
    four_wheelers = {"car", "truck", "bus"}
    if type1 in four_wheelers and type2 in four_wheelers:
        return True
    # In CCTV surveillance, distant or small two-wheelers (area < 1600 px²)
    # frequently fluctuate in YOLO predictions between 'motorcycle' and 'car'
    if max(area1, area2) < 1600.0 and ({"motorcycle", "car"} == {type1, type2}):
        return True
    return False


def _calculate_match_cost(
    det_box: list[float],
    det_type: str,
    track_info: dict[str, Any],
    now: float,
) -> float:
    """Calculates association cost [0.0, 1.0] between a detection and an existing track.
    Returns float('inf') if physically incompatible."""
    det_area = max(1.0, (det_box[2] - det_box[0]) * (det_box[3] - det_box[1]))
    tr_box = track_info.get("box", det_box)
    tr_area = max(1.0, (tr_box[2] - tr_box[0]) * (tr_box[3] - tr_box[1]))

    if not _compatible_classes(det_type, track_info.get("type", ""), det_area, tr_area):
        return float("inf")

    dt = max(0.01, now - track_info.get("last_seen", now))
    max_dt = 15.0 if track_info.get("is_stationary", False) else 3.0
    if dt > max_dt:
        return float("inf")

    det_cx = (det_box[0] + det_box[2]) / 2.0
    det_cy = (det_box[1] + det_box[3]) / 2.0
    track_cx, track_cy = track_info.get("center", (det_cx, det_cy))
    vx_sec, vy_sec = track_info.get("velocity_sec", (0.0, 0.0))

    # Motion-compensated predicted position
    pred_cx = track_cx + vx_sec * dt
    pred_cy = track_cy + vy_sec * dt

    dist_pred = math.hypot(det_cx - pred_cx, det_cy - pred_cy)
    dist_raw = math.hypot(det_cx - track_cx, det_cy - track_cy)
    dist_eff = min(dist_pred, dist_raw)

    speed = math.hypot(vx_sec, vy_sec)
    is_motor = (
        det_type == "motorcycle"
        or track_info.get("type") == "motorcycle"
        or min(det_area, tr_area) < 1200.0
    )

    # Dynamic search radius (generous for nimble/fast motorcycles)
    base_r = 85.0 if is_motor else 65.0
    max_radius = max(base_r, min(260.0, speed * dt * 1.8 + base_r * 0.7))

    if dist_eff > max_radius:
        return float("inf")

    # Direction vector consistency (for moving vehicles)
    if speed > 25.0:
        move_dx = det_cx - track_cx
        move_dy = det_cy - track_cy
        move_mag = math.hypot(move_dx, move_dy)
        if move_mag > 10.0:
            cos_angle = (move_dx * vx_sec + move_dy * vy_sec) / (move_mag * speed)
            # Motorcycles turn sharply around corners and roundabouts (allow up to ~125 deg)
            min_cos = -0.55 if is_motor else -0.25
            if cos_angle < min_cos:
                return float("inf")

    # Bounding box area ratio check
    area_ratio = min(det_area, tr_area) / max(det_area, tr_area)
    min_ratio = 0.10 if is_motor else 0.22
    if area_ratio < min_ratio:
        return float("inf")

    # IoU overlap bonus
    iou = _box_iou(det_box, tr_box)
    if iou > 0.35:
        return 0.05

    # Cost normalized between 0.0 and 1.0
    dist_cost = dist_eff / max_radius
    size_cost = 1.0 - area_ratio
    type_cost = 0.0 if det_type == track_info.get("type") else 0.12
    iou_bonus = iou * 0.40

    cost = dist_cost * 0.65 + size_cost * 0.20 + type_cost - iou_bonus
    return max(0.0, cost)


class YoloByteTrackProcessor:
    """Ultralytics YOLO detection with ByteTrack tracking and two-phase anti-ID-switch trajectory re-identification."""

    def __init__(
        self,
        model_path: str,
        confidence: float = 0.12,
        device: str = "cpu",
        exclusion_zones: list[list[tuple[float, float]]] | None = None,
        camera_id: int | None = None,
    ) -> None:
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError(
                "Ultralytics is required; install requirements-vision.txt"
            ) from exc

        # Prefer OpenVINO optimized model if available for ~18x CPU acceleration
        p = Path(model_path)
        if p.is_dir() and "openvino" in p.name.lower():
            ov_dir = p
            use_ov = True
        else:
            ov_dir = p.parent / f"{p.stem}_openvino_model"
            use_ov = ov_dir.exists() and (any(ov_dir.glob("*.xml")) or (ov_dir / "metadata.yaml").exists())
        model_key = str(ov_dir) if use_ov else str(model_path)

        with _MODEL_LOCK:
            if model_key not in _GLOBAL_MODELS:
                if use_ov:
                    _GLOBAL_MODELS[model_key] = YOLO(str(ov_dir), task="detect")
                else:
                    _GLOBAL_MODELS[model_key] = YOLO(model_path)
            self.model = _GLOBAL_MODELS[model_key]

        self.confidence = confidence
        self.device = device
        self.exclusion_zones = exclusion_zones or []
        self.camera_id = camera_id
        self._speed_estimator: VehicleSpeedEstimator | None = VehicleSpeedEstimator(
            camera_id=camera_id
        )
        self._next_id: int = 1
        # Map canonical tracker_id -> dict state
        self._active_tracks: dict[str, dict[str, Any]] = {}
        # Persistent mapping from ByteTrack native integer ID -> canonical track ID (e.g. 250 -> "vehicle_247")
        self._bytetrack_remap: dict[int, str] = {}
        self._reid_memory_seconds: float = 2.5
        self._stationary_memory_seconds: float = 15.0
        self._static_zones: list[tuple[list[float], float]] = []
        self._prev_gray: Any = None

        # Path to custom tracker config
        custom_tracker = Path(__file__).parent / "bytetrack_custom.yaml"
        self._tracker_cfg = str(custom_tracker) if custom_tracker.exists() else "bytetrack.yaml"

    def _allocate_id(self, nid: int | None = None) -> str:
        """Allocate a clean cyclic ID between 1 and 999."""
        if nid is not None and 1 <= nid <= 999:
            return f"vehicle_{nid}"
        active = set(self._active_tracks.keys())
        for _ in range(999):
            candidate = f"vehicle_{self._next_id}"
            self._next_id = (self._next_id % 999) + 1
            if candidate not in active:
                return candidate
        self._next_id += 1
        return f"vehicle_{self._next_id}"

    def _compute_box_pixel_motion(
        self, curr_gray: Any, prev_gray: Any, box: list[float], fw: int, fh: int
    ) -> tuple[float, float] | None:
        """Compute (mean_abs_diff, frac_pixels_changed>=12) inside bounding box between consecutive frames.
        Returns None when frames are not real numpy arrays (e.g. unit test mocks)."""
        if curr_gray is None or prev_gray is None or curr_gray.shape != prev_gray.shape:
            return None
        gh, gw = curr_gray.shape[:2]
        sx, sy = gw / max(1, fw), gh / max(1, fh)
        x1 = max(0, min(gw - 1, int(box[0] * sx)))
        y1 = max(0, min(gh - 1, int(box[1] * sy)))
        x2 = max(x1 + 1, min(gw, int(box[2] * sx)))
        y2 = max(y1 + 1, min(gh, int(box[3] * sy)))
        diff = abs(curr_gray[y1:y2, x1:x2].astype("float32") - prev_gray[y1:y2, x1:x2].astype("float32"))
        return float(diff.mean()), float((diff >= 12.0).mean())

    def process(self, frame: Any) -> list[Track]:
        # Compute lightweight downscaled grayscale frame for real pixel-motion verification
        curr_gray = None
        prev_gray = getattr(self, "_prev_gray", None)
        try:
            import cv2
            import numpy as np

            if isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[0] >= 32:
                curr_gray = cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY)
                self._prev_gray = curr_gray
        except Exception:
            curr_gray = None

        classes = sorted(set(VEHICLE_CLASSES.keys()) | {0})
        try:
            result = self.model.track(
                frame,
                persist=True,
                tracker=self._tracker_cfg,
                conf=self.confidence,
                classes=classes,
                device=self.device,
                verbose=False,
            )[0]
        except Exception:
            result = self.model.predict(
                frame,
                conf=self.confidence,
                classes=classes,
                device=self.device,
                verbose=False,
            )[0]

        now = time.monotonic()
        stationary_mem = getattr(self, "_stationary_memory_seconds", 15.0)
        if not hasattr(result, "boxes") or len(result.boxes) == 0:
            tracks: list[Track] = []
            for tid, tinfo in list(self._active_tracks.items()):
                missed = tinfo.get("missed_count", 0) + 1
                tinfo["missed_count"] = missed
                if (
                    not tinfo.get("is_stationary", False)
                    and missed <= (5 if tinfo.get("has_moved", False) else 3)
                    and (now - tinfo["last_seen"]) < (0.70 if tinfo.get("has_moved", False) else 0.50)
                ):
                    tracks.append(
                        Track(
                            tracker_id=tid,
                            vehicle_type=tinfo["type"],
                            confidence=max(0.05, tinfo.get("conf", 0.20) * 0.8),
                            bounding_box=tinfo["box"],
                            velocity=(0.0, 0.0),
                            is_stationary=False,
                            hits=tinfo.get("hits", 1),
                            has_moved=bool(tinfo.get("has_moved", False)),
                        )
                    )
            self._active_tracks = {
                tid: info
                for tid, info in self._active_tracks.items()
                if now - info["last_seen"] < (
                    stationary_mem if info.get("is_stationary", False) else self._reid_memory_seconds
                )
            }
            return tracks

        raw_boxes = [box.xyxy[0].tolist() for box in result.boxes]
        raw_confs = [float(box.conf.item()) for box in result.boxes]
        raw_clss = [int(box.cls.item()) for box in result.boxes]

        # Extract native tracker IDs if provided by ByteTrack
        native_ids: list[int | None] = []
        if result.boxes.id is not None:
            id_list = result.boxes.id.tolist()
            native_ids = [
                int(id_list[i]) if i < len(id_list) else None
                for i in range(len(raw_boxes))
            ]
        else:
            native_ids = [None] * len(raw_boxes)

        # Discard standalone pedestrians (cls=0) and merge riders onto overlapping two-wheelers
        raw_boxes, raw_confs, raw_clss, native_ids = _filter_pedestrians_and_merge_riders(
            raw_boxes, raw_confs, raw_clss, native_ids
        )

        # Filter out detections inside exclusion zones (e.g. non-drivable park or fountain)
        fh, fw = frame.shape[:2] if hasattr(frame, "shape") else (360, 640)
        if self.exclusion_zones and hasattr(frame, "shape"):
            valid_indices = []
            for i, box in enumerate(raw_boxes):
                cx = ((box[0] + box[2]) / 2) / fw
                cy = ((box[1] + box[3]) / 2) / fh
                if not any(_point_in_polygon(cx, cy, zone) for zone in self.exclusion_zones):
                    valid_indices.append(i)
            raw_boxes = [raw_boxes[i] for i in valid_indices]
            raw_confs = [raw_confs[i] for i in valid_indices]
            raw_clss = [raw_clss[i] for i in valid_indices]
            native_ids = [native_ids[i] for i in valid_indices]

        # Filter out physically implausible boxes (tiny poles/signs, thin curbs, low-conf night glitches)
        plausible_indices = [
            i
            for i, box in enumerate(raw_boxes)
            if _is_plausible_vehicle_box(box, raw_clss[i], raw_confs[i], fw, fh)
        ]
        raw_boxes = [raw_boxes[i] for i in plausible_indices]
        raw_confs = [raw_confs[i] for i in plausible_indices]
        raw_clss = [raw_clss[i] for i in plausible_indices]
        native_ids = [native_ids[i] for i in plausible_indices]

        # Apply NMS to filter redundant overlapping detections
        keep_indices = _nms(raw_boxes, raw_confs, raw_clss, iou_thresh=0.55, iomin_thresh=0.75)

        det_boxes = [raw_boxes[i] for i in keep_indices]
        det_confs = [raw_confs[i] for i in keep_indices]
        det_types: list[str] = []
        for i in keep_indices:
            vtype = VEHICLE_CLASSES.get(raw_clss[i], "car")
            b = raw_boxes[i]
            bw = max(1.0, b[2] - b[0])
            bh = max(1.0, b[3] - b[1])
            # Narrow vertical bounding boxes in CCTV perspective are physically two-wheelers (motorcycles)
            if vtype in ("car", "truck") and (bw / bh) < 0.68 and bw < 65:
                vtype = "motorcycle"
            det_types.append(vtype)
        det_nids = [native_ids[i] for i in keep_indices]
        num_dets = len(det_boxes)

        assigned_cids: list[str | None] = [None] * num_dets
        claimed_tracks: set[str] = set()

        # Phase 1: Direct Mappings from ByteTrack (or existing mapped canonical IDs)
        for i in range(num_dets):
            nid = det_nids[i]
            if nid is None:
                continue

            mapped_cid = self._bytetrack_remap.get(nid)
            if mapped_cid is None:
                direct_cid = f"vehicle_{nid}"
                if direct_cid in self._active_tracks:
                    mapped_cid = direct_cid

            if mapped_cid is not None and mapped_cid in self._active_tracks and mapped_cid not in claimed_tracks:
                tinfo = self._active_tracks[mapped_cid]
                # Spatial jump feasibility check for ByteTrack's native tracking
                det_c = ((det_boxes[i][0] + det_boxes[i][2]) / 2.0, (det_boxes[i][1] + det_boxes[i][3]) / 2.0)
                raw_dist = math.hypot(det_c[0] - tinfo["center"][0], det_c[1] - tinfo["center"][1])
                dt = max(0.01, now - tinfo["last_seen"])
                vx_sec, vy_sec = tinfo.get("velocity_sec", (0.0, 0.0))
                speed = math.hypot(vx_sec, vy_sec)
                max_jump = max(110.0, speed * dt * 2.0 + 85.0)

                # ByteTrack's own tracking is accepted if within feasible spatial bounds
                if raw_dist <= max_jump:
                    assigned_cids[i] = mapped_cid
                    claimed_tracks.add(mapped_cid)
                    self._bytetrack_remap[nid] = mapped_cid

        # Phase 2: Trajectory & Spatial Re-Identification for Unmatched Detections
        # (Stitches fast-moving vehicles whose ByteTrack track dropped or switched ID)
        unmatched_indices = [i for i in range(num_dets) if assigned_cids[i] is None]
        available_tracks = [tid for tid in self._active_tracks if tid not in claimed_tracks]

        if unmatched_indices and available_tracks:
            candidate_pairs: list[tuple[float, int, str]] = []
            for i in unmatched_indices:
                for tid in available_tracks:
                    cost = _calculate_match_cost(det_boxes[i], det_types[i], self._active_tracks[tid], now)
                    if cost <= 0.72:
                        candidate_pairs.append((cost, i, tid))

            # Greedy Hungarian-style assignment: lowest cost first
            candidate_pairs.sort(key=lambda x: x[0])
            for cost, i, tid in candidate_pairs:
                if assigned_cids[i] is None and tid not in claimed_tracks:
                    assigned_cids[i] = tid
                    claimed_tracks.add(tid)
                    nid = det_nids[i]
                    if nid is not None:
                        # Lock ByteTrack's new ID permanently to this canonical track ID
                        self._bytetrack_remap[nid] = tid

        # Phase 3: Newly appeared vehicles
        for i in range(num_dets):
            if assigned_cids[i] is None:
                nid = det_nids[i]
                new_id = self._allocate_id(nid)
                if nid is not None:
                    self._bytetrack_remap[nid] = new_id
                assigned_cids[i] = new_id
                claimed_tracks.add(new_id)

        # Phase 4: State Update, Velocity Smoothing, and Consensus Class Voting
        tracks: list[Track] = []
        for i in range(num_dets):
            cid = assigned_cids[i]
            box = [float(x) for x in det_boxes[i]]
            conf = det_confs[i]
            vtype = det_types[i]
            new_cx = (box[0] + box[2]) / 2.0
            new_cy = (box[1] + box[3]) / 2.0

            prev_info = self._active_tracks.get(cid)
            if prev_info is not None:
                dt = max(0.02, now - prev_info["last_seen"])
                old_cx, old_cy = prev_info["center"]
                raw_vx_sec = (new_cx - old_cx) / dt
                raw_vy_sec = (new_cy - old_cy) / dt

                old_vx_sec, old_vy_sec = prev_info.get("velocity_sec", (0.0, 0.0))
                alpha = 0.65
                vx_sec = alpha * raw_vx_sec + (1.0 - alpha) * old_vx_sec
                vy_sec = alpha * raw_vy_sec + (1.0 - alpha) * old_vy_sec
                vx_step = vx_sec * 0.10
                vy_step = vy_sec * 0.10

                class_votes = Counter(prev_info.get("class_votes", {}))
                first_seen = prev_info.get("first_seen", now)
                first_center = prev_info.get("first_center", (new_cx, new_cy))
                first_box = prev_info.get("first_box", box)
                hits = prev_info.get("hits", 0) + 1
                anchor_center = prev_info.get("anchor_center", (new_cx, new_cy))
                anchor_time = prev_info.get("anchor_time", now)
                prev_has_moved = bool(prev_info.get("has_moved", False))
            else:
                vx_sec, vy_sec = 0.0, 0.0
                vx_step, vy_step = 0.0, 0.0
                class_votes = Counter()
                first_seen = now
                first_center = (new_cx, new_cy)
                first_box = box
                hits = 1
                anchor_center = (new_cx, new_cy)
                anchor_time = now
                prev_has_moved = False

            bw = max(1.0, box[2] - box[0])
            bh = max(1.0, box[3] - box[1])
            min_move_disp = max(12.0, 0.22 * max(bw, bh))
            net_disp = math.hypot(new_cx - first_center[0], new_cy - first_center[1])
            start_iou = _box_iou(box, first_box)
            motion_stats = self._compute_box_pixel_motion(curr_gray, prev_gray, box, fw, fh)

            if motion_stats is not None:
                mean_diff, edge_frac = motion_stats
                # Only high-confidence vehicles (conf>=0.42) get instant frame-1 pixel-motion promotion;
                # low-conf bushes/curbs swept by passing car headlights must physically travel (>=10px, IoU<0.72).
                instant_pixel_motion = conf >= 0.42 and mean_diff >= 3.2 and edge_frac >= 0.06
                has_pixel_change = mean_diff >= 1.5 and edge_frac >= 0.02
                has_moved = prev_has_moved or instant_pixel_motion or (
                    net_disp >= max(10.0, 0.16 * max(bw, bh)) and start_iou < 0.72 and has_pixel_change
                )
            else:
                mean_diff, edge_frac = None, None
                has_pixel_change = True
                has_moved = prev_has_moved or (net_disp >= min_move_disp and start_iou < 0.65)

            # Self-correcting stationary revocation: if a bush/curb was briefly promoted by a passing
            # headlight sweep on frame 1-2 but still sits at the exact same coordinates by hit 4, revoke it.
            if hits >= 4 and net_disp < 8.0 and start_iou >= 0.70:
                has_moved = False

            anchor_disp = math.hypot(new_cx - anchor_center[0], new_cy - anchor_center[1])
            speed = math.hypot(vx_sec, vy_sec)
            min_anchor_disp = max(10.0, 0.16 * max(bw, bh))
            if anchor_disp >= min_anchor_disp and has_pixel_change:
                anchor_center = (new_cx, new_cy)
                anchor_time = now

            static_zones = getattr(self, "_static_zones", None)
            if static_zones is None:
                static_zones = []
                self._static_zones = static_zones
            static_zones[:] = [(sb, ts) for sb, ts in static_zones if now - ts < 60.0]

            matches_static_zone = any(
                _box_iou(box, sbox) >= 0.45 or _center_dist(box, sbox) < 18.0
                for sbox, _ in static_zones
            )

            is_stationary = bool(
                (not has_moved and matches_static_zone)
                or (hits >= 4 and not has_moved and net_disp < min_move_disp)
                or ((now - anchor_time) >= 1.8 and anchor_disp < min_anchor_disp and speed < 14.0)
                or (mean_diff is not None and hits >= 3 and not has_moved and mean_diff < 1.5)
            )

            if is_stationary and not has_moved:
                if not matches_static_zone and len(static_zones) < 60:
                    static_zones.append((box, now))

            class_votes[vtype] += 1
            # Canonical vehicle type from consensus majority voting across track lifetime
            canonical_type = class_votes.most_common(1)[0][0]

            speed_estimator = getattr(self, "_speed_estimator", None)
            speed_kmh: float | None = None
            if speed_estimator is not None:
                speed_kmh = speed_estimator.update(
                    cid,
                    box,
                    canonical_type,
                    fw,
                    fh,
                    now,
                    is_stationary=is_stationary,
                )

            self._active_tracks[cid] = {
                "canonical_id": cid,
                "box": box,
                "type": canonical_type,
                "conf": conf,
                "center": (new_cx, new_cy),
                "velocity_sec": (vx_sec, vy_sec),
                "velocity": (vx_step, vy_step),
                "last_seen": now,
                "missed_count": 0,
                "class_votes": class_votes,
                "first_seen": first_seen,
                "first_center": first_center,
                "first_box": first_box,
                "hits": hits,
                "has_moved": has_moved,
                "anchor_center": anchor_center,
                "anchor_time": anchor_time,
                "is_stationary": is_stationary,
                "speed_kmh": speed_kmh,
            }

            tracks.append(
                Track(
                    tracker_id=cid,
                    vehicle_type=canonical_type,
                    confidence=conf,
                    bounding_box=box,
                    velocity=(vx_step, vy_step),
                    is_stationary=is_stationary,
                    hits=hits,
                    has_moved=has_moved,
                    speed_kmh=speed_kmh,
                )
            )

        # Phase 5: Display continuity: hold active boxes during brief detection drops without phantom drifting
        claimed_boxes = [self._active_tracks[cid]["box"] for cid in claimed_tracks if cid in self._active_tracks]
        for tid, tinfo in list(self._active_tracks.items()):
            if tid in claimed_tracks:
                continue

            tbox = tinfo["box"]
            # If an unclaimed track significantly overlaps with any currently claimed vehicle,
            # it is superseded (e.g. ID remapped, or duplicate sub-part) and should be pruned immediately
            is_superseded = False
            for cbox in claimed_boxes:
                iou, iomin = _box_metrics(tbox, cbox)
                if iou >= 0.30 or iomin >= 0.50:
                    is_superseded = True
                    break
            if is_superseded:
                self._active_tracks.pop(tid, None)
                continue

            missed = tinfo.get("missed_count", 0) + 1
            tinfo["missed_count"] = missed
            if (
                not tinfo.get("is_stationary", False)
                and missed <= (5 if tinfo.get("has_moved", False) else 3)
                and (now - tinfo["last_seen"]) < (0.70 if tinfo.get("has_moved", False) else 0.50)
            ):
                tracks.append(
                    Track(
                        tracker_id=tid,
                        vehicle_type=tinfo["type"],
                        confidence=max(0.05, tinfo.get("conf", 0.20) * 0.8),
                        bounding_box=tbox,
                        velocity=(0.0, 0.0),
                        is_stationary=False,
                        hits=tinfo.get("hits", 1),
                        has_moved=bool(tinfo.get("has_moved", False)),
                        speed_kmh=tinfo.get("speed_kmh"),
                    )
                )

        # Phase 6: Memory Pruning (retains moving tracks for Re-ID and stationary tracks longer to avoid re-spawning)
        self._active_tracks = {
            tid: info
            for tid, info in self._active_tracks.items()
            if now - info["last_seen"] < (
                stationary_mem if info.get("is_stationary", False) else self._reid_memory_seconds
            )
        }
        speed_estimator = getattr(self, "_speed_estimator", None)
        if speed_estimator is not None:
            speed_estimator.prune(now)
        if len(self._bytetrack_remap) > 500:
            active_cids = set(self._active_tracks.keys())
            self._bytetrack_remap = {
                nid: cid
                for nid, cid in self._bytetrack_remap.items()
                if cid in active_cids
            }

        return tracks



def _ccw(
    A: tuple[float, float], B: tuple[float, float], C: tuple[float, float]
) -> float:
    return (B[0] - A[0]) * (C[1] - A[1]) - (B[1] - A[1]) * (C[0] - A[0])


def _segments_intersect(
    A: tuple[float, float],
    B: tuple[float, float],
    C: tuple[float, float],
    D: tuple[float, float],
) -> bool:
    return (_ccw(A, B, C) * _ccw(A, B, D) <= 0) and (_ccw(C, D, A) * _ccw(C, D, B) <= 0)


def _side(
    point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]
) -> float:
    return (end[0] - start[0]) * (point[1] - start[1]) - (end[1] - start[1]) * (
        point[0] - start[0]
    )


class LineCrossingCounter:
    """Detects when moving vehicles cross a counting line segment with displacement and cooldown guards."""

    def __init__(self, line: list[list[float]]) -> None:
        self.line = line
        self.first_centers: dict[str, tuple[float, float]] = {}
        self.previous_centers: dict[str, tuple[float, float]] = {}
        self.previous_sides: dict[str, float] = {}
        self.counted: set[str] = set()
        self.counted_at: dict[str, float] = {}
        self.recent_crossings: list[tuple[float, float, float, str]] = []

    def update(self, track: Track, frame_width: int, frame_height: int) -> str | None:
        if track.tracker_id in self.counted:
            return None

        lx1 = self.line[0][0] * frame_width
        ly1 = self.line[0][1] * frame_height
        lx2 = self.line[1][0] * frame_width
        ly2 = self.line[1][1] * frame_height
        L1 = (lx1, ly1)
        L2 = (lx2, ly2)

        curr_center = track.center
        curr_side = _side(curr_center, L1, L2)
        first_center = self.first_centers.setdefault(track.tracker_id, curr_center)
        prev_center = self.previous_centers.get(track.tracker_id)
        prev_side = self.previous_sides.get(track.tracker_id)

        if getattr(track, "is_stationary", False):
            self.previous_centers[track.tracker_id] = curr_center
            self.previous_sides[track.tracker_id] = curr_side
            return None

        if prev_center is None:
            self.previous_centers[track.tracker_id] = curr_center
            self.previous_sides[track.tracker_id] = curr_side
            return None

        crossed = False
        if _segments_intersect(prev_center, curr_center, L1, L2):
            crossed = True
        elif prev_side is not None and prev_side != 0 and curr_side != 0:
            if prev_side * curr_side < 0:
                mid_x = (prev_center[0] + curr_center[0]) / 2
                mid_y = (prev_center[1] + curr_center[1]) / 2
                min_lx = min(lx1, lx2) - 40
                max_lx = max(lx1, lx2) + 40
                min_ly = min(ly1, ly2) - 40
                max_ly = max(ly1, ly2) + 40
                if min_lx <= mid_x <= max_lx and min_ly <= mid_y <= max_ly:
                    crossed = True

        if not crossed:
            self.previous_centers[track.tracker_id] = curr_center
            self.previous_sides[track.tracker_id] = curr_side
            return None

        bw = max(1.0, track.bounding_box[2] - track.bounding_box[0])
        bh = max(1.0, track.bounding_box[3] - track.bounding_box[1])
        min_net_disp = max(14.0, 0.22 * max(bw, bh))
        net_disp = math.hypot(curr_center[0] - first_center[0], curr_center[1] - first_center[1])
        step_disp = math.hypot(curr_center[0] - prev_center[0], curr_center[1] - prev_center[1])
        if net_disp < min_net_disp or step_disp < 2.0:
            # Keep previous_sides intact so tiny bbox jitter doesn't mask a real crossing later
            self.previous_centers[track.tracker_id] = curr_center
            return None

        now = time.monotonic()
        self.recent_crossings = [
            item for item in self.recent_crossings if now - item[2] <= 3.0
        ]
        for rcx, rcy, _rts, rtype in self.recent_crossings:
            if (
                rtype == track.vehicle_type
                and math.hypot(curr_center[0] - rcx, curr_center[1] - rcy) < 20.0
                and step_disp < 15.0
            ):
                self.previous_centers[track.tracker_id] = curr_center
                self.previous_sides[track.tracker_id] = curr_side
                self.counted.add(track.tracker_id)
                self.counted_at[track.tracker_id] = now
                return None

        self.recent_crossings.append((curr_center[0], curr_center[1], now, track.vehicle_type))
        self.previous_centers[track.tracker_id] = curr_center
        self.previous_sides[track.tracker_id] = curr_side
        self.counted.add(track.tracker_id)
        self.counted_at[track.tracker_id] = now

        # Prune very old counted IDs
        if len(self.counted) > 500:
            stale = [
                tid
                for tid, ts in self.counted_at.items()
                if now - ts > 120
            ]
            for tid in stale:
                self.counted.discard(tid)
                self.counted_at.pop(tid, None)
                self.first_centers.pop(tid, None)
                self.previous_centers.pop(tid, None)
                self.previous_sides.pop(tid, None)

        dx = lx2 - lx1
        dy = ly2 - ly1
        nx, ny = -dy, dx

        vx = curr_center[0] - prev_center[0]
        vy = curr_center[1] - prev_center[1]

        dot = vx * nx + vy * ny
        return "A_TO_B" if dot >= 0 else "B_TO_A"


class TrafficFlowMeter:
    """Aggregates per-frame vehicle speed, road occupancy, and stopped ratio across confirmed moving tracks."""

    def __init__(self) -> None:
        self._speed_samples: list[float] = []
        self._speed_kmh_samples: list[float] = []
        self._occupancy_samples: list[int] = []
        self._stopped_count: int = 0
        self._vehicle_observations: int = 0
        self.last_avg_speed_kmh: float | None = None

    @property
    def current_avg_speed_kmh(self) -> float | None:
        if not self._speed_kmh_samples:
            return self.last_avg_speed_kmh
        recent = self._speed_kmh_samples[-40:]
        return round(sum(recent) / len(recent), 1)

    def update(self, tracks: list[Track], frame_width: int = 640) -> None:
        road_tracks = [t for t in tracks if getattr(t, "has_moved", False)]
        self._occupancy_samples.append(len(road_tracks))
        if not road_tracks:
            return

        scale = 640.0 / max(1, frame_width)
        for track in road_tracks:
            vx, vy = track.velocity
            speed_px_sec = math.hypot(vx, vy) * 10.0 * scale
            self._speed_samples.append(speed_px_sec)
            spd_kmh = getattr(track, "speed_kmh", None)
            if spd_kmh is not None and math.isfinite(spd_kmh):
                self._speed_kmh_samples.append(float(spd_kmh))
            self._vehicle_observations += 1
            if getattr(track, "is_stationary", False) or speed_px_sec < 18.0:
                self._stopped_count += 1

    def snapshot_and_reset(self) -> tuple[float | None, float | None, float | None]:
        """Return (avg_speed_px, avg_occupancy, stopped_ratio) and clear accumulated samples."""
        avg_speed = (
            round(sum(self._speed_samples) / len(self._speed_samples), 2)
            if self._speed_samples
            else None
        )
        avg_speed_kmh = (
            round(sum(self._speed_kmh_samples) / len(self._speed_kmh_samples), 1)
            if self._speed_kmh_samples
            else None
        )
        avg_occ = (
            round(sum(self._occupancy_samples) / len(self._occupancy_samples), 2)
            if self._occupancy_samples
            else None
        )
        stopped_ratio = (
            round(self._stopped_count / self._vehicle_observations, 2)
            if self._vehicle_observations > 0
            else None
        )
        self.last_avg_speed_kmh = avg_speed_kmh
        self._speed_samples.clear()
        self._speed_kmh_samples.clear()
        self._occupancy_samples.clear()
        self._stopped_count = 0
        self._vehicle_observations = 0
        return avg_speed, avg_occ, stopped_ratio


