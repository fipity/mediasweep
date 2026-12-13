import pytest

from mediasweep.core.fsnames import (
    FAT32_MAX_FILE, family, is_case_insensitive, name_key, name_problems, numbered, safe_name, safe_relpath,
)


@pytest.mark.parametrize("fam", ["vfat", "exfat", "ntfs"])
@pytest.mark.parametrize("raw,expected", [
    ("Mission: Impossible (1996).mkv", "Mission - Impossible (1996).mkv"),
    ("What?.mkv", "What.mkv"),
    ('a*b<c>d|e"f.txt', "abcd-e'f.txt"),
    ("trailing dot. ", "trailing dot"),
    ("CON.txt", "_CON.txt"),
    ("nul", "_nul"),
    ("lpt1.log", "_lpt1.log"),
    ("tab\there.txt", "tab here.txt"),
    ("Movie.en.forced.srt", "Movie.en.forced.srt"),
    ("a/b", "a-b"),
    ("..", "_"),
])
def test_windows_family_names(fam, raw, expected):
    assert safe_name(raw, fam) == expected
    assert safe_name(expected, fam) == expected  # idempotent


def test_posix_keeps_everything_but_slash_and_nul():
    assert safe_name("Mission: Impossible?.mkv", "posix") == "Mission: Impossible?.mkv"
    assert safe_name("a/b\x00c", "posix") == "a-bc"


def test_length_limits_bytes_vs_utf16_and_extension_kept():
    long = "é" * 300 + ".en.srt"
    p = safe_name(long, "posix")
    assert len(p.encode()) <= 255 and p.endswith(".en.srt")
    w = safe_name(long, "exfat")
    assert len(w.encode("utf-16-le")) // 2 <= 255 and w.endswith(".en.srt")
    emoji = "😀" * 200 + ".jpg"  # 2 UTF-16 units each
    assert len(safe_name(emoji, "ntfs").encode("utf-16-le")) // 2 <= 255


def test_family_and_case_rules():
    assert family("ntfs3") == family("fuseblk") == "ntfs"
    assert family("vfat") == "vfat" and family("ext4") == "posix"
    assert is_case_insensitive("exfat") and not is_case_insensitive("posix")
    assert name_key("Photo.JPG", "vfat") == name_key("photo.jpg", "vfat")
    assert name_key("Photo.JPG", "posix") != name_key("photo.jpg", "posix")
    assert name_key("Café.jpg", "exfat") == name_key("Café.jpg", "exfat")  # NFD vs NFC


def test_relpath_and_problems():
    assert safe_relpath("Show: The Return (2020)/Season 01/x?.mkv", "exfat") == \
        "Show - The Return (2020)/Season 01/x.mkv"
    assert name_problems("ok/fine.mkv", "vfat") == []
    assert name_problems("bad:name/x.mkv", "vfat")
    assert any("259" in p for p in name_problems("a/" * 140 + "x.mkv", "ntfs"))
    assert FAT32_MAX_FILE == 4294967295


def test_numbered():
    assert numbered("photo.jpg", 2) == "photo (2).jpg"
    assert numbered("Movie.en.forced.srt", 3) == "Movie (3).en.forced.srt"
