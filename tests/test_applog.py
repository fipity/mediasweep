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
