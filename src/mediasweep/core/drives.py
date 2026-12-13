"""Mounted drive detection.

A drive is identified by its filesystem UUID (plus label for display), never by
its mount path, so a USB stick still matches when it mounts somewhere else.
Files are stored as (drive UUID, path relative to the mount point).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import PurePosixPath

LSBLK_COLUMNS = "NAME,PATH,TYPE,UUID,LABEL,FSTYPE,FSSIZE,FSAVAIL,RM,HOTPLUG,TRAN,MOUNTPOINTS"

# Filesystems that hold user files. ntfs3 / fuseblk (ntfs-3g) both mean NTFS.
USER_FILESYSTEMS = {
    "ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs",
    "vfat", "exfat", "ntfs", "ntfs3", "fuseblk",
}
# Mount points that are never interesting to a user.
HIDDEN_MOUNT_PREFIXES = ("/boot", "/snap", "/var/snap", "/efi", "/recovery")


@dataclass(frozen=True)
class Drive:
    uuid: str
    label: str
    fstype: str
    mountpoint: str
    size: int
    device: str
    removable: bool

    @property
    def display_name(self) -> str:
        if self.label:
            return self.label
        if self.mountpoint == "/":
            return "Internal disk"
        return PurePosixPath(self.mountpoint).name or self.device

    @property
    def fs_family(self) -> str:
        """Normalised filesystem family used for naming rules."""
        f = self.fstype.lower()
        if f in ("ntfs", "ntfs3", "fuseblk"):
            return "ntfs"
        if f in ("vfat", "fat", "fat32", "msdos"):
            return "vfat"
        return f

    def free_bytes(self) -> int | None:
        try:
            st = os.statvfs(self.mountpoint)
        except OSError:
            return None
        return st.f_bavail * st.f_frsize

    def is_mounted(self) -> bool:
        return os.path.ismount(self.mountpoint)


def _truthy(v) -> bool:
    return v in (True, 1, "1", "true")


def parse_lsblk(text: str) -> list[Drive]:
    """Turn `lsblk --json --bytes` output into user-visible drives."""
    data = json.loads(text)
    out: list[Drive] = []

    def walk(node: dict, parent_removable: bool, parent_tran: str | None) -> None:
        removable = parent_removable or _truthy(node.get("rm")) or _truthy(node.get("hotplug"))
        tran = node.get("tran") or parent_tran
        if tran == "usb":
            removable = True
        mounts = [m for m in (node.get("mountpoints") or []) if m]
        fstype = (node.get("fstype") or "").lower()
        if mounts and fstype in USER_FILESYSTEMS:
            # A filesystem mounted twice (bind mounts) is listed once: the shortest path.
            mp = sorted(mounts, key=len)[0]
            if not any(mp == p or mp.startswith(p + "/") for p in HIDDEN_MOUNT_PREFIXES):
                uuid = node.get("uuid") or f"nouuid-{node.get('name', '?')}"
                out.append(
                    Drive(
                        uuid=uuid,
                        label=node.get("label") or "",
                        fstype=fstype,
                        mountpoint=mp,
                        size=int(node.get("fssize") or 0),
                        device=node.get("path") or node.get("name") or "",
                        removable=removable,
                    )
                )
        for child in node.get("children") or []:
            walk(child, removable, tran)

    for dev in data.get("blockdevices", []):
        walk(dev, False, None)
    out.sort(key=lambda d: (d.removable, d.mountpoint))
    return out


def list_drives() -> list[Drive]:
    try:
        res = subprocess.run(
            ["lsblk", "--json", "--bytes", "-o", LSBLK_COLUMNS],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_lsblk(res.stdout)


def drive_for_path(path: str, drives: list[Drive]) -> Drive | None:
    """The drive whose mount point is the longest prefix of `path`."""
    path = os.path.abspath(path)
    best: Drive | None = None
    for d in drives:
        mp = d.mountpoint
        if path == mp or path.startswith(mp.rstrip("/") + "/"):
            if best is None or len(mp) > len(best.mountpoint):
                best = d
    return best


def relpath_on_drive(path: str, drive: Drive) -> str:
    return os.path.relpath(os.path.abspath(path), drive.mountpoint)


def mount_signature() -> str:
    """Changes whenever anything is mounted or unmounted."""
    try:
        with open("/proc/self/mountinfo", "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()
    except OSError:
        return ""
