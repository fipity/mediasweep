import os
from pathlib import Path

import pytest

from mediasweep.core.drives import Drive

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Never touch the real ~/.config, ~/.cache or ~/.local/share in tests."""
    for name in ("CONFIG", "CACHE", "DATA"):
        d = tmp_path / f"_ms_{name.lower()}"
        monkeypatch.setenv(f"MEDIASWEEP_{name}_DIR", str(d))
    monkeypatch.delenv("TMDB_API_KEY", raising=False)


def make_drive(root: Path, uuid: str, label: str = "", fstype: str = "ext4", removable: bool = False) -> Drive:
    root.mkdir(parents=True, exist_ok=True)
    return Drive(uuid=uuid, label=label, fstype=fstype, mountpoint=str(root), size=0,
                 device=f"/dev/fake-{uuid}", removable=removable)


def present(drive: Drive) -> bool:
    return os.path.isdir(drive.mountpoint)


def write(path: Path, data: bytes | str, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path
