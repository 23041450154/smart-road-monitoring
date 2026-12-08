import asyncio
import logging
import math
import os
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
import numpy as np

# Limit CPU threads for deep learning to keep 2 cores free for HLS decoding & streaming
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["OPENVINO_NUM_THREADS"] = "2"
os.environ["MKL_NUM_THREADS"] = "2"
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "timeout;5000000"
try:
    import torch

    torch.set_num_threads(2)
except Exception:
    pass

import cv2

try:
    cv2.setNumThreads(1)
except Exception:
    pass
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from vision.traffic_worker.tracking import (  # noqa: E402
    CAMERA_EXCLUSION_ZONES,
    LineCrossingCounter,
    Track,
    TrafficFlowMeter,
    YoloByteTrackProcessor,
)
from vision.traffic_worker.worker import save_window  # noqa: E402

from app.db.geometry import database_geometry, point_wkt  # noqa: E402
from app.db.session import SessionLocal, get_db  # noqa: E402
from app.models import Camera, TrafficSnapshot, VehicleEvent  # noqa: E402
from app.schemas.api import (  # noqa: E402
    CameraCreate,
    CameraRead,
    HourlyProfileResponse,
    SnapshotRead,
    TrafficCurrent,
    TrafficPredictionResponse,
)
from app.traffic.analytics import (  # noqa: E402
    _aware,
    camera_metrics,
    get_camera_hourly_profile,
    predict_camera_traffic,
)

router = APIRouter(prefix="/cameras", tags=["cameras"])


def get_camera_or_404(db: Session, camera_id: int) -> Camera:
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


@router.post("", response_model=CameraRead, status_code=201)
def create_camera(payload: CameraCreate, db: Session = Depends(get_db)) -> Camera:
    camera = Camera(
        **payload.model_dump(),
        location=database_geometry(db, point_wkt(payload.latitude, payload.longitude)),
    )
    db.add(camera)
    db.commit()
    db.refresh(camera)
    return camera


@router.get("", response_model=list[CameraRead])
def list_cameras(db: Session = Depends(get_db)) -> list[Camera]:
    return list(db.scalars(select(Camera).order_by(Camera.name)))


@router.get("/{camera_id}", response_model=CameraRead)
def get_camera(camera_id: int, db: Session = Depends(get_db)) -> Camera:
    return get_camera_or_404(db, camera_id)


_CAM_TRAFFIC_CACHE_LOCK = threading.Lock()
_CAM_TRAFFIC_CACHE: dict[int, tuple[float, TrafficCurrent]] = {}
_CAM_TRAFFIC_CACHE_TTL = 5.0


@router.get("/{camera_id}/traffic/current", response_model=TrafficCurrent)
def get_current_traffic(camera_id: int, db: Session = Depends(get_db)) -> TrafficCurrent:
    now = time.monotonic()
    with _CAM_TRAFFIC_CACHE_LOCK:
        cached = _CAM_TRAFFIC_CACHE.get(camera_id)
        if cached is not None and (now - cached[0]) < _CAM_TRAFFIC_CACHE_TTL:
            return cached[1]
    result = camera_metrics(db, get_camera_or_404(db, camera_id))
    with _CAM_TRAFFIC_CACHE_LOCK:
        _CAM_TRAFFIC_CACHE[camera_id] = (time.monotonic(), result)
    return result


@router.get("/{camera_id}/traffic/history", response_model=list[SnapshotRead])
def get_traffic_history(
    camera_id: int,
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
) -> list[TrafficSnapshot]:
    camera = get_camera_or_404(db, camera_id)
    since = datetime.now(UTC) - timedelta(hours=hours)
    history = list(
        db.scalars(
            select(TrafficSnapshot)
            .where(TrafficSnapshot.camera_id == camera_id, TrafficSnapshot.timestamp >= since)
            .order_by(TrafficSnapshot.timestamp)
        )
    )
    if not history and camera.is_demo:
        history = list(
            db.scalars(
                select(TrafficSnapshot)
                .where(TrafficSnapshot.camera_id == camera_id)
                .order_by(TrafficSnapshot.timestamp.desc())
                .limit(60)
            )
        )
        history.reverse()
    return history


@router.get("/{camera_id}/traffic/hourly-profile", response_model=HourlyProfileResponse)
def get_hourly_profile(
    camera_id: int,
    db: Session = Depends(get_db),
) -> HourlyProfileResponse:
    camera = get_camera_or_404(db, camera_id)
    return get_camera_hourly_profile(db, camera)


@router.get("/{camera_id}/traffic/predict", response_model=TrafficPredictionResponse)
def predict_traffic(
    camera_id: int,
    hour: int = Query(default=17, ge=0, le=23, description="Hour of day (0-23) to predict"),
    db: Session = Depends(get_db),
) -> TrafficPredictionResponse:
    camera = get_camera_or_404(db, camera_id)
    return predict_camera_traffic(db, camera, hour)


