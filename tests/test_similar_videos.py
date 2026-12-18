"""Similar videos: the same clip re-encoded or resized, found by length + frames at five points."""

import shutil
import subprocess

import numpy as np
import pytest
from conftest import make_drive, present, write

from mediasweep.core.cache import HashCache
from mediasweep.core.dupes import similar_videos as sv
from mediasweep.core.dupes.rules import LastCopyError, validate_selection
from mediasweep.core.scanner import scan

needs_ffmpeg = pytest.mark.skipif(not sv.available(), reason="ffmpeg not installed")


# Fake "videos": the file says which clip it is, how long, and how noisy this encode is ("clip:seconds:noise:w:h").
def _parse(path):
    clip, secs, noise, w, h = open(path).read().split(":")
    return int(clip), float(secs), int(noise), int(w), int(h)


def fake_probe(path):
    _, secs, _, w, h = _parse(path)
    return secs, w, h


def fake_grab(calls):
    def grab(path, at):
        clip, secs, noise, _, _ = _parse(path)
        calls.append((path, round(at, 2)))
        if clip < 0:
            return bytes(sv.GRAB * sv.GRAB * 3)            # a black video
        rng = np.random.default_rng(clip * 1000 + int(at / secs * 10))   # the same moment looks the same
        img = rng.integers(0, 256, (8, 8, 3)).repeat(4, 0).repeat(4, 1).astype(np.int16)
        img += np.random.default_rng(noise).integers(-noise, noise + 1, img.shape) if noise else 0
        return np.clip(img, 0, 255).astype(np.uint8).tobytes()
    return grab


@pytest.fixture
def videos(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Videos")
    v = root / "Videos"
    write(v / "beach.mp4", "1:42.0:0:1920:1080")            # the original
    write(v / "beach-whatsapp.mp4", "1:42.3:6:848:480")     # re-encoded, smaller, a little longer
    write(v / "other-42s.mp4", "2:42.1:0:1920:1080")        # another clip of the same length
    write(v / "long.mkv", "1:90.0:0:1920:1080")             # same start, different length: not a copy
    write(v / "black-a.mp4", "-1:10.0:0:640:480")           # too plain to compare
    write(v / "black-b.mp4", "-1:10.0:0:640:480")
    write(v / "tiny.mp4", "3:0.4:0:640:480")                # under a second
    write(root / "notes.txt", "not a video")
    return root, d


def test_finds_reencoded_copy_and_ranks_best_first(videos):
    root, d = videos
    calls = []
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], None, drive_present=present,
                                 prober=fake_probe, grabber=fake_grab(calls), workers=2)
    assert [[f.path.rsplit("/", 1)[1] for f in g.files] for g in res.groups] == [["beach.mp4", "beach-whatsapp.mp4"]]
    g = res.groups[0]
    assert g.kind == "similar" and sv.is_video_group(g)
    assert g.files[0].details.startswith("1080p · 0:42 · ")
    assert g.files[1].details.startswith("480p · 0:42 · ")
    assert res.skipped == 1                                   # tiny.mp4
    # frames only for videos with a partner of about the same length: never long.mkv or tiny.mp4
    per_file = {}
    for p, _ in calls:
        per_file[p.rsplit("/", 1)[1]] = per_file.get(p.rsplit("/", 1)[1], 0) + 1
    # first look (middle frame) for every candidate; the rest only where the middle frames could match.
    # other-42s.mp4 has the same length but a different middle: one frame. Plain black ones can't be told apart
    # by one frame, so they get the closer look (and still don't match: too plain).
    assert per_file == {"beach.mp4": 5, "beach-whatsapp.mp4": 5, "other-42s.mp4": 1, "black-a.mp4": 5,
                        "black-b.mp4": 5}
    with pytest.raises(LastCopyError):
        validate_selection(g, {f.path for f in g.files})   # never both: the last-copy guard


def test_cache_means_no_ffmpeg_second_time_and_change_refreshes(videos):
    root, d = videos
    cache = HashCache()
    entries = scan([str(root)], [d], []).entries
    first, again = [], []
    sv.find_similar_videos(entries, [d], cache, prober=fake_probe, grabber=fake_grab(first), drive_present=present)
    probes = []
    res = sv.find_similar_videos(entries, [d], cache, drive_present=present, grabber=fake_grab(again),
                                 prober=lambda p: probes.append(p) or fake_probe(p))
    assert first and not again and not probes and len(res.groups) == 1
    write(root / "Videos" / "beach-whatsapp.mp4", "2:42.3:6:848:480 ")   # now it's a different clip
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], cache, prober=fake_probe,
                                 grabber=fake_grab(again), drive_present=present)
    names = [p.rsplit("/", 1)[1] for p, _ in again]
    # the changed file is read again in full; other-42s.mp4 now could match, so it gets the four frames it
    # didn't have (its cached middle frame is reused)
    assert names.count("beach-whatsapp.mp4") == len(sv.POSITIONS) and names.count("other-42s.mp4") == 4
    assert set(names) == {"beach-whatsapp.mp4", "other-42s.mp4"}
    assert [len(g.files) for g in res.groups] == [2]          # it now pairs with other-42s.mp4
    assert {f.path.rsplit("/", 1)[1] for f in res.groups[0].files} == {"beach-whatsapp.mp4", "other-42s.mp4"}
    cache.close()


