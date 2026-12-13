"""Filenames that are valid on the target filesystem.

ext4 & co. (posix): only "/" and NUL are illegal; names are at most 255 *bytes*.
FAT32 / exFAT / NTFS (windows): also <>:"\\|?* and control characters, no
trailing dots or spaces, no reserved device names (CON, NUL, COM1, ...), and
names are at most 255 UTF-16 code units. They are treated as case-insensitive
for clash checks (Windows always is; Linux vfat/exfat are too).
FAT32 also can't hold a file of 4 GiB or more.
"""

from __future__ import annotations

import os
import re
import unicodedata

WINDOWS_FAMILIES = {"vfat", "exfat", "ntfs"}
FAT32_MAX_FILE = 4 * 1024**3 - 1
NAME_MAX = 255
WINDOWS_PATH_WARN = 259  # beyond this, Windows Explorer and many apps struggle

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SPACES = re.compile(r"\s{2,}")

# Readable replacements: "Title: Subtitle" -> "Title - Subtitle", like Plex/Jellyfin users do.
_WINDOWS_MAP = [
    (re.compile(r"\s*:\s*"), " - "),
    (re.compile(r'"'), "'"),
    (re.compile(r"[<>]"), ""),
    (re.compile(r"[?*]"), ""),
    (re.compile(r"[|\\/]"), "-"),
]


def family(fstype: str) -> str:
    f = (fstype or "").lower()
    if f in ("ntfs", "ntfs3", "fuseblk"):
        return "ntfs"
    if f in ("vfat", "fat", "fat32", "msdos"):
        return "vfat"
    if f == "exfat":
        return "exfat"
    return "posix"


def is_case_insensitive(fam: str) -> bool:
    return fam in WINDOWS_FAMILIES


def name_key(name: str, fam: str) -> str:
    """Two names clash on this filesystem iff their keys are equal."""
    if is_case_insensitive(fam):
        return unicodedata.normalize("NFC", name).casefold()
    return name


def _length(name: str, fam: str) -> int:
    if fam in WINDOWS_FAMILIES:
        return len(name.encode("utf-16-le", "surrogatepass")) // 2
    return len(os.fsencode(name))


def _split_ext(name: str) -> tuple[str, str]:
    """Keep short suffix chains together, e.g. '.en.forced.srt' or '.tar.gz'."""
    base, ext = name, ""
    for _ in range(3):
        b, e = os.path.splitext(base)
        if not e or len(e) > 12 or not b:
            break
        base, ext = b, e + ext
    return base, ext


def _truncate(name: str, fam: str, limit: int = NAME_MAX) -> str:
    if _length(name, fam) <= limit:
        return name
    base, ext = _split_ext(name)
    if _length(ext, fam) > limit // 2:
        base, ext = name, ""
    while base and _length(base + ext, fam) > limit:
        base = base[:-1]
    return (base.rstrip(" .") or "_") + ext


def safe_name(name: str, fam: str) -> str:
    """A valid single path component for this filesystem family."""
    name = unicodedata.normalize("NFC", name)
    name = name.replace("/", "-").replace("\x00", "")
    if fam in WINDOWS_FAMILIES:
        for pat, rep in _WINDOWS_MAP:
            name = pat.sub(rep, name)
        name = _CONTROL.sub(" ", name)
        name = _SPACES.sub(" ", name).strip()
        name = name.rstrip(" .")
        stem = name.split(".")[0].upper().rstrip()
        if stem in RESERVED:
            name = "_" + name
    name = name.strip() if fam in WINDOWS_FAMILIES else name
    if name in ("", ".", ".."):
        name = "_"
    name = _truncate(name, fam)
    if fam in WINDOWS_FAMILIES:
        name = name.rstrip(" .") or "_"
    return name


def safe_relpath(rel: str, fam: str) -> str:
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    return "/".join(safe_name(p, fam) for p in parts)


def name_problems(rel: str, fam: str) -> list[str]:
    """Why a relative path is not valid as-is (empty list if fine)."""
    problems = []
    for part in rel.split("/"):
        if safe_name(part, fam) != unicodedata.normalize("NFC", part) or part in ("", ".", ".."):
            problems.append(f"'{part}' isn't a valid name on this drive")
    if fam in WINDOWS_FAMILIES and len(rel) > WINDOWS_PATH_WARN:
        problems.append(f"Path is {len(rel)} characters; Windows can't open paths over 259")
    if len(os.fsencode(rel)) > 4000:
        problems.append("Path is too long")
    return problems


def numbered(name: str, n: int) -> str:
    """'photo.jpg', 2 -> 'photo (2).jpg'."""
    base, ext = _split_ext(name)
    return f"{base} ({n}){ext}"