def _annotate_frame(
    frame,
    tracks: list[Track],
    counts: Counter[str],
    rolling_5m_total: int | None = None,
    rolling_5m_vpm: float | None = None,
    avg_speed_kmh: float | None = None,
    is_fallback: bool = False,
) -> None:
    h, w = frame.shape[:2]

    # Offline banner if camera feed fell back to simulation sample
    if is_fallback:
        cv2.rectangle(frame, (0, 0), (w, 22), (20, 20, 160), -1)
        cv2.putText(
            frame,
            "CCTV PEMKOT SEDANG OFFLINE - MEMUTAR VIDEO SIMULASI",
            (10, 15),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.38,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )

    # 1. Draw vehicle bounding boxes and labels
    colors = {
        "car": (48, 209, 88),         # Vibrant Green
        "motorcycle": (0, 140, 255),  # Vibrant Orange (BGR)
        "bus": (0, 215, 255),         # Yellow / Gold
        "truck": (245, 130, 48),      # Deep Sky Blue / Teal
    }
    for track in tracks:
        if getattr(track, "is_stationary", False):
            continue
        # Only draw confirmed moving vehicles so static barriers/parked cars/kiosks never flicker on screen
        if not getattr(track, "has_moved", False):
            continue
        try:
            b = track.bounding_box
            if not b or len(b) < 4:
                continue
            left, top, right, bottom = [
                int(x) if math.isfinite(x) else 0 for x in b[:4]
            ]
            left = max(0, min(w - 1, left))
            top = max(0, min(h - 1, top))
            right = max(0, min(w - 1, right))
            bottom = max(0, min(h - 1, bottom))
            if right <= left or bottom <= top:
                continue
            bw = right - left
            bh = bottom - top
            area = bw * bh
            color = colors.get(track.vehicle_type, (48, 209, 88))

            # 1. Bounding box thickness: crisp 2px for all vehicles so hitboxes are immediately visible
            thickness = 2
            cv2.rectangle(frame, (left, top), (right, bottom), color, thickness)

            # 2. Tag formatting: full label for mid/large vehicles, compact tag for distant vehicles
            vehicle_label = {
                "car": "MOBIL",
                "motorcycle": "MOTOR",
                "bus": "BUS",
                "truck": "TRUK",
            }.get(track.vehicle_type, track.vehicle_type.upper())
            raw_id = track.tracker_id.replace("vehicle_", "")
            spd = getattr(track, "speed_kmh", None)

            if area >= 400 and bh >= 18:
                if spd is not None:
                    tag = f"{vehicle_label} #{raw_id} {int(round(spd))} km/j"
                else:
                    tag = f"{vehicle_label} #{raw_id}"
                font_scale = 0.36
            else:
                tag = f"{int(round(spd))}km/j" if spd is not None else f"#{raw_id}"
                font_scale = 0.30

            # Compact, crisp modern tag styling
            (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
            tag_y1 = top - th - 5 if top - th - 5 >= 0 else top
            tag_y2 = top if top - th - 5 >= 0 else top + th + 5
            text_y = max(th + 2, top - 3) if top - th - 5 >= 0 else top + th + 2
            tag_x2 = min(w - 1, left + tw + 6)

            cv2.rectangle(
                frame,
                (left, tag_y1),
                (tag_x2, tag_y2),
                color,
                -1,
            )
            cv2.putText(
                frame,
                tag,
                (left + 3, text_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                (16, 24, 20),
                1,
                cv2.LINE_AA,
            )
        except Exception:
            continue

    # 3. HUD footer bar - Standard 5-Minute Accumulation & Vehicle Rate
    total_5 = rolling_5m_total if rolling_5m_total is not None else sum(counts.values())
    vpm_val = rolling_5m_vpm if rolling_5m_vpm is not None else round(total_5 / 5.0, 1)
    wib_now = datetime.now(UTC) + timedelta(hours=7)
    wib_start = wib_now - timedelta(minutes=5)
    win_str = f"{wib_start.strftime('%H:%M')}-{wib_now.strftime('%H:%M')} WIB"
    speed_hud = f" | Laju: {avg_speed_kmh:.0f} km/j" if avg_speed_kmh is not None else ""
    hud = (
        f"YOLO LIVE ({win_str}) | 5 Mnt: {total_5} kend ({vpm_val}/mnt){speed_hud} | "
        f"Mtr:{counts['motorcycle']} Mbl:{counts['car']} "
        f"Bus:{counts['bus']} Trk:{counts['truck']}"
    )
    cv2.rectangle(frame, (0, h - 24), (w, h), (12, 29, 26), -1)
    cv2.putText(
        frame,
        hud,
        (12, h - 7),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.40,
        (201, 242, 96),
        1,
        cv2.LINE_AA,
    )


HAS_FFMPEG = bool(shutil.which("ffmpeg"))


class ThreadedCameraReader:
    """Bulletproof non-blocking background video capture reader for smooth live streaming.
    Uses an isolated FFmpeg subprocess for HLS streams (preventing OpenCV C++ segfaults)
    and falls back to cv2.VideoCapture when appropriate.
    """

    def __init__(
        self,
        source: str,
        is_live: bool = True,
        target_size: tuple[int, int] = (640, 360),
        target_fps: int = 15,
    ) -> None:
        self.source = source
        self.is_live = is_live
        self.target_size = target_size
        self.target_fps = target_fps
        self.frame = None
        self.frame_seq: int = 0
        self.is_fallback: bool = False
        self.running = True
        self.lock = threading.Lock()
        self._queue: queue.Queue[tuple[np.ndarray, int]] = queue.Queue(maxsize=24)
        self._primed: bool = False
        self._proc: subprocess.Popen | None = None
        self.thread = threading.Thread(
            target=self._reader_loop,
            daemon=True,
            name=f"Reader-{hash(source) % 10000}",
        )
        self.thread.start()

    def _reader_loop(self) -> None:
        use_ffmpeg = HAS_FFMPEG and (self.source.startswith("http://") or self.source.startswith("https://"))
        if use_ffmpeg:
            self._ffmpeg_loop()
        else:
            self._opencv_loop()

    @staticmethod
    def _read_exact(stream, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = stream.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _ffmpeg_loop(self) -> None:
        w, h = self.target_size
        frame_bytes = w * h * 3
        reconnect_delay = 1.0
        failed_attempts = 0

        while self.running:
            cmd = [
                "ffmpeg",
                "-loglevel", "error",
                "-user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "-rw_timeout", "8000000",
                "-live_start_index", "-3",
                "-re",
                "-http_persistent", "1",
                "-http_multiple", "1",
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_on_network_error", "1",
                "-reconnect_delay_max", "2",
                "-i", self.source,
                "-threads", "1",
                "-an",
                "-vf", f"fps={self.target_fps},scale={w}:{h}",
                "-f", "rawvideo",
                "-pix_fmt", "bgr24",
                "-",
            ]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=frame_bytes * 4,
                )
                self._proc = proc
            except Exception:
                failed_attempts += 1
                if failed_attempts >= 3 and not self.is_fallback:
                    sample_path = PROJECT_ROOT / "vision" / "samples" / "traffic.mp4"
                    if sample_path.exists():
                        self.source = str(sample_path)
                        self.is_live = False
                        self.is_fallback = True
                        return self._opencv_loop()
                time.sleep(reconnect_delay)
                continue

            got_any_frame = False
            try:
                while self.running and proc.poll() is None:
                    raw = self._read_exact(proc.stdout, frame_bytes)
                    if not raw:
                        break
                    got_any_frame = True
                    failed_attempts = 0
                    # .copy() ensures the NumPy array is fully writable and avoids in-place mutation errors
                    f = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 3)).copy()
                    with self.lock:
                        self.frame = f
                        self.frame_seq += 1
                    try:
                        if self._queue.full():
                            self._queue.get_nowait()
                        self._queue.put_nowait((f, self.frame_seq))
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                try:
                    proc.terminate()
                    proc.wait(timeout=0.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                self._proc = None

            if not got_any_frame:
                failed_attempts += 1
                if failed_attempts >= 3 and not self.is_fallback:
                    sample_path = PROJECT_ROOT / "vision" / "samples" / "traffic.mp4"
                    if sample_path.exists():
                        self.source = str(sample_path)
                        self.is_live = False
                        self.is_fallback = True
                        return self._opencv_loop()

            if self.running:
                time.sleep(reconnect_delay)

    def _opencv_loop(self) -> None:
        cap = None
        reconnect_delay = 0.5
        consecutive_failures = 0
        target_interval = 0.040  # 25 FPS = smooth natural 1.0x playback
        open_failures = 0

        while self.running:
            if cap is None or not cap.isOpened():
                try:
                    cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
                    if not cap.isOpened():
                        open_failures += 1
                        if open_failures >= 3 and not self.is_fallback:
                            sample_path = PROJECT_ROOT / "vision" / "samples" / "traffic.mp4"
                            if sample_path.exists():
                                self.source = str(sample_path)
                                self.is_live = False
                                self.is_fallback = True
                                open_failures = 0
                        time.sleep(reconnect_delay)
                        continue
                    fps = cap.get(cv2.CAP_PROP_FPS)
                    if fps and 10 <= fps <= 60:
                        target_interval = 1.0 / fps
                    else:
                        target_interval = 0.040
                    consecutive_failures = 0
                    open_failures = 0
                except Exception:
                    time.sleep(reconnect_delay)
                    continue

            frame_start = time.monotonic()
            try:
                ok, f = cap.read()
            except Exception:
                ok = False
                f = None

            if ok and f is not None and f.size > 0:
                consecutive_failures = 0
                with self.lock:
                    self.frame = f
                    self.frame_seq += 1
                try:
                    if self._queue.full():
                        self._queue.get_nowait()
                    self._queue.put_nowait((f, self.frame_seq))
                except Exception:
                    pass

                # Smooth wall-clock pacing: prevents fast-forwarding & stabilizes frame cadence
                elapsed = time.monotonic() - frame_start
                sleep_time = max(0.005, target_interval - elapsed)
                time.sleep(sleep_time)
            else:
                # Instant seamless rewind for local or fallback video files (prevents 2s freezing when video loops)
                if not self.is_live or not (self.source.startswith("http://") or self.source.startswith("https://")):
                    if cap is not None and cap.isOpened():
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        consecutive_failures = 0
                        time.sleep(0.005)
                        continue

                consecutive_failures += 1
                # When stream packet is momentarily delayed, retry on existing connection
                if consecutive_failures < 35:
                    time.sleep(0.025)
                else:
                    # After ~1s of sustained empty reads, gracefully reset capture
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
                        cap = None
                    consecutive_failures = 0
                    if not self.is_fallback and (self.source.startswith("http://") or self.source.startswith("https://")):
                        open_failures += 1
                        if open_failures >= 3:
                            sample_path = PROJECT_ROOT / "vision" / "samples" / "traffic.mp4"
                            if sample_path.exists():
                                self.source = str(sample_path)
                                self.is_live = False
                                self.is_fallback = True
                                open_failures = 0
                    time.sleep(reconnect_delay)

        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass

    def read(self, timeout: float = 0.050) -> tuple[np.ndarray | None, int]:
        if not self._primed:
            start_w = time.monotonic()
            while self._queue.qsize() < 4 and (time.monotonic() - start_w < 2.0) and self.running:
                time.sleep(0.02)
            self._primed = True
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            with self.lock:
                if self.frame is not None:
                    return self.frame.copy(), self.frame_seq
                return None, 0

    def restart_ffmpeg(self) -> None:
        """Force-kill a stalled FFmpeg subprocess so _ffmpeg_loop reconnects cleanly."""
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def stop(self) -> None:
        self.running = False
        if self._proc:
            try:
                self._proc.kill()
            except Exception:
                pass
        if self.thread and self.thread.is_alive() and threading.current_thread() != self.thread:
            self.thread.join(timeout=0.6)


def _async_save_window(
    camera_id: int,
    counts: Counter[str],
    events: list[tuple[Track, str]],
    sample_duration_seconds: float,
    avg_speed_px: float | None = None,
    avg_speed_kmh: float | None = None,
    avg_occupancy: float | None = None,
    stopped_ratio: float | None = None,
    worker: "CameraStreamWorker | None" = None,
) -> None:
    try:
        with SessionLocal() as db_session:
            latest_ts = db_session.scalar(
                select(TrafficSnapshot.timestamp)
                .where(TrafficSnapshot.camera_id == camera_id)
                .order_by(TrafficSnapshot.timestamp.desc())
                .limit(1)
            )
            now_utc = datetime.now(UTC)
            if latest_ts is not None:
                latest_aware = _aware(latest_ts)
                last_own = worker._last_own_save_utc if worker is not None else None
                if last_own is None:
                    if (now_utc - latest_aware) <= timedelta(seconds=25):
                        return
                elif (
                    (now_utc - latest_aware) <= timedelta(seconds=30)
                    and latest_aware > (last_own + timedelta(seconds=1))
                ):
                    return

            cam = db_session.get(Camera, camera_id)
            if cam:
                save_window(
                    db_session,
                    cam,
                    counts,
                    events,
                    sample_duration_seconds=sample_duration_seconds,
                    avg_speed_px=avg_speed_px,
                    avg_speed_kmh=avg_speed_kmh,
                    avg_occupancy=avg_occupancy,
                    stopped_ratio=stopped_ratio,
                )
                if worker is not None:
                    worker._last_own_save_utc = datetime.now(UTC)
    except Exception as exc:
        logging.getLogger("traffic-worker").warning("Async save_window failed for cam %d: %s", camera_id, exc)


class LiveH264Encoder:
    """Real-time H.264 fragmented MP4 (fMP4) encoder for low-bitrate MSE live streaming.

    Encodes 640x360 @ 15 FPS BGR frames into ~35-45 KB/s H.264 Constrained Baseline
    (avc1.42C01F) with 1-second IDR-aligned moof+mdat fragments (~12-15x lighter than MJPEG).
    """

    def __init__(self, width: int = 640, height: int = 360, fps: int = 15) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self.running = False
        self._proc: subprocess.Popen | None = None
        self._reader_thread: threading.Thread | None = None
        self._write_lock = threading.Lock()
        self.condition = threading.Condition()
        self.init_segment: bytes | None = None
        self.latest_fragment: bytes | None = None
        self.frag_seq: int = 0
        self._fragments: deque[tuple[int, bytes]] = deque(maxlen=4)

    @staticmethod
    def _read_exact(stream, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = stream.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def start(self) -> bool:
        if not HAS_FFMPEG:
            return False
        with self._write_lock:
            if self.running and self._proc is not None and self._proc.poll() is None:
                return True
            self._cleanup_proc()
            cmd = [
                "ffmpeg",
                "-loglevel", "error",
                "-f", "rawvideo",
                "-pix_fmt", "bgr24",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "pipe:0",
                "-an",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-tune", "zerolatency",
                "-profile:v", "baseline",
                "-level", "3.1",
                "-pix_fmt", "yuv420p",
                "-threads", "1",
                "-g", "10",
                "-keyint_min", "10",
                "-sc_threshold", "0",
                "-crf", "28",
                "-maxrate", "380k",
                "-bufsize", "420k",
                "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "-flush_packets", "1",
                "-f", "mp4",
                "pipe:1",
            ]
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as exc:
                logging.getLogger("traffic-worker").warning("Failed to start LiveH264Encoder: %s", exc)
                self._proc = None
                return False

            self.running = True
            with self.condition:
                self.init_segment = None
                self.latest_fragment = None
                self._fragments.clear()

            self._reader_thread = threading.Thread(
                target=self._read_boxes_loop,
                args=(self._proc,),
                daemon=True,
                name="H264BoxReader",
            )
            self._reader_thread.start()
            return True

    def _read_boxes_loop(self, proc: subprocess.Popen) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        init_parts: list[bytes] = []
        pending_moof: bytes | None = None
        try:
            while self.running:
                header = self._read_exact(stdout, 8)
                if not header:
                    break
                size, box_type = struct.unpack(">I4s", header)
                if size == 1:
                    ext = self._read_exact(stdout, 8)
                    if not ext:
                        break
                    size = struct.unpack(">Q", ext)[0]
                    body_len = size - 16
                    prefix = header + ext
                elif size < 8:
                    break
                else:
                    body_len = size - 8
                    prefix = header

                body = self._read_exact(stdout, body_len) if body_len > 0 else b""
                if body is None:
                    break
                box = prefix + body

                if box_type == b"ftyp":
                    init_parts = [box]
                elif box_type == b"moov":
                    init_parts.append(box)
                    init_bytes = b"".join(init_parts)
                    with self.condition:
                        self.init_segment = init_bytes
                        self.condition.notify_all()
                elif box_type == b"moof":
                    pending_moof = box
                elif box_type == b"mdat" and pending_moof is not None:
                    frag = pending_moof + box
                    pending_moof = None
                    with self.condition:
                        self.frag_seq += 1
                        self.latest_fragment = frag
                        self._fragments.append((self.frag_seq, frag))
                        self.condition.notify_all()
        except Exception:
            pass
        finally:
            with self.condition:
                self.condition.notify_all()

    def write_frame(self, frame: np.ndarray) -> None:
        if not self.running:
            return
        if frame.shape[1] != self.width or frame.shape[0] != self.height:
            frame = cv2.resize(frame, (self.width, self.height))
        payload = np.ascontiguousarray(frame).tobytes()
        with self._write_lock:
            proc = self._proc
            if not self.running or proc is None or proc.stdin is None or proc.poll() is not None:
                return
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except Exception:
                self._cleanup_proc()

    def _cleanup_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def stop(self) -> None:
        self.running = False
        with self._write_lock:
            self._cleanup_proc()
        with self.condition:
            self.condition.notify_all()


class CameraStreamWorker:
    """Singleton worker per camera to avoid duplicate YOLO inferences and HLS decoding."""

    def __init__(
        self,
        camera_id: int,
        camera_name: str,
        video_source: str,
        counting_line: list[list[float]],
        exclusion_zones: list[list[tuple[float, float]]],
    ) -> None:
        self.camera_id = camera_id
        self.camera_name = camera_name
        self.video_source = video_source
        self.counting_line = counting_line
        self.exclusion_zones = exclusion_zones

        self._clients: int = 0
        self._mjpeg_clients: int = 0
        self._h264_clients: int = 0
        self._last_client_seen: float = time.monotonic()
        self._last_h264_seen: float = 0.0
        self.running: bool = False
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()
        self.condition = threading.Condition()
        self.latest_jpeg: bytes | None = None
        self.frame_id: int = 0
        self._last_own_save_utc: datetime | None = None
        self.h264_encoder: LiveH264Encoder = LiveH264Encoder(width=640, height=360, fps=15)

    def add_client(self, kind: str = "mjpeg") -> None:
        with self.lock:
            if kind == "h264":
                self._h264_clients += 1
                self._last_h264_seen = time.monotonic()
            else:
                self._mjpeg_clients += 1
            self._clients = self._mjpeg_clients + self._h264_clients
            self._last_client_seen = time.monotonic()
            if not self.running:
                self.running = True
                self.thread = threading.Thread(target=self._worker_loop, daemon=True)
                self.thread.start()

    def remove_client(self, kind: str = "mjpeg") -> None:
        with self.lock:
            if kind == "h264":
                self._h264_clients = max(0, self._h264_clients - 1)
                self._last_h264_seen = time.monotonic()
            else:
                self._mjpeg_clients = max(0, self._mjpeg_clients - 1)
            self._clients = self._mjpeg_clients + self._h264_clients
            self._last_client_seen = time.monotonic()

    def is_healthy(self) -> bool:
        with self.lock:
            if not self.running:
                return False
            if self.thread is None or not self.thread.is_alive():
                return False
            return True

    def _worker_loop(self) -> None:
        is_live = self.video_source.startswith("http://") or self.video_source.startswith("https://")
        reader = ThreadedCameraReader(self.video_source, is_live=is_live, target_size=(640, 360), target_fps=15)
        model_candidates = [
            PROJECT_ROOT / "yolo11s_openvino_model",
            Path("/app/yolo11s_openvino_model"),
            PROJECT_ROOT / "yolo11n_openvino_model",
            Path("/app/yolo11n_openvino_model"),
            PROJECT_ROOT / "yolo11s.pt",
            Path("/app/yolo11s.pt"),
            PROJECT_ROOT / "yolo11n.pt",
            Path("/app/yolo11n.pt"),
        ]
        chosen_model = str(PROJECT_ROOT / "yolo11n.pt")
        for mc in model_candidates:
            if mc.exists():
                chosen_model = str(mc)
                break

        processor = YoloByteTrackProcessor(
            model_path=chosen_model,
            confidence=0.12,
            device="cpu",
            exclusion_zones=self.exclusion_zones,
            camera_id=self.camera_id,
        )
        counter = LineCrossingCounter(self.counting_line)
        flow_meter = TrafficFlowMeter()
        session_counts: Counter[str] = Counter()
        window_counts: Counter[str] = Counter()
        events: list[tuple[Track, str]] = []
        last_db_save = time.monotonic()
        last_metrics_refresh = time.monotonic()

        # Initialize rolling 5-minute accumulation metrics from DB in background so stream starts immediately
        rolling_5m_total = 0
        rolling_5m_vpm = 0.0
        rolling_5m_counts: Counter[str] = Counter()

        def _init_metrics_bg(cam_id: int) -> None:
            nonlocal rolling_5m_total, rolling_5m_vpm
            try:
                with SessionLocal() as db_session:
                    cam = db_session.get(Camera, cam_id)
                    if cam:
                        m = camera_metrics(db_session, cam)
                        if m.rolling_5_minute > 0:
                            rolling_5m_total = max(rolling_5m_total, m.rolling_5_minute)
                            rolling_5m_vpm = round(rolling_5m_total / 5.0, 1)
                            rolling_5m_counts.update({
                                "motorcycle": m.motorcycle_count,
                                "car": m.car_count,
                                "bus": m.bus_count,
                                "truck": m.truck_count,
                            })
            except Exception:
                pass

        threading.Thread(
            target=_init_metrics_bg,
            args=(self.camera_id,),
            daemon=True,
            name=f"InitMetrics-{self.camera_id}",
        ).start()

        executor = ThreadPoolExecutor(max_workers=1)
        future = None
        latest_tracks: list[Track] = []
        last_frame_time = time.monotonic()
        last_inference_time = 0.0
        min_inference_interval = float(os.getenv("STREAM_YOLO_INTERVAL", "0.150"))  # ~6-7 inferences/sec + velocity extrapolation for smooth 15 FPS without CPU starvation
        last_read_seq = -1
        last_new_frame_time = time.monotonic()

        try:
            while self.running:
                with self.lock:
                    if self._clients <= 0 and (time.monotonic() - self._last_client_seen > 3.0):
                        break

                loop_start = time.monotonic()
                frame, seq = reader.read(timeout=0.040)
                if frame is None or seq == last_read_seq:
                    # Stall watchdog: if FFmpeg hangs silently for >10s with no new frames, force reconnect
                    if is_live and (time.monotonic() - last_new_frame_time > 10.0):
                        logging.getLogger("traffic-worker").warning(
                            "Stream stall >10s on cam %d, restarting FFmpeg reader...",
                            self.camera_id,
                        )
                        reader.restart_ffmpeg()
                        last_new_frame_time = time.monotonic()
                    time.sleep(0.010)
                    continue
                last_read_seq = seq
                last_new_frame_time = time.monotonic()

                h, w = frame.shape[:2]
                target_w = 640
                target_h = int(h * target_w / w)
                if (w, h) != (target_w, target_h):
                    frame_small = cv2.resize(frame, (target_w, target_h))
                else:
                    frame_small = frame

                now = time.monotonic()
                dt = min(0.1, max(0.01, now - last_frame_time))
                last_frame_time = now

                # 1. Check completed inference or submit new frame with cadence pacing
                if future is not None and future.done():
                    try:
                        latest_tracks = future.result()
                        flow_meter.update(latest_tracks, target_w)
                        for track in latest_tracks:
                            direction = counter.update(track, target_w, target_h)
                            if direction:
                                session_counts[track.vehicle_type] += 1
                                window_counts[track.vehicle_type] += 1
                                rolling_5m_counts[track.vehicle_type] += 1
                                rolling_5m_total += 1
                                rolling_5m_vpm = round(rolling_5m_total / 5.0, 1)
                                events.append((track, direction))
                    except Exception:
                        pass
                    future = None
                elif future is not None and latest_tracks:
                    # In-between inferences: extrapolate bounding box position smoothly using velocity
                    extrapolated = []
                    for tr in latest_tracks:
                        if getattr(tr, "is_stationary", False):
                            extrapolated.append(tr)
                            continue
                        vx, vy = tr.velocity
                        if abs(vx) > 0.01 or abs(vy) > 0.01:
                            b = tr.bounding_box
                            step_factor = dt / 0.10
                            nb = [
                                b[0] + vx * step_factor,
                                b[1] + vy * step_factor,
                                b[2] + vx * step_factor,
                                b[3] + vy * step_factor,
                            ]
                            extrapolated.append(
                                Track(
                                    tracker_id=tr.tracker_id,
                                    vehicle_type=tr.vehicle_type,
                                    confidence=tr.confidence,
                                    bounding_box=nb,
                                    velocity=tr.velocity,
                                    is_stationary=tr.is_stationary,
                                    hits=tr.hits,
                                    has_moved=tr.has_moved,
                                    speed_kmh=tr.speed_kmh,
                                )
                            )
                        else:
                            extrapolated.append(tr)
                    latest_tracks = extrapolated

                if future is None and (now - last_inference_time >= min_inference_interval):
                    last_inference_time = now
                    future = executor.submit(processor.process, frame_small.copy())

                # Periodic database snapshot persistence offloaded to background daemon thread
                # This guarantees video frame generation NEVER stalls on SQLite I/O or lock contention.
                if now - last_db_save >= 15.0:
                    window_duration = max(1.0, now - last_db_save)
                    avg_speed_px, avg_occupancy, stopped_ratio = flow_meter.snapshot_and_reset()
                    avg_speed_kmh = flow_meter.last_avg_speed_kmh
                    if window_counts or events or avg_occupancy is not None:
                        save_c = Counter(window_counts)
                        save_e = list(events)
                        threading.Thread(
                            target=_async_save_window,
                            args=(
                                self.camera_id,
                                save_c,
                                save_e,
                                window_duration,
                                avg_speed_px,
                                avg_speed_kmh,
                                avg_occupancy,
                                stopped_ratio,
                                self,
                            ),
                            daemon=True,
                            name=f"SaveDB-{self.camera_id}-{int(now)}",
                        ).start()
                        window_counts.clear()
                        events.clear()
                    last_db_save = now

                # Periodically re-sync baseline 5-minute accumulation with DB in background daemon thread
                # Completely non-blocking: never halts frame delivery or causes 250ms stream hiccups
                if now - last_metrics_refresh >= 30.0:
                    last_metrics_refresh = now
                    def _sync_metrics_bg(cam_id: int):
                        nonlocal rolling_5m_total, rolling_5m_vpm, rolling_5m_counts
                        try:
                            with SessionLocal() as db_session:
                                cam = db_session.get(Camera, cam_id)
                                if cam:
                                    m = camera_metrics(db_session, cam)
                                    pending = Counter(window_counts)
                                    rolling_5m_counts = Counter({
                                        "motorcycle": m.motorcycle_count + pending["motorcycle"],
                                        "car": m.car_count + pending["car"],
                                        "bus": m.bus_count + pending["bus"],
                                        "truck": m.truck_count + pending["truck"],
                                    })
                                    rolling_5m_total = m.rolling_5_minute + sum(pending.values())
                                    rolling_5m_vpm = round(rolling_5m_total / 5.0, 1)
                        except Exception:
                            pass
                    threading.Thread(
                        target=_sync_metrics_bg,
                        args=(self.camera_id,),
                        daemon=True,
                        name=f"SyncMetrics-{self.camera_id}",
                    ).start()

                # 2. Annotate frame with 5-minute accumulation and vehicles per minute
                try:
                    active_counts = rolling_5m_counts if sum(rolling_5m_counts.values()) > 0 else session_counts
                    _annotate_frame(
                        frame_small,
                        latest_tracks,
                        active_counts,
                        rolling_5m_total=rolling_5m_total,
                        rolling_5m_vpm=rolling_5m_vpm,
                        avg_speed_kmh=flow_meter.current_avg_speed_kmh,
                        is_fallback=reader.is_fallback,
                    )

                    # 3. Feed H.264 fMP4 encoder (primary low-bitrate ~35-45 KB/s stream) when H.264 viewers are connected
                    with self.lock:
                        want_h264 = self._h264_clients > 0
                        want_mjpeg = self._mjpeg_clients > 0
                        h264_idle = (not want_h264) and self.h264_encoder.running and (time.monotonic() - self._last_h264_seen > 5.0)

                    if want_h264:
                        if not self.h264_encoder.running or (
                            self.h264_encoder._proc is None or self.h264_encoder._proc.poll() is not None
                        ):
                            self.h264_encoder.start()
                        self.h264_encoder.write_frame(frame_small)
                    elif h264_idle:
                        self.h264_encoder.stop()

                    # 4. Encode MJPEG only when MJPEG fallback clients are connected (15 FPS, optimized q=35)
                    if want_mjpeg:
                        ret, buf = cv2.imencode(
                            ".jpg",
                            frame_small,
                            [cv2.IMWRITE_JPEG_QUALITY, 35, cv2.IMWRITE_JPEG_OPTIMIZE, 1],
                        )
                        if ret:
                            frame_bytes = buf.tobytes()
                            with self.condition:
                                self.latest_jpeg = frame_bytes
                                self.frame_id += 1
                                self.condition.notify_all()
                except Exception as exc:
                    logging.getLogger("traffic-worker").warning("Error annotating/encoding frame: %s", exc)

                # Locked 15.0 FPS pacing: drop surplus oldest queued frames if backlog builds up
                # instead of running at 25 FPS (which previously saturated client bandwidth at 5 Mbps).
                while reader._queue.qsize() > 12:
                    try:
                        reader._queue.get_nowait()
                    except queue.Empty:
                        break
                qsize = reader._queue.qsize()
                if qsize > 8:
                    target_interval = 0.062  # gently trim latency
                elif qsize < 3:
                    target_interval = 0.072  # protect buffer from starvation
                else:
                    target_interval = 0.0667  # steady 15.0 FPS

                elapsed = time.monotonic() - loop_start
                if elapsed < target_interval:
                    time.sleep(target_interval - elapsed)
        finally:
            self.h264_encoder.stop()
            reader.stop()
            executor.shutdown(wait=False)
            with self.lock:
                self.running = False


class CameraStreamHub:
    """Registry of active CameraStreamWorker singletons."""

    _instance = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._workers: dict[int, CameraStreamWorker] = {}
        self._workers_lock = threading.Lock()

    @classmethod
    def get_hub(cls) -> "CameraStreamHub":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def get_or_create(
        self,
        camera_id: int,
        camera_name: str,
        video_source: str,
        counting_line: list[list[float]],
        exclusion_zones: list[list[tuple[float, float]]],
    ) -> CameraStreamWorker:
        with self._workers_lock:
            worker = self._workers.get(camera_id)
            if worker is None or not worker.is_healthy():
                worker = CameraStreamWorker(
                    camera_id=camera_id,
                    camera_name=camera_name,
                    video_source=video_source,
                    counting_line=counting_line,
                    exclusion_zones=exclusion_zones,
                )
                self._workers[camera_id] = worker
            else:
                worker.counting_line = counting_line
                worker.exclusion_zones = exclusion_zones
            return worker


def _create_placeholder_jpeg(text: str = "Menghubungkan ke CCTV...") -> bytes:
    img = np.zeros((360, 640, 3), dtype=np.uint8)
    img[:] = (18, 24, 20)  # Dark slate background matching UI
    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = 0.65
    thickness = 1
    (tw, th), _ = cv2.getTextSize(text, font, font_scale, thickness)
    tx = (640 - tw) // 2
    ty = (360 + th) // 2
    cv2.putText(img, text, (tx, ty), font, font_scale, (201, 242, 96), thickness, cv2.LINE_AA)
    ret, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes() if ret else b""


LOADING_JPEG = _create_placeholder_jpeg("Menghubungkan ke CCTV...")


def _resolve_worker_for_camera(camera: Camera, video_source: str) -> CameraStreamWorker:
    exclusion_zones = CAMERA_EXCLUSION_ZONES.get(camera.id, [])
    if not exclusion_zones and camera.name:
        lower_name = camera.name.lower()
        if "masjid agung" in lower_name:
            exclusion_zones = CAMERA_EXCLUSION_ZONES.get(4, [])
        elif "charitas" in lower_name:
            exclusion_zones = CAMERA_EXCLUSION_ZONES.get(1, [])
        elif "angkatan 45" in lower_name:
            exclusion_zones = CAMERA_EXCLUSION_ZONES.get(5, [])

    counting_line = camera.counting_line or [[0.1, 0.55], [0.9, 0.55]]
    hub = CameraStreamHub.get_hub()
    return hub.get_or_create(
        camera_id=camera.id,
        camera_name=camera.name or "",
        video_source=video_source,
        counting_line=counting_line,
        exclusion_zones=exclusion_zones,
    )


def _resolve_camera_video_source(camera: Camera) -> str:
    if camera.stream_type == "hls" and camera.stream_url:
        return camera.stream_url
    video_path = PROJECT_ROOT / "vision" / "samples" / "traffic.mp4"
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Video sample not found")
    return str(video_path)


async def _generate_video_stream(camera: Camera, video_source: str, request: Request | None = None):
    worker = _resolve_worker_for_camera(camera, video_source)
    worker.add_client("mjpeg")
    last_sent_frame_id = -1

    try:
        # Immediately yield a loading frame within 5ms so the browser connection never times out
        first_frame = worker.latest_jpeg or LOADING_JPEG
        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n"
            + f"Content-Length: {len(first_frame)}\r\n\r\n".encode("ascii")
            + first_frame
            + b"\r\n"
        )
        last_sent_time = time.monotonic()

        while True:
            if request is not None and await request.is_disconnected():
                break
            if not worker.is_healthy():
                break

            now = time.monotonic()
            current_fid = worker.frame_id
            latest_bytes = worker.latest_jpeg

            # Yield new frame as soon as generated by worker (instant zero-delay delivery)
            if latest_bytes is not None and current_fid != last_sent_frame_id:
                last_sent_frame_id = current_fid
                last_sent_time = now
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(latest_bytes)}\r\n\r\n".encode("ascii")
                    + latest_bytes
                    + b"\r\n"
                )
            elif now - last_sent_time >= 1.0:
                # Keep-alive heartbeat every 1s to prevent browser connection timeout
                last_sent_time = now
                frame_to_send = latest_bytes or LOADING_JPEG
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame_to_send)}\r\n\r\n".encode("ascii")
                    + frame_to_send
                    + b"\r\n"
                )

            await asyncio.sleep(0.015)
    finally:
        worker.remove_client("mjpeg")