def test_compare_rules():
    def frames(hashes, detail=None, colour=0):
        detail = detail or [True] * len(hashes)
        return b"".join(sv._FRAME.pack(h, dt, bytes([colour]) * 27) for h, dt in zip(hashes, detail))

    a = frames([0, 0, 0, 0, 0])
    assert sv.compare(a, frames([0b11, 0b1, 0, 0, 0]), 8) == 1
    assert sv.compare(a, frames([0, 0, 0, 0, (1 << 20) - 1]), 8) == 0        # one frame may differ (a fade)
    assert sv.compare(a, frames([0, 0, 0, (1 << 20) - 1, (1 << 20) - 1]), 8) is None
    assert sv.compare(a, frames([0] * 5, [True, True, False, False, False]), 8) is None   # too few with detail
    assert sv.compare(a, frames([0] * 5, colour=200), 8) is None              # same shapes, other colours
    assert sv.same_length(42.0, 42.4) and not sv.same_length(42.0, 42.6)
    assert sv.same_length(600.0, 605.0) and not sv.same_length(600.0, 607.0)


@needs_ffmpeg
def test_real_reencode_found_and_other_clip_not(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1")
    v = root / "Videos"
    v.mkdir(parents=True)
    run = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    subprocess.run(run + ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6", "-pix_fmt", "yuv420p",
                          str(v / "clip.mp4")], check=True)
    subprocess.run(run + ["-i", str(v / "clip.mp4"), "-vf", "scale=320:-2", "-crf", "35", str(v / "clip-small.mp4")],
                   check=True)
    subprocess.run(run + ["-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=25", "-t", "6", "-pix_fmt", "yuv420p",
                          str(v / "fractal.mp4")], check=True)
    before = {p: p.read_bytes() for p in v.iterdir()}
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], HashCache(), drive_present=present)
    assert [sorted(f.path.rsplit("/", 1)[1] for f in g.files) for g in res.groups] == [["clip-small.mp4", "clip.mp4"]]
    assert res.groups[0].files[0].path.endswith("/clip.mp4")      # more pixels first
    assert {p: p.read_bytes() for p in v.iterdir()} == before      # read-only
    assert shutil.which("ffmpeg")


@needs_ffmpeg
@pytest.mark.ui
def test_scan_job_shows_video_groups_with_photos(qtbot, tmp_path):
    from mediasweep.core.config import Config
    from mediasweep.core.scanner import ScanControl
    from mediasweep.ui.main_window import MainWindow
    from mediasweep.ui.workers import DuplicateScanJob

    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1")
    (root / "Videos").mkdir(parents=True)
    run = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    subprocess.run(run + ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=4", "-pix_fmt", "yuv420p",
                          str(root / "Videos" / "a.mp4")], check=True)
    subprocess.run(run + ["-i", str(root / "Videos" / "a.mp4"), "-vf", "scale=320:-2", str(root / "Videos" / "b.mkv")],
                   check=True)
    job = DuplicateScanJob([str(root)], [d], [], 1, ScanControl(), similar=True, similar_videos=True)
    got = []
    job.signals.finished.connect(lambda s, r: got.append(r))
    job.run()
    res = got[0].similar
    assert [sv.noun(g) for g in res.groups] == ["videos"]

    cfg = Config()
    w = MainWindow(cfg)
    qtbot.addWidget(w)
    assert w.opt_videos.isEnabled() and not w.opt_videos.isChecked()    # off until asked for
    w.opt_videos.setChecked(True)
    assert Config.load().find_similar_videos
    w.similar.set_drives([d])
    w.similar.set_result(res)
    w.similar.set_mode("list")
    assert w.similar.tree.topLevelItem(0).text(0).startswith("2 similar videos")
    assert w.dup_tabs.tabText(1) == "Similar photos && videos"


