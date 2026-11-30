#!/usr/bin/env python3
"""
Collects moving-traffic frames across Palembang CCTV HLS streams (day & night)
and generates YOLO-format pre-labeled dataset ready for fine-tuning YOLO11s.

Usage:
    .venv/bin/python training/scripts/collect_palembang_vehicle_dataset.py --frames-per-cam 80
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from vision.traffic_worker.tracking import YoloByteTrackProcessor

PALEMBANG_STREAMS: dict[str, str] = {
    "cam1_charitas": "https://stream.palembang.go.id/cam8/index.m3u8",
    "cam2_polda": "https://stream.palembang.go.id/cam3/index.m3u8",
    "cam3_macan": "https://stream.palembang.go.id/cam4/index.m3u8",
    "cam4_masjid": "https://stream.palembang.go.id/cam9/index.m3u8",
    "cam5_angkatan45": "https://stream.palembang.go.id/cam5/index.m3u8",
    "cam6_samsat": "https://stream.palembang.go.id/cam21/index.m3u8",
    "cam7_km12": "https://stream.palembang.go.id/cam13/index.m3u8",
    "cam8_puntikayu": "https://stream.palembang.go.id/cam14/index.m3u8",
}

# Exact COCO-compatible class IDs so the fine-tuned model is a 100% drop-in replacement
# for vision/traffic_worker/detection.py (VEHICLE_CLASSES) without any backend changes.
CLASS_MAP = {"car": 2, "motorcycle": 3, "bus": 5, "truck": 7}


def capture_cam_frames(name: str, url: str, target_saved: int, out_dir: Path, model_path: str) -> int:
    img_dir = out_dir / "images" / "train"
    lbl_dir = out_dir / "labels" / "train"
    img_dir.mkdir(parents=True, exist_ok=True)
    lbl_dir.mkdir(parents=True, exist_ok=True)

    proc = YoloByteTrackProcessor(model_path, confidence=0.12, device="cpu")
    bg = cv2.createBackgroundSubtractorMOG2(history=120, varThreshold=40, detectShadows=False)
    cmd = [
        "ffmpeg", "-loglevel", "error",
        "-user_agent", "Mozilla/5.0",
        "-rw_timeout", "8000000",
        "-live_start_index", "-3",
        "-i", url,
        "-an", "-vf", "fps=2,scale=640:360",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    frame_bytes = 640 * 360 * 3
    saved = 0
    seen = 0
    ts_tag = time.strftime("%Y%m%d_%H%M%S")
    try:
        while saved < target_saved and seen < target_saved * 6:
            buf = bytearray()
            while len(buf) < frame_bytes:
                chunk = p.stdout.read(frame_bytes - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
            if len(buf) < frame_bytes:
                break
            seen += 1
            frame = np.frombuffer(buf, dtype=np.uint8).reshape((360, 640, 3)).copy()
            tracks = proc.process(frame)
            moving = [t for t in tracks if t.has_moved and not t.is_stationary]

            # Also keep frames where road motion occurred even if YOLO missed a night motorcycle,
            # so hard-negative / missed-motorcycle samples are included for labeling!
            mask = bg.apply(cv2.cvtColor(frame[70:325, :], cv2.COLOR_BGR2GRAY))
            motion_pixels = int(np.count_nonzero(mask > 200)) if seen > 15 else 0
            if not moving and motion_pixels < 350:
                continue

            stem = f"{name}_{ts_tag}_{saved:04d}"
            cv2.imwrite(str(img_dir / f"{stem}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
            lines = []
            for t in moving:
                cls_idx = CLASS_MAP.get(t.vehicle_type)
                if cls_idx is None:
                    continue
                x1, y1, x2, y2 = t.bounding_box
                cx = max(0.0, min(1.0, ((x1 + x2) / 2.0) / 640.0))
                cy = max(0.0, min(1.0, ((y1 + y2) / 2.0) / 360.0))
                bw = max(0.0, min(1.0, (x2 - x1) / 640.0))
                bh = max(0.0, min(1.0, (y2 - y1) / 360.0))
                lines.append(f"{cls_idx} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}")
            (lbl_dir / f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            saved += 1
    finally:
        p.kill()
        p.wait()
    print(f"[{name}] saved {saved} moving-traffic frames (scanned {seen})")
    return saved


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frames-per-cam", type=int, default=60)
    parser.add_argument("--out", type=str, default=str(PROJECT_ROOT / "datasets" / "palembang_vehicles"))
    parser.add_argument("--model", type=str, default=str(PROJECT_ROOT / "yolo11s_openvino_model"))
    args = parser.parse_args()

    out_dir = Path(args.out)
    total = 0
    for name, url in PALEMBANG_STREAMS.items():
        total += capture_cam_frames(name, url, args.frames_per_cam, out_dir, args.model)

    yaml_text = (
        f"path: {out_dir}\n"
        "train: images/train\n"
        "val: images/train\n"
        "names:\n"
        "  0: person\n"
        "  1: bicycle\n"
        "  2: car\n"
        "  3: motorcycle\n"
        "  4: unused_4\n"
        "  5: bus\n"
        "  6: unused_6\n"
        "  7: truck\n"
    )
    (out_dir / "data.yaml").write_text(yaml_text, encoding="utf-8")
    print(f"Done! Collected {total} pre-labeled frames at {out_dir}")


if __name__ == "__main__":
    main()