async def _generate_fmp4_stream(camera: Camera, video_source: str, request: Request | None = None):
    worker = _resolve_worker_for_camera(camera, video_source)
    worker.add_client("h264")
    encoder = worker.h264_encoder

    try:
        # Wait up to 8s for encoder to emit ftyp+moov init segment
        wait_start = time.monotonic()
        init_seg: bytes | None = None
        while time.monotonic() - wait_start < 8.0:
            if request is not None and await request.is_disconnected():
                return
            if not worker.is_healthy():
                return
            init_seg = encoder.init_segment
            if init_seg is not None:
                break
            await asyncio.sleep(0.05)

        if init_seg is None:
            return

        yield init_seg

        # Immediately send up to the latest 2 IDR-aligned fragments (~1.33s) for instant smooth startup
        last_seq = 0
        initial_frags: list[bytes] = []
        with encoder.condition:
            if encoder._fragments:
                recent = list(encoder._fragments)[-2:]
                for seq, frag in recent:
                    last_seq = seq
                    initial_frags.append(frag)
        for frag in initial_frags:
            yield frag

        while True:
            if request is not None and await request.is_disconnected():
                break
            if not worker.is_healthy():
                break

            to_send: list[bytes] = []
            with encoder.condition:
                # If encoder restarted (init changed), break so client reconnects cleanly with new moov
                if encoder.init_segment is not init_seg:
                    break
                newer = [(seq, frag) for seq, frag in encoder._fragments if seq > last_seq]
                if newer:
                    # If client fell behind by >2 fragments, jump to the latest IDR fragment to stay live
                    if len(newer) > 2:
                        newer = newer[-1:]
                    for seq, frag in newer:
                        last_seq = seq
                        to_send.append(frag)

            for frag in to_send:
                yield frag

            await asyncio.sleep(0.04)
    finally:
        worker.remove_client("h264")