def test_shape_and_first_look_save_work(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1")
    write(root / "land.mp4", "5:30.0:0:1920:1080")
    write(root / "portrait.mp4", "5:30.0:0:1080:1920")       # same clip turned upright: a different video
    write(root / "copy.mp4", "5:30.2:4:1280:720")              # same clip, smaller
    write(root / "square.mp4", "6:30.1:0:1080:1080")           # same length, other shape: never decoded
    calls = []
    res = sv.find_similar_videos(scan([str(root)], [d], []).entries, [d], HashCache(), drive_present=present,
                                 prober=fake_probe, grabber=fake_grab(calls), workers=3)
    assert [sorted(f.path.rsplit("/", 1)[1] for f in g.files) for g in res.groups] == [["copy.mp4", "land.mp4"]]
    taken = [p.rsplit("/", 1)[1] for p, _ in calls]
    assert "square.mp4" not in taken and "portrait.mp4" not in taken   # no partner of its shape
    assert taken.count("land.mp4") == taken.count("copy.mp4") == len(sv.POSITIONS)
    # the first look's middle frame is reused, not taken twice
    assert sorted(round(t / 30.0, 1) for p, t in calls if p.endswith("/land.mp4")) == list(sv.POSITIONS)


def test_first_look_gate():
    def one(h, detail=True, colour=0):
        return sv._FRAME.pack(h, detail, bytes([colour]) * 27)

    assert sv.maybe_alike(one(0), one((1 << 12) - 1), 8)             # 12 bits off: could still be (gate 2 x 8)
    assert not sv.maybe_alike(one(0), one((1 << 20) - 1), 8)
    assert sv.maybe_alike(one(0), one((1 << 40) - 1, detail=False), 8)   # plain, same colour: can't rule out
    assert not sv.maybe_alike(one(0, detail=False), one(0, colour=200), 8)   # a blank frame vs a bright picture
    assert not sv.maybe_alike(one(0), one(0, colour=120), 8)
    assert sv.same_shape((1920, 1080), (848, 480)) and not sv.same_shape((1920, 1080), (1080, 1920))
    assert sv.same_shape((0, 0), (1080, 1920))
    full = sv.fingerprint("x", 10.0, lambda p, t: bytes(sv.GRAB * sv.GRAB * 3))
    assert sv.is_full(full) and sv.middle_of(full) == full[2 * sv._FRAME.size:3 * sv._FRAME.size]


def test_lengths_read_several_at_once_and_cancel_stops_between_batches(tmp_path):
    import threading
    import time

    from mediasweep.core.scanner import Cancelled, ScanControl
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1")
    for i in range(40):
        write(root / f"clip{i:02}.mp4", f"{i + 10}:{10 + i * 5}.0:0:1920:1080")   # all different lengths
    lock, running, most, probed = threading.Lock(), [0], [0], []

    def slow_probe(path):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.02)
        with lock:
            running[0] -= 1
            probed.append(path)
        return fake_probe(path)

    entries = scan([str(root)], [d], []).entries
    res = sv.find_similar_videos(entries, [d], None, drive_present=present, prober=slow_probe,
                                 grabber=fake_grab([]), workers=4)
    assert most[0] == 4 and len(probed) == 40 and not res.groups     # no two the same length: nothing decoded

    control, seen = ScanControl(), []

    def stop_after_first(p):
        seen.append(p.done)
        control.cancel()
    probed.clear()
    with pytest.raises(Cancelled):
        sv.find_similar_videos(entries, [d], None, control=control, progress=stop_after_first, drive_present=present,
                               prober=slow_probe, grabber=fake_grab([]), workers=4)
    assert seen == [16] and len(probed) == 16     # one batch (4 workers x 4), then Cancel took effect


def test_unplugged_drive_while_reading_lengths(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    da, db = make_drive(a, "DISK-A"), make_drive(b, "DISK-B")
    write(a / "beach.mp4", "1:42.0:0:1920:1080")
    write(a / "beach-small.mp4", "1:42.2:5:848:480")
    for i in range(3):
        write(b / f"x{i}.mp4", f"1:42.{i}:0:1920:1080")
    entries = scan([str(a), str(b)], [da, db], []).entries
    shutil.rmtree(b)                                                   # DISK-B pulled out after the file scan
    cache = HashCache()
    res = sv.find_similar_videos(entries, [da, db], cache, prober=fake_probe, grabber=fake_grab([]), workers=3,
                                 drive_present=lambda d: d.uuid != "DISK-B")
    assert res.stale_drives == {"DISK-B"}
    assert [sorted(f.entry.drive_uuid for f in g.files) for g in res.groups] == [["DISK-A", "DISK-A"]]
    # nothing about DISK-B's files was cached, so they're read again once it's back
    assert all(cache.lookup_vhash("DISK-B", e.relpath, e.size, e.mtime_ns) is False
               for e in entries if e.drive_uuid == "DISK-B")
    cache.close()
