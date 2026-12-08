import io
import struct
import time
from types import SimpleNamespace

import numpy as np
import pytest

from app.api.cameras import HAS_FFMPEG, LiveH264Encoder


def _make_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def test_live_h264_encoder_parses_mp4_init_and_fragments():
    ftyp = _make_box(b"ftyp", b"isom\x00\x00\x02\x00")
    moov = _make_box(b"moov", b"mock-moov-data")
    moof1 = _make_box(b"moof", b"frag-1-header")
    mdat1 = _make_box(b"mdat", b"frag-1-payload")
    moof2 = _make_box(b"moof", b"frag-2-header")
    mdat2 = _make_box(b"mdat", b"frag-2-payload")

    stream = io.BytesIO(ftyp + moov + moof1 + mdat1 + moof2 + mdat2)
    encoder = LiveH264Encoder(width=640, height=360, fps=15)
    encoder.running = True
    encoder._read_boxes_loop(SimpleNamespace(stdout=stream))

    assert encoder.init_segment == ftyp + moov
    assert encoder.frag_seq == 2
    assert encoder.latest_fragment == moof2 + mdat2
    assert list(encoder._fragments) == [(1, moof1 + mdat1), (2, moof2 + mdat2)]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_live_h264_encoder_real_ffmpeg_emits_init_and_fragment():
    encoder = LiveH264Encoder(width=320, height=180, fps=10)
    assert encoder.start() is True
    try:
        frame = np.zeros((180, 320, 3), dtype=np.uint8)
        for i in range(25):
            frame[:, :, 1] = (i * 10) % 255
            encoder.write_frame(frame)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if encoder.init_segment is not None and encoder.frag_seq >= 1:
                break
            time.sleep(0.05)

        assert encoder.init_segment is not None
        assert b"ftyp" in encoder.init_segment
        assert b"moov" in encoder.init_segment
        assert b"avcC" in encoder.init_segment
        assert encoder.frag_seq >= 1
        assert encoder.latest_fragment is not None
        assert b"moof" in encoder.latest_fragment
        assert b"mdat" in encoder.latest_fragment
    finally:
        encoder.stop()


def test_stream_fmp4_missing_camera_returns_404_or_503(client):
    response = client.get("/api/cameras/999999/stream/fmp4")
    assert response.status_code in (404, 503)
