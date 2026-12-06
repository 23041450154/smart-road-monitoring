import time
from unittest.mock import MagicMock
from vision.traffic_worker.tracking import (
    _compatible_classes,
    _calculate_match_cost,
    _nms,
    Track,
    TrafficFlowMeter,
    LineCrossingCounter,
    YoloByteTrackProcessor,
)

def test_compatible_classes():
    assert _compatible_classes("car", "car") is True
    assert _compatible_classes("car", "truck") is True
    assert _compatible_classes("car", "bus") is True
    assert _compatible_classes("motorcycle", "motorcycle") is True
    # Large car/bus vs motorcycle should be rejected
    assert _compatible_classes("motorcycle", "car", area1=2500, area2=2500) is False
    assert _compatible_classes("motorcycle", "truck", area1=2500, area2=2500) is False
    # Distant / small vehicles (area < 1600 px) allow motorcycle <-> car cross-class matching
    assert _compatible_classes("motorcycle", "car", area1=400, area2=500) is True

def test_nms_class_isolation():
    # Motorcycle (cls=3) and Car (cls=2) side by side with IoU > 0.50
    b_car = [100.0, 100.0, 160.0, 150.0]
    b_motor = [110.0, 105.0, 155.0, 145.0] # heavy overlap
    boxes = [b_car, b_motor]
    scores = [0.85, 0.70]
    classes = [2, 3]
    keep = _nms(boxes, scores, classes, iou_thresh=0.50)
    # Both must be kept because they belong to different class groups!
    assert len(keep) == 2
    assert 0 in keep and 1 in keep

    # Rider (cls=0) and Motorcycle (cls=3) on the same bike with IoU > 0.50
    classes_same_bike = [0, 3]
    keep_bike = _nms(boxes, scores, classes_same_bike, iou_thresh=0.50)
    # Only the higher confidence one is kept
    assert len(keep_bike) == 1
    assert keep_bike == [0]

def test_calculate_match_cost_linear_motion():
    now = time.monotonic()
    # Large car moving east at 150 px/sec
    track_info = {
        "type": "car",
        "box": [100.0, 200.0, 180.0, 260.0],
        "center": (140.0, 230.0),
        "velocity_sec": (150.0, 0.0),
        "last_seen": now - 0.15,
    }
    det_box_matched = [132.0, 200.0, 212.0, 260.0]
    cost = _calculate_match_cost(det_box_matched, "car", track_info, now)
    assert cost < 0.45, f"Expected low cost for continuing trajectory, got {cost}"

    # Reverse motion should be rejected
    det_box_reverse = [80.0, 200.0, 160.0, 260.0]
    cost_rev = _calculate_match_cost(det_box_reverse, "car", track_info, now)
    assert cost_rev == float("inf"), "Reverse motion should be rejected"

def test_motorcycle_sharp_turn_matching():
    now = time.monotonic()
    # Motorcycle turning in roundabout
    track_info = {
        "type": "motorcycle",
        "box": [200.0, 200.0, 230.0, 240.0],
        "center": (215.0, 220.0),
        "velocity_sec": (80.0, 40.0),
        "last_seen": now - 0.12,
    }
    # Turning box ~35 px away
    det_box_turn = [225.0, 215.0, 255.0, 255.0]
    cost = _calculate_match_cost(det_box_turn, "motorcycle", track_info, now)
    assert cost <= 0.72, f"Motorcycle turning cost should be matched, got {cost}"

def test_line_crossing_counter_with_stable_id():
    counter = LineCrossingCounter([[0.0, 0.5], [1.0, 0.5]])
    t1 = Track(
        tracker_id="vehicle_247",
        vehicle_type="car",
        confidence=0.9,
        bounding_box=[100.0, 150.0, 160.0, 190.0],
    )
    res1 = counter.update(t1, 640, 400)
    assert res1 is None

    t2 = Track(
        tracker_id="vehicle_247",
        vehicle_type="car",
        confidence=0.9,
        bounding_box=[100.0, 210.0, 160.0, 250.0],
    )
    res2 = counter.update(t2, 640, 400)
    assert res2 in ("A_TO_B", "B_TO_A")

    res3 = counter.update(t2, 640, 400)
    assert res3 is None

class MockTensor:
    def __init__(self, val):
        self._val = val
    def tolist(self):
        return self._val

class MockBox:
    def __init__(self, xyxy, conf, cls_val):
        self.xyxy = [MockTensor(xyxy)]
        class ConfItem:
            def item(self): return conf
        class ClsItem:
            def item(self): return cls_val
        self.conf = ConfItem()
        self.cls = ClsItem()

