"""Android phones (and cameras in PTP mode) connected over USB.

Ubuntu's file manager (gvfs) mounts a phone set to "File transfer" under
/run/user/<uid>/gvfs/mtp:host=<Maker>_<Model>_<serial>. mediasweep reads it there,
like any folder, and treats it as a copy-only source: files are copied off the
phone and verified, never moved, renamed or deleted on it (MTP has no Trash, so
anything removed there would be gone for good).

A phone gets a Drive with fstype "mtp" (or "ptp") and uuid "phone:<host>", so the
cache, history and plan code identify its files like any other drive's.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from urllib.parse import unquote

from .drives import Drive

PHONE_FSTYPES = {"mtp", "ptp"}
SCHEMES = {"mtp": "mtp", "gphoto2": "ptp"}
MEDIA_FOLDERS = ("DCIM", "Pictures", "Movies")  # where the camera, screenshots and saved videos live


def gvfs_dir() -> str:
    """Where gvfs exposes its mounts as folders (MEDIASWEEP_GVFS_DIR overrides it, for tests)."""
    if os.environ.get("MEDIASWEEP_GVFS_DIR"):
        return os.environ["MEDIASWEEP_GVFS_DIR"]
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(run, "gvfs")


def is_phone(drive: Drive | None) -> bool:
    return drive is not None and drive.fstype in PHONE_FSTYPES


@dataclass
class Phone:
    drive: Drive
    storages: list[str] = field(default_factory=list)  # "Internal shared storage", "SD card", ...

    @property
    def name(self) -> str:
        return self.drive.label

    @property
    def locked(self) -> bool:
        """A locked phone (or one not set to File transfer) shows no storage at all."""
        return not self.storages

    def media_roots(self) -> list[str]:
        roots = []
        for s in self.storages:
            base = os.path.join(self.drive.mountpoint, s)
            for f in MEDIA_FOLDERS:
                p = os.path.join(base, f)
                if os.path.isdir(p):
                    roots.append(p)
        return roots


def label_for(host: str) -> str:
    """'Google_Pixel_8_1A2B3C4D5E' -> 'Google Pixel 8'; '[usb:003,012]' -> 'Phone (USB 003,012)'."""
    m = re.fullmatch(r"\[usb:(.+)\]", host)
    if m:
        return f"Phone (USB {m.group(1)})"
    parts = [p for p in host.split("_") if p]
    if len(parts) >= 2 and re.fullmatch(r"[0-9A-Za-z]{6,}", parts[-1]) and any(c.isdigit() for c in parts[-1]):
        parts = parts[:-1]  # the serial number
    out: list[str] = []
    for p in parts:  # "SAMSUNG_SAMSUNG_Android" -> "SAMSUNG Android"
        if not out or out[-1].lower() != p.lower():
            out.append(p)
    return " ".join(out) or "Phone"


def list_phones(root: str | None = None) -> list[Phone]:
    """Phones and cameras gvfs has mounted. Only lists folders; reads nothing else."""
    root = root or gvfs_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out = []
    for name in names:
        scheme, _, rest = name.partition(":")
        if scheme not in SCHEMES or not rest.startswith("host="):
            continue
        host = unquote(rest[len("host="):])
        path = os.path.join(root, name)
        try:
            storages = sorted(e.name for e in os.scandir(path)
                              if not e.name.startswith(".") and e.is_dir(follow_symlinks=False))
        except OSError:
            storages = []
        drive = Drive(uuid=f"phone:{host}", label=label_for(host), fstype=SCHEMES[scheme], mountpoint=path,
                      size=0, device=name, removable=True)
        out.append(Phone(drive, storages))
    return out
