import os
from pathlib import Path

import pytest

from mediasweep.core.drives import Drive

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path):
    """Never touch the real ~/.config, ~/.cache or ~/.local/share in tests (nor the real TMDB/OpenSubtitles).
    Uses its own MonkeyPatch, so a test calling monkeypatch.undo() can't switch the isolation off."""
    monkeypatch = pytest.MonkeyPatch()
    yield _isolate(tmp_path, monkeypatch)
    _close_app_log()
    monkeypatch.undo()


def _close_app_log():
    """The error log's file handler points into this test's temp dir: close it so the next test starts clean."""
    import logging

    log = logging.getLogger("mediasweep")
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()


def _isolate(tmp_path, monkeypatch):
    for name in ("CONFIG", "CACHE", "DATA"):
        d = tmp_path / f"_ms_{name.lower()}"
        monkeypatch.setenv(f"MEDIASWEEP_{name}_DIR", str(d))
    # The real home Trash must never be touched: point XDG_DATA_HOME at a temp dir.
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "_xdg_data"))
    # ... nor see a real phone plugged into this computer.
    monkeypatch.setenv("MEDIASWEEP_GVFS_DIR", str(tmp_path / "_gvfs"))
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    for k in ("OPENSUBTITLES_API_KEY", "OPENSUBTITLES_USERNAME", "OPENSUBTITLES_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    # Never talk to the real TMDB: every client the app makes uses the fake server.
    from fake_tmdb import FakeTMDB

    from mediasweep.core.media import tmdb as tmdb_mod

    fake = FakeTMDB()
    monkeypatch.setattr(tmdb_mod, "client_for", lambda cfg: tmdb_mod.TMDB(
        cfg.tmdb_key(), cfg.metadata_language, transport=fake.transport(), min_interval=0))
    # ... and never to the real OpenSubtitles either.
    from fake_opensubs import FakeOpenSubs

    from mediasweep.core.media import opensubs as os_mod

    fake_os = FakeOpenSubs()
    monkeypatch.setattr(os_mod, "client_for", lambda cfg: os_mod.OpenSubtitles(
        cfg.opensubs_key(), cfg.opensubs_user(), cfg.opensubs_password(), transport=fake_os.transport(),
        min_interval=0))
    return fake_os


def make_drive(root: Path, uuid: str, label: str = "", fstype: str = "ext4", removable: bool = False) -> Drive:
    root.mkdir(parents=True, exist_ok=True)
    return Drive(uuid=uuid, label=label, fstype=fstype, mountpoint=str(root), size=0,
                 device=f"/dev/fake-{uuid}", removable=removable)


def present(drive: Drive) -> bool:
    return os.path.isdir(drive.mountpoint)


def write(path: Path, data: bytes | str, mtime: float | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def fake_topdirs(*roots: Path):
    """A topdir_of() that treats each given folder as the root of its own filesystem."""
    from mediasweep.core.trash import find_topdir

    roots = sorted((str(r) for r in roots), key=len, reverse=True)

    def topdir_of(path: str) -> str:
        path = os.path.abspath(path)
        for r in roots:
            if path == r or path.startswith(r + "/"):
                return r
        return find_topdir(path)

    return topdir_of