class MockBoxes:
    def __init__(self, boxes, ids):
        self._boxes = boxes
        self.id = MagicMock()
        self.id.tolist.return_value = ids
    def __len__(self):
        return len(self._boxes)
    def __iter__(self):
        return iter(self._boxes)

class MockResult:
    def __init__(self, boxes, ids):
        self.boxes = MockBoxes(boxes, ids)

def test_bytetrack_id_switch_retained():
    processor = YoloByteTrackProcessor.__new__(YoloByteTrackProcessor)
    processor.confidence = 0.10
    processor.device = "cpu"
    processor.exclusion_zones = []
    processor._next_id = 1
    processor._active_tracks = {}
    processor._bytetrack_remap = {}
    processor._reid_memory_seconds = 2.5
    processor._tracker_cfg = "bytetrack.yaml"
    processor.model = MagicMock()

    frame_dummy = MagicMock()
    frame_dummy.shape = (360, 640, 3)
    b1 = MockBox([100.0, 200.0, 160.0, 250.0], 0.85, 2)
    res1 = MockResult([b1], [247])
    processor.model.track.return_value = [res1]

    tracks1 = processor.process(frame_dummy)
    assert len(tracks1) == 1
    assert tracks1[0].tracker_id == "vehicle_247"

    time.sleep(0.05)
    b2 = MockBox([130.0, 200.0, 190.0, 250.0], 0.85, 2)
    res2 = MockResult([b2], [250])
    processor.model.track.return_value = [res2]

    tracks2 = processor.process(frame_dummy)
    assert len(tracks2) == 1
    assert tracks2[0].tracker_id == "vehicle_247", f"Expected vehicle_247, got {tracks2[0].tracker_id}"
    assert processor._bytetrack_remap[250] == "vehicle_247"

    b3 = MockBox([160.0, 200.0, 220.0, 250.0], 0.85, 2)
    res3 = MockResult([b3], [250])
    processor.model.track.return_value = [res3]

    tracks3 = processor.process(frame_dummy)
    assert len(tracks3) == 1
    assert tracks3[0].tracker_id == "vehicle_247"

def test_motorcycle_class_flicker_retains_consensus():
    processor = YoloByteTrackProcessor.__new__(YoloByteTrackProcessor)
    processor.confidence = 0.10
    processor.device = "cpu"
    processor.exclusion_zones = []
    processor._next_id = 1
    processor._active_tracks = {}
    processor._bytetrack_remap = {}
    processor._reid_memory_seconds = 2.5
    processor._tracker_cfg = "bytetrack.yaml"
    processor.model = MagicMock()

    frame_dummy = MagicMock()
    frame_dummy.shape = (360, 640, 3)

    # Frame 1: Detected as motorcycle
    b1 = MockBox([200.0, 150.0, 230.0, 190.0], 0.80, 3) # cls 3 = motorcycle
    res1 = MockResult([b1], [50])
    processor.model.track.return_value = [res1]
    tracks1 = processor.process(frame_dummy)
    assert tracks1[0].vehicle_type == "motorcycle"

    # Frame 2: YOLO temporarily predicts cls 2 (car)
    time.sleep(0.05)
    b2 = MockBox([215.0, 150.0, 245.0, 190.0], 0.65, 2) # cls 2 = car
    res2 = MockResult([b2], [50])
    processor.model.track.return_value = [res2]
    tracks2 = processor.process(frame_dummy)
    # Track ID must remain vehicle_50, and consensus type remains motorcycle!
    assert tracks2[0].tracker_id == "vehicle_50"
    assert tracks2[0].vehicle_type == "motorcycle"

    # Frame 3: ByteTrack drops ID due to acceleration, spawns native ID 55 as motorcycle
    time.sleep(0.05)
    b3 = MockBox([235.0, 150.0, 265.0, 190.0], 0.85, 3) # cls 3 = motorcycle
    res3 = MockResult([b3], [55])
    processor.model.track.return_value = [res3]
    tracks3 = processor.process(frame_dummy)
    assert tracks3[0].tracker_id == "vehicle_50"
    assert tracks3[0].vehicle_type == "motorcycle"