@router.get("/{camera_id}/stream/video")
def stream_video(camera_id: int, request: Request, db: Session = Depends(get_db)):
    camera = get_camera_or_404(db, camera_id)
    video_source = _resolve_camera_video_source(camera)
    return StreamingResponse(
        _generate_video_stream(camera, video_source, request),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate, pre-check=0, post-check=0, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{camera_id}/stream/fmp4")
def stream_fmp4(camera_id: int, request: Request, db: Session = Depends(get_db)):
    if not HAS_FFMPEG:
        raise HTTPException(status_code=503, detail="H.264 encoder unavailable")
    camera = get_camera_or_404(db, camera_id)
    video_source = _resolve_camera_video_source(camera)
    return StreamingResponse(
        _generate_fmp4_stream(camera, video_source, request),
        media_type="video/mp4",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Accel-Buffering": "no",
        },
    )


def _fetch_camera_metadata(camera_id: int):
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            return None, [], None
        events = list(
            db.scalars(
                select(VehicleEvent)
                .where(VehicleEvent.camera_id == camera_id)
                .order_by(VehicleEvent.last_seen.desc())
                .limit(20)
            )
        )
        metrics = camera_metrics(db, camera)
        return camera, events, metrics


@router.websocket("/{camera_id}/stream/metadata")
async def stream_metadata(websocket: WebSocket, camera_id: int) -> None:
    """Send lightweight processed metadata; video frames are never persisted here."""
    await websocket.accept()
    try:
        while True:
            camera, events, metrics = await asyncio.to_thread(_fetch_camera_metadata, camera_id)
            if camera is None:
                await websocket.send_json({"error": "Camera not found"})
                await websocket.close(code=1008)
                return
            await websocket.send_json(
                {
                    "camera_id": camera_id,
                    "generated_at": datetime.now(UTC).isoformat(),
                    "traffic_status": metrics.traffic_status.value,
                    "active_metadata": [
                        {
                            "tracker_id": event.tracker_id,
                            "vehicle_type": event.vehicle_type,
                            "direction": event.direction,
                            "last_seen": event.last_seen.isoformat(),
                        }
                        for event in events
                    ],
                }
            )
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        return
