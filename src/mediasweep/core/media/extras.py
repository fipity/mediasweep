"""Files that travel with a video: subtitles, and the junk left in release folders.

Subtitles found for a video:
  - next to it, named after it:            Movie.2010.mkv  +  Movie.2010.en.srt / Movie.2010.eng.forced.srt
  - next to it, any name, if it's the only video in that folder:   English.srt
  - in a Subs/ or Subtitles/ folder beside it (only video in the folder), or in
    Subs/<video name>/ (TV season packs):  Subs/2_English.srt, Subs/Show.S01E01/3_French.srt
They are renamed  <new video name>[.N].<lang>[.forced][.sdh].<ext>  (Plex/Jellyfin style);
.idx/.sub pairs keep matching names.

Junk (only with the opt-in clean-up, and only inside a "release folder": a folder that
holds one movie or one show's episodes and nothing else of value): .nfo, .url, .exe,
.sfv, ..., tracker adverts like RARBG.txt (never other .txt/.html), and sample clips. It goes to the drive's Trash, never deleted.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup", ".smi"}
SUB_DIRS = {"subs", "subtitles", "sub", "subtitle"}
SAMPLE_DIRS = {"sample", "samples"}

JUNK_EXTS = {".nfo", ".url", ".website", ".lnk", ".exe", ".sfv", ".md5", ".nzb", ".par2", ".srr", ".diz"}
# .txt/.html could be your own notes: junk only when the name is a known release/tracker advert.
AD_EXTS = {".txt", ".htm", ".html"}
_AD_NAME = re.compile(r"rarbg|yify|yts|eztv|ettv|torrent|downloaded[ ._-]*from|www\.|\.(com|org|net|to|se)\b", re.I)
JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
SAMPLE_MAX = 300 * 1024 * 1024  # a "sample" bigger than this is probably not one

# language words/codes -> ISO 639-1
_LANG_LIST = {
    "en": "en eng english", "fr": "fr fre fra french francais", "de": "de ger deu german deutsch",
    "es": "es spa spanish espanol castellano", "it": "it ita italian italiano", "pt": "pt por portuguese",
    "nl": "nl dut nld dutch nederlands", "sv": "sv swe swedish svenska", "no": "no nor nob norwegian norsk",
    "da": "da dan danish dansk", "fi": "fi fin finnish suomi", "pl": "pl pol polish polski",
    "ru": "ru rus russian", "uk": "uk ukr ukrainian", "cs": "cs cze ces czech", "hu": "hu hun hungarian",
    "ro": "ro rum ron romanian", "el": "el gre ell greek", "tr": "tr tur turkish", "he": "he heb hebrew",
    "ar": "ar ara arabic", "hi": "hin hindi", "th": "th tha thai", "vi": "vi vie vietnamese",
    "id": "ind indonesian", "ms": "ms may msa malay", "zh": "zh chi zho chinese mandarin",
    "ja": "ja jpn japanese", "ko": "ko kor korean", "hr": "hr hrv croatian", "sr": "sr srp serbian",
    "bg": "bg bul bulgarian", "sk": "sk slo slk slovak", "sl": "sl slv slovenian", "et": "et est estonian",
    "lv": "lv lav latvian", "lt": "lt lit lithuanian", "is": "ice isl icelandic", "fa": "fa per fas persian",
}
LANGS = {w: code for code, words in _LANG_LIST.items() for w in words.split()}
LANG_NAMES = {"en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
              "pt": "Portuguese", "nl": "Dutch", "ja": "Japanese", "zh": "Chinese", "ko": "Korean"}
# Tokens that are ambiguous as languages when they stand alone in a name ("in", "is", "no", "it"...)
_WEAK = {"no", "it", "is", "id", "ms", "he", "hi", "et"}


@dataclass
class Subtitle:
    path: str
    lang: str = ""      # ISO 639-1 or ""
    forced: bool = False
    sdh: bool = False

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()

    @property
    def track(self) -> str:
        """.idx and .sub with the same name are one subtitle track."""
        return os.path.splitext(self.path)[0]

    def describe(self) -> str:
        bits = [LANG_NAMES.get(self.lang, self.lang) or "language unknown"]
        if self.forced:
            bits.append("forced")
        if self.sdh:
            bits.append("SDH")
        return ", ".join(bits)


def is_subtitle(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in SUB_EXTS


def tags_from(text: str) -> tuple[str, bool, bool]:
    """Language and flags from the part of a subtitle name after the video's name,
    e.g. ".en.forced", "_eng_SDH", "2_English"."""
    tokens = [t for t in re.split(r"[\s._\-\[\]()]+", text.lower()) if t]
    lang, forced, sdh = "", False, False
    for t in tokens:
        if t in ("forced", "foreign"):
            forced = True
        elif t in ("sdh", "cc", "hi", "hoh") and not (t == "hi" and len(tokens) == 1):
            sdh = True
        elif t in LANGS and not lang and not (t in _WEAK and len(tokens) > 1 and len(t) == 2 and t != tokens[-1]):
            lang = LANGS[t]
    return lang, forced, sdh


def subtitle_name(video_stem: str, sub: Subtitle, number: int = 1) -> str:
    parts = [video_stem]
    if number > 1:
        parts.append(str(number))
    if sub.lang:
        parts.append(sub.lang)
    if sub.forced:
        parts.append("forced")
    if sub.sdh:
        parts.append("sdh")
    return ".".join(parts) + sub.ext


def name_subtitles(video_stem: str, subs: list[Subtitle]) -> dict[str, str]:
    """New file name for each subtitle path. Tracks with the same language/flags get .2, .3 ..."""
    tracks: dict[str, Subtitle] = {}
    for s in subs:
        tracks.setdefault(s.track, s)
    seen: dict[tuple, int] = {}
    number: dict[str, int] = {}
    for track, s in sorted(tracks.items()):
        key = (s.lang, s.forced, s.sdh)
        seen[key] = seen.get(key, 0) + 1
        number[track] = seen[key]
    return {s.path: subtitle_name(video_stem, s, number[s.track]) for s in subs}


def find_subtitles(videos: list[str], files_by_dir: dict[str, list[str]]) -> dict[str, list[Subtitle]]:
    """Subtitles for each video path. Each subtitle belongs to at most one video."""
    out: dict[str, list[Subtitle]] = {v: [] for v in videos}
    claimed: set[str] = set()
    videos_by_dir: dict[str, list[str]] = {}
    for v in videos:
        videos_by_dir.setdefault(os.path.dirname(v), []).append(v)

    def subdirs(d: str) -> list[str]:
        """Subs/ or Subtitles/ folders directly inside d (even ones holding only folders)."""
        names = {k[len(d) + 1:].split("/")[0] for k in files_by_dir if k.startswith(d + "/")}
        return sorted(os.path.join(d, n) for n in names if n.lower() in SUB_DIRS)

    # 1. Named after the video (longest video name first, so "Show.S01E01" beats "Show")
    for v in sorted(videos, key=lambda p: -len(os.path.basename(p))):
        d = os.path.dirname(v)
        stem = os.path.splitext(os.path.basename(v))[0]
        places = [d] + subdirs(d)
        for place in places:
            for f in files_by_dir.get(place, []):
                name = os.path.basename(f)
                if f in claimed or not is_subtitle(f):
                    continue
                base = os.path.splitext(name)[0]
                if base.lower() == stem.lower() or base.lower().startswith(stem.lower() + "."):
                    out[v].append(Subtitle(f, *tags_from(base[len(stem):])))
                    claimed.add(f)
        # Subs/<video name>/*.srt  (season packs)
        for sd in subdirs(d):
            for f in files_by_dir.get(os.path.join(sd, stem), []):
                if f not in claimed and is_subtitle(f):
                    out[v].append(Subtitle(f, *tags_from(os.path.splitext(os.path.basename(f))[0])))
                    claimed.add(f)
    # 2. The only video in its folder takes the folder's other subtitles (and those in Subs/)
    for d, vids in videos_by_dir.items():
        if len(vids) != 1:
            continue
        v = vids[0]
        for place in [d] + subdirs(d):
            for f in files_by_dir.get(place, []):
                if f not in claimed and is_subtitle(f):
                    out[v].append(Subtitle(f, *tags_from(os.path.splitext(os.path.basename(f))[0])))
                    claimed.add(f)
    return out


def is_junk(path: str, size: int, is_sample_video: bool) -> bool:
    name = os.path.basename(path).lower()
    if name in JUNK_NAMES:
        return True
    if is_sample_video:
        return size <= SAMPLE_MAX
    ext = os.path.splitext(name)[1]
    if ext in AD_EXTS:
        return bool(_AD_NAME.search(name))
    return ext in JUNK_EXTS


def release_folders(moving_videos: list[str], all_videos_by_dir: dict[str, list[str]],
                    files_by_dir: dict[str, list[str]], protected: set[str]) -> dict[str, list[str]]:
    """Folders that are just one release: every video in them (below them) is being moved,
    and they're not a protected folder (a scan root, the home folder, ~/Downloads, a mount point...).
    Returns folder -> every file below it."""
    moving = set(moving_videos)
    out: dict[str, list[str]] = {}
    for d in {os.path.dirname(v) for v in moving_videos}:
        if d in protected or os.path.basename(d).lower() in SUB_DIRS | SAMPLE_DIRS:
            continue
        below = [k for k in files_by_dir if k == d or k.startswith(d + "/")]
        files = [f for k in below for f in files_by_dir[k]]
        vids = [v for k in below for v in all_videos_by_dir.get(k, [])]
        if vids and all(v in moving for v in vids):
            out[d] = files
    return out