def test_allocate_id_cycles_cleanly():
    processor = YoloByteTrackProcessor.__new__(YoloByteTrackProcessor)
    processor._next_id = 1
    processor._active_tracks = {}

    # Preserves 1 <= nid <= 999
    assert processor._allocate_id(247) == "vehicle_247"
    assert processor._allocate_id(999) == "vehicle_999"

    # Cycles huge ByteTrack IDs (> 999)
    huge_id1 = processor._allocate_id(268242)
    assert huge_id1 == "vehicle_1"
    huge_id2 = processor._allocate_id(268243)
    assert huge_id2 == "vehicle_2"

    # None nid also allocates from cycle
    none_id = processor._allocate_id(None)
    assert none_id == "vehicle_3"


def _make_mock_processor():
    processor = YoloByteTrackProcessor.__new__(YoloByteTrackProcessor)
    processor.confidence = 0.10
    processor.device = "cpu"
    processor.exclusion_zones = []
    processor._next_id = 1
    processor._active_tracks = {}
    processor._bytetrack_remap = {}
    processor._reid_memory_seconds = 2.5
    processor._stationary_memory_seconds = 15.0
    processor._tracker_cfg = "bytetrack.yaml"
    processor.model = MagicMock()
    return processor


def test_pedestrian_person_only_ignored():
    processor = _make_mock_processor()
    frame_dummy = MagicMock()
    frame_dummy.shape = (360, 640, 3)

    # Standalone pedestrian walking across frame (cls=0, no motorcycle/bicycle)
    for step in range(4):
        x = 100.0 + step * 15.0
        box = MockBox([x, 150.0, x + 28.0, 230.0], 0.85, 0)
        processor.model.track.return_value = [MockResult([box], [10])]
        tracks = processor.process(frame_dummy)
        assert tracks == []


def test_rider_on_motorcycle_merged():
    processor = _make_mock_processor()
    frame_dummy = MagicMock()
    frame_dummy.shape = (360, 640, 3)

    rider_box = MockBox([200.0, 130.0, 230.0, 185.0], 0.85, 0)
    bike_box = MockBox([202.0, 165.0, 234.0, 210.0], 0.70, 3)
    processor.model.track.return_value = [MockResult([rider_box, bike_box], [11, 12])]

    tracks = processor.process(frame_dummy)
    assert len(tracks) == 1
    assert tracks[0].vehicle_type == "motorcycle"
    assert tracks[0].bounding_box == [200.0, 130.0, 234.0, 210.0]


def test_stopped_car_not_counted_and_marked_stationary():
    processor = _make_mock_processor()
    counter = LineCrossingCounter([[0.0, 0.5], [1.0, 0.5]])
    frame_dummy = MagicMock()
    frame_dummy.shape = (400, 640, 3)

    # Parked/stopped car sitting on the counting line (y=200) with +/- 3px bbox jitter
    jitters = [0.0, -2.0, 3.0, -1.0, 2.0]
    last_tracks = []
    for dy in jitters:
        box = MockBox([100.0, 180.0 + dy, 160.0, 220.0 + dy], 0.88, 2)
        processor.model.track.return_value = [MockResult([box], [77])]
        last_tracks = processor.process(frame_dummy)
        assert len(last_tracks) == 1
        assert counter.update(last_tracks[0], 640, 400) is None

    assert last_tracks[0].is_stationary is True


def test_implausible_and_low_conf_night_false_positives_filtered():
    processor = _make_mock_processor()
    frame_dummy = MagicMock()
    frame_dummy.shape = (360, 640, 3)

    # 1. Tiny roadside pole/sign (#8 style): 8x30 (bw < 10)
    tiny_pole = MockBox([600.0, 90.0, 608.0, 120.0], 0.45, 2)
    # 2. Thin horizontal striped median curb (#9 style): 90x12 (aspect > 4.5)
    thin_curb = MockBox([240.0, 160.0, 330.0, 172.0], 0.40, 2)
    # 3. Ultra-low-confidence night noise car (conf=0.11 < 0.15)
    noise_car = MockBox([100.0, 200.0, 160.0, 240.0], 0.11, 2)
    # 4. Valid night-time motorcycle (conf=0.16 >= 0.12, size 18x26)
    valid_moto = MockBox([350.0, 180.0, 368.0, 206.0], 0.16, 3)

    processor.model.track.return_value = [
        MockResult([tiny_pole, thin_curb, noise_car, valid_moto], [1, 2, 3, 4])
    ]
    tracks = processor.process(frame_dummy)
    assert len(tracks) == 1
    assert tracks[0].vehicle_type == "motorcycle"
    assert tracks[0].tracker_id == "vehicle_4"
    assert tracks[0].has_moved is False

    # Frame 2: Motorcycle moves 14px -> immediately confirmed as has_moved=True even at low night conf!
    moved_moto = MockBox([364.0, 180.0, 382.0, 206.0], 0.15, 3)
    processor.model.track.return_value = [MockResult([moved_moto], [4])]
    tracks2 = processor.process(frame_dummy)
    assert len(tracks2) == 1
    assert tracks2[0].tracker_id == "vehicle_4"
    assert tracks2[0].has_moved is True
    assert tracks2[0].is_stationary is False


