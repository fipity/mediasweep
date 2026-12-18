import getpass
import os
import stat
import sys
import threading
from pathlib import Path

from mediasweep.core import applog


def _boom():
    raise FileNotFoundError(2, "No such file", f"{Path.home()}/Pictures/x.jpg")


def test_log_is_private_and_records_start():
    applog.setup("9.9.9", "Qt 6.x")
    assert stat.S_IMODE(os.stat(applog.log_dir()).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(applog.log_path()).st_mode) == 0o600
    assert "mediasweep 9.9.9 started" in applog.log_path().read_text()
    applog.setup("9.9.9")   # twice: still one handler, so no doubled lines
    applog.report("Traceback\nValueError: once")
    assert applog.log_path().read_text().count("ValueError: once") == 1


def test_redact_hides_home_user_and_secrets():
    home, user = str(Path.home()), getpass.getuser()
    text = (f"open {home}/Videos/a.mkv and /run/media/{user}/STICK/b.jpg and /media/{user}/X "
            "GET /3/search?api_key=abc123&query=x Authorization: Bearer eyJ.tok-en "
            "{'password': 'hunter2', 'token': \"t0k\"} " f"{home}other")
    out = applog.redact(text)
    assert home + "/" not in out and "~/Videos/a.mkv" in out
    assert "/run/media/<user>/STICK" in out and "/media/<user>/X" in out
    for secret in ("abc123", "eyJ.tok-en", "hunter2", "t0k"):
        assert secret not in out
    assert "query=x" in out
    assert f"{home}other" in out   # a different folder that merely starts the same is left alone


def test_report_gives_summary_details_and_stable_key():
    applog.setup("1.0")
    try:
        _boom()
    except OSError:
        rep = applog.report_exception(*sys.exc_info(), where="scanning", version="1.0")
    assert rep.summary.startswith("FileNotFoundError") and "~/Pictures/x.jpg" in rep.summary
    assert "mediasweep 1.0" in rep.details and "While: scanning" in rep.details
    assert str(Path.home()) + "/" not in rep.details
    assert rep.key.startswith("FileNotFoundError@test_applog.py:")
    try:
        _boom()
    except OSError:
        again = applog.report_exception(*sys.exc_info())
    assert again.key == rep.key
    log = applog.log_path().read_text()
    assert "Unexpected error while scanning" in log and "~/Pictures/x.jpg" in log


def test_hooks_catch_main_and_background_thread_errors(monkeypatch):
    applog.setup()
    seen = []
    with monkeypatch.context() as m:
        m.setattr(sys, "excepthook", sys.excepthook)
        m.setattr(threading, "excepthook", threading.excepthook)
        applog.install_hooks(seen.append, version="2.0")
        try:
            raise ValueError("main thread")
        except ValueError:
            sys.excepthook(*sys.exc_info())
        t = threading.Thread(target=lambda: 1 / 0, name="worker-1")
        t.start()
        t.join()
    assert [r.summary for r in seen] == ["ValueError: main thread", "ZeroDivisionError: division by zero"]
    assert seen[1].where == "running worker-1"
    assert "ZeroDivisionError" in applog.log_path().read_text()


def test_broken_callback_does_not_loop(monkeypatch):
    applog.setup()

    def bad(_rep):
        raise RuntimeError("reporter broke")

    with monkeypatch.context() as m:
        m.setattr(sys, "excepthook", sys.excepthook)
        m.setattr(threading, "excepthook", threading.excepthook)
        applog.install_hooks(bad)
        try:
            raise KeyError("x")
        except KeyError:
            sys.excepthook(*sys.exc_info())
    assert "Could not show the error" in applog.log_path().read_text()


def test_previous_crash_is_handed_over_once():
    applog.setup()
    assert applog.take_previous_crash() == ""
    applog.log_dir().mkdir(parents=True, exist_ok=True)
    applog.crash_path().write_text(f'Fatal Python error: Segmentation fault\n  File "{Path.home()}/x.py", line 3\n')
    text = applog.take_previous_crash()
    assert "Segmentation fault" in text and "~/x.py" in text
    assert applog.crash_path().read_text() == ""
    assert applog.take_previous_crash() == ""
    assert "closed unexpectedly last time" in applog.log_path().read_text()


def test_warn_once_with_traceback_and_redacted():
    applog.setup()
    applog._warned.discard("k")
    try:
        open(f"{Path.home()}/no/such/file")
    except OSError:
        assert applog.warn("Couldn't open %s", f"{Path.home()}/no/such/file", once="k")
        assert not applog.warn("Couldn't open %s", "again", once="k")
    applog.warn("plain note", exc=False)
    log = applog.log_path().read_text()
    assert "WARNING mediasweep: Couldn't open ~/no/such/file" in log and "FileNotFoundError" in log
    assert "again" not in log and "plain note" in log
    assert str(Path.home()) + "/" not in log


def test_corrupt_state_files_are_logged_not_fatal():
    from mediasweep.core.scanstats import StatsStore
    from mediasweep.ui import ui_state

    applog.setup()
    for k in ("ui-state-load", "stats-load"):
        applog._warned.discard(k)
    assert ui_state.load() == {} and StatsStore().stats == {}          # missing files: normal, nothing logged
    assert "WARNING" not in applog.log_path().read_text()
    Path(ui_state.path()).parent.mkdir(parents=True, exist_ok=True)
    Path(ui_state.path()).write_text("{not json")
    s = StatsStore()
    Path(s.path).parent.mkdir(parents=True, exist_ok=True)
    Path(s.path).write_text("[1, 2")
    assert ui_state.load() == {} and StatsStore().stats == {}
    log = applog.log_path().read_text()
    assert "window state couldn't be read" in log and "drive numbers couldn't be read" in log


def test_undo_folder_problems_are_logged(tmp_path):
    from conftest import make_drive, write

    from mediasweep.core import executor
    from mediasweep.core.history import DONE, Op

    applog.setup()
    d = make_drive(tmp_path / "usb", "USB-1")
    write(tmp_path / "usb" / "Photos", "a file where the folder should come back")
    seen = []

    class FakeHistory:
        def set_op_status(self, op_id, status, error=None):
            seen.append(status)

    op = Op(1, 1, 1, "rmdir", DONE, "USB-1", "", "Photos/2024", None, None, 0, 0, None)
    executor._undo_rmdir(op, {"USB-1": d}, FakeHistory())        # can't: "Photos" is a file
    (tmp_path / "usb" / "Busy").mkdir()
    write(tmp_path / "usb" / "Busy" / "new.jpg", "added since")
    executor._undo_mkdir(Op(2, 1, 2, "mkdir", DONE, "USB-1", "", "Busy", None, None, 0, 0, None),
                         {"USB-1": d}, FakeHistory())             # not empty: expected, not logged
    assert seen == []
    log = applog.log_path().read_text()
    assert "Undo couldn't recreate the folder Photos/2024" in log and "Busy" not in log