def test_static_zone_suppresses_respawned_false_positive():
    processor = _make_mock_processor()
    frame_dummy = MagicMock()
    frame_dummy.shape = (360, 640, 3)

    # First, a static curb/parked object appears for 4 frames and gets marked stationary
    curb_box = [240.0, 160.0, 285.0, 190.0]
    for _ in range(4):
        processor.model.track.return_value = [
            MockResult([MockBox(curb_box, 0.35, 2)], [9])
        ]
        tracks = processor.process(frame_dummy)
    assert tracks[0].is_stationary is True

    # Even if ByteTrack drops ID 9 and respawns ID 99 at the exact same static spot,
    # it is immediately suppressed as stationary from frame 1!
    processor._active_tracks.clear()
    processor.model.track.return_value = [
        MockResult([MockBox(curb_box, 0.35, 2)], [99])
    ]
    respawned = processor.process(frame_dummy)
    assert len(respawned) == 1
    assert respawned[0].is_stationary is True


def test_large_static_barricade_with_box_jitter_never_marked_moved_or_counted():
    import numpy as np

    processor = _make_mock_processor()
    processor._prev_gray = None
    counter = LineCrossingCounter([[0.2, 0.78], [0.95, 0.78]])

    # Identical static background frame (no pixel movement inside barricade area)
    static_frame = np.full((360, 640, 3), 80, dtype=np.uint8)
    # Draw static white barricade pattern at bottom-right
    static_frame[235:335, 430:635] = 210

    # YOLO box edges wobble by ~25px across frames on the 200px-wide static barricade
    wobble_boxes = [
        [430.0, 235.0, 590.0, 325.0],
        [440.0, 240.0, 635.0, 338.0],
        [435.0, 238.0, 620.0, 330.0],
        [432.0, 236.0, 610.0, 328.0],
    ]
    last_tracks = []
    for box in wobble_boxes:
        processor.model.track.return_value = [MockResult([MockBox(box, 0.62, 7)], [2])]
        last_tracks = processor.process(static_frame)
        assert len(last_tracks) == 1
        assert last_tracks[0].has_moved is False
        assert counter.update(last_tracks[0], 640, 360) is None

    assert last_tracks[0].is_stationary is True


def test_swaying_bush_headlight_sweep_revoked_and_suppressed():
    import numpy as np

    processor = _make_mock_processor()
    processor._prev_gray = None

    bush_box = [306.0, 80.0, 354.0, 112.0]
    # Simulate passing car headlights brightening the bush on frame 2, then darkening again
    brightness_levels = [60, 120, 65, 62]
    last_tracks = []
    for luma in brightness_levels:
        frame = np.full((360, 640, 3), 50, dtype=np.uint8)
        frame[80:112, 306:354] = luma
        # Low-confidence bush falsely labeled as car (conf=0.25)
        processor.model.track.return_value = [MockResult([MockBox(bush_box, 0.25, 2)], [32])]
        last_tracks = processor.process(frame)
        assert last_tracks[0].has_moved is False

    assert last_tracks[0].is_stationary is True


def test_traffic_flow_meter_ignores_static_and_resets():
    meter = TrafficFlowMeter()
    tracks = [
        # Static barricade / parked object: has_moved=False -> must be ignored
        Track(
            tracker_id="vehicle_1",
            vehicle_type="car",
            confidence=0.8,
            bounding_box=[10.0, 10.0, 50.0, 50.0],
            velocity=(0.0, 0.0),
            is_stationary=True,
            has_moved=False,
        ),
        # Moving car at 60 px/sec (velocity step is px per 0.1s -> 6.0)
        Track(
            tracker_id="vehicle_2",
            vehicle_type="car",
            confidence=0.9,
            bounding_box=[100.0, 100.0, 160.0, 150.0],
            velocity=(6.0, 0.0),
            is_stationary=False,
            has_moved=True,
        ),
        # Crawling motorcycle in queue at 10 px/sec (velocity=1.0 -> < 18 px/s stopped threshold)
        Track(
            tracker_id="vehicle_3",
            vehicle_type="motorcycle",
            confidence=0.85,
            bounding_box=[200.0, 120.0, 225.0, 160.0],
            velocity=(1.0, 0.0),
            is_stationary=False,
            has_moved=True,
        ),
    ]

    meter.update(tracks, frame_width=640)
    avg_spd, avg_occ, stopped_ratio = meter.snapshot_and_reset()
    assert avg_spd == 35.0
    assert avg_occ == 2.0
    assert stopped_ratio == 0.5

    # Buffers must be reset after snapshot_and_reset()
    assert meter.snapshot_and_reset() == (None, None, None)


def test_all_palembang_camera_homographies_are_invertible_and_accurate():
    from vision.traffic_worker.speed import (
        CAMERA_SPEED_CALIBRATIONS,
        compute_homography,
        project_point,
    )

    assert set(CAMERA_SPEED_CALIBRATIONS.keys()) == {1, 2, 3, 4, 5, 6, 7, 8}
    for cam_id, cal in CAMERA_SPEED_CALIBRATIONS.items():
        h = compute_homography(cal.src_norm, cal.dst_meters)
        assert h is not None, f"Homography failed for camera {cam_id}"
        for (u, v), (exp_x, exp_y) in zip(cal.src_norm, cal.dst_meters, strict=True):
            pt = project_point(h, u, v)
            assert pt is not None, f"Projection failed for camera {cam_id}"
            assert abs(pt[0] - exp_x) < 1e-4
            assert abs(pt[1] - exp_y) < 1e-4


def test_speed_estimator_calibrated_kmh_and_stationary():
    from vision.traffic_worker.speed import (
        CAMERA_SPEED_CALIBRATIONS,
        VehicleSpeedEstimator,
        compute_homography,
        project_point,
    )

    # Camera #7 (KM 12): move a car at constant 36.0 km/h (10 m/s) in world space along the road (0..24m in 2.4s)
    cal = CAMERA_SPEED_CALIBRATIONS[7]
    h_inv = compute_homography(cal.dst_meters, cal.src_norm)
    assert h_inv is not None

    est = VehicleSpeedEstimator(camera_id=7, window_seconds=1.0, min_dt=0.25)
    fw, fh = 640, 360
    speeds: list[float] = []
    for step in range(13):
        t = step * 0.2  # 0.0s .. 2.4s -> y_m = 10.0 * t (36.0 km/h)
        y_m = 10.0 * t
        img_pt = project_point(h_inv, 3.75, y_m)
        assert img_pt is not None
        cx, bottom = img_pt[0] * fw, img_pt[1] * fh
        box = [cx - 20, bottom - 30, cx + 20, bottom]
        spd = est.update("vehicle_10", box, "car", fw, fh, t, is_stationary=False)
        if spd is not None:
            speeds.append(spd)

    assert speeds, "Expected speed readings after warm-up"
    assert all(34.5 <= s <= 37.5 for s in speeds), f"Expected ~36 km/h, got {speeds}"

    # Stationary vehicle immediately reports 0.0 km/h
    stopped = est.update("vehicle_10", [100, 100, 140, 140], "car", fw, fh, 3.0, is_stationary=True)
    assert stopped == 0.0


def test_speed_estimator_fallback_and_flow_meter_kmh():
    from vision.traffic_worker.speed import VehicleSpeedEstimator

    # Uncalibrated camera uses bbox-scale fallback
    est = VehicleSpeedEstimator(camera_id=999, window_seconds=1.0, min_dt=0.25)
    fw, fh = 640, 360
    # Car with ~50px diag (~3.4m) moving 150px/s (~10.2 m/s -> ~36.7 km/h)
    spd = None
    for step in range(6):
        t = step * 0.15
        x = 50.0 + 150.0 * t
        box = [x, 200.0, x + 40.0, 230.0]
        spd = est.update("vehicle_7", box, "car", fw, fh, t)

    assert spd is not None
    assert 25.0 <= spd <= 50.0

    # TrafficFlowMeter aggregates speed_kmh independently while preserving 3-tuple return
    meter = TrafficFlowMeter()
    meter.update(
        [
            Track("vehicle_1", "car", 0.9, [0, 0, 40, 30], velocity=(4.0, 0.0), has_moved=True, speed_kmh=40.0),
            Track("vehicle_2", "motorcycle", 0.8, [50, 0, 70, 30], velocity=(2.0, 0.0), has_moved=True, speed_kmh=20.0),
        ],
        frame_width=640,
    )
    assert meter.current_avg_speed_kmh == 30.0
    meter.snapshot_and_reset()
    assert meter.last_avg_speed_kmh == 30.0






