"""Embed subtitle tracks into a video file with ffmpeg (stream copy: picture and sound untouched).

The original is only read. ffmpeg writes a NEW file (the executor gives it a temporary
name next to the original); verify() then checks the new file before the executor swaps
it in and moves the original to the drive's Trash.

- .mkv stays .mkv (subtitles copied as SubRip/ASS/WebVTT).
- .mp4/.m4v/.mov stay as they are (new subtitles become mov_text, what MP4 players read).
- Anything else (.avi, .wmv, .ts, ...) becomes .mkv.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable

MP4_EXTS = {".mp4", ".m4v", ".mov"}
TIMEOUT_PROBE = 60


class EmbedError(OSError):
    pass


def target_path(src: str) -> str:
    stem, ext = os.path.splitext(src)
    return src if ext.lower() in MP4_EXTS | {".mkv"} else stem + ".mkv"


def fmt_for(dst: str) -> str:
    return "mp4" if os.path.splitext(dst)[1].lower() in (".mp4", ".m4v") else \
        "mov" if dst.lower().endswith(".mov") else "matroska"


def lang3(code: str, mp4: bool = False) -> str:
    """'en' / 'pt-BR' -> 'eng' / 'por' (ISO 639-2/B for Matroska, /T for MP4)."""
    try:
        import babelfish

        lang = babelfish.Language.fromietf(code)
        return lang.alpha3 if mp4 else lang.alpha3b
    except Exception:
        return "und"


def lang2(code3: str) -> str:
    """'eng' / 'fre' / 'fra' -> 'en' / 'fr'; '' if unknown or 'und'."""
    if not code3 or code3.lower() in ("und", "mis", "zxx", "mul"):
        return ""
    try:
        import babelfish

        c = code3.lower()
        try:
            return babelfish.Language.fromalpha3b(c).alpha2
        except Exception:
            return babelfish.Language(c).alpha2
    except Exception:
        return ""


def lang_name(code: str) -> str:
    try:
        import babelfish

        return babelfish.Language.fromietf(code).name
    except Exception:
        return code


def streams(path: str) -> dict:
    """{"streams": [{"type", "codec", "lang"}], "duration": float}. Raises EmbedError without ffprobe."""
    exe = shutil.which("ffprobe")
    if not exe:
        raise EmbedError(2, "ffprobe isn't installed (sudo apt install ffmpeg)")
    try:
        r = subprocess.run([exe, "-v", "error", "-show_entries",
                            "stream=index,codec_type,codec_name:stream_tags=language:format=duration",
                            "-of", "json", path], capture_output=True, timeout=TIMEOUT_PROBE)
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise EmbedError(5, f"Couldn't read the video: {exc}") from None
    if r.returncode != 0 or not data.get("streams"):
        raise EmbedError(5, "ffprobe couldn't read this video")
    out = [{"type": s.get("codec_type", ""), "codec": s.get("codec_name", ""),
            "lang": ((s.get("tags") or {}).get("language") or "")} for s in data["streams"]]
    try:
        dur = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return {"streams": out, "duration": dur}


def subtitle_langs(info: dict) -> set[str]:
    """ISO 639-1 codes of the subtitle tracks already inside a video."""
    return {lang2(s["lang"]) for s in info["streams"] if s["type"] == "subtitle"} - {""}


def command(src: str, subs: list[dict], out: str, existing_subs: int, dst_fmt: str) -> list[str]:
    """subs: [{"path", "lang" (639-1), "title", "forced", "hi"}] (UTF-8 subtitle files).
    dst_fmt: the container of the FINAL name (out is usually a temporary name without extension)."""
    mp4 = dst_fmt in ("mp4", "mov")
    cmd = [shutil.which("ffmpeg") or "ffmpeg", "-nostdin", "-v", "error", "-n"]
    if os.path.splitext(src)[1].lower() == ".avi":
        cmd += ["-fflags", "+genpts"]
    cmd += ["-i", src]
    for s in subs:
        cmd += ["-sub_charenc", "UTF-8", "-i", s["path"]] if s["path"].lower().endswith(".srt") else ["-i", s["path"]]
    if mp4:  # MP4 can't hold every stream kind: keep picture, sound, subtitles, chapters
        cmd += ["-map", "0:v", "-map", "0:a?", "-map", "0:s?"]
    else:
        cmd += ["-map", "0"]
    for i in range(len(subs)):
        cmd += ["-map", f"{i + 1}:0"]
    cmd += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"]
    for i, s in enumerate(subs):
        k = existing_subs + i
        if mp4:
            cmd += [f"-c:s:{k}", "mov_text"]
        elif s["path"].lower().endswith(".srt"):
            cmd += [f"-c:s:{k}", "srt"]
        cmd += [f"-metadata:s:s:{k}", f"language={lang3(s['lang'], mp4)}"]
        if s.get("title"):
            cmd += [f"-metadata:s:s:{k}", f"title={s['title']}"]
        flags = [f for f, on in (("forced", s.get("forced")), ("hearing_impaired", s.get("hi"))) if on]
        cmd += [f"-disposition:s:{k}", "+".join(flags) if flags else "0"]
    cmd += ["-f", dst_fmt, out]
    return cmd


def remux(src: str, subs: list[dict], out: str, checkpoint: Callable[[], None] | None = None,
          before: dict | None = None, final: str | None = None) -> None:
    """Write `out` = `src` plus the subtitle tracks. Raises EmbedError (out may be left: caller cleans up).
    `checkpoint` is called while ffmpeg runs; if it raises (Cancel), ffmpeg is stopped."""
    if not shutil.which("ffmpeg"):
        raise EmbedError(2, "ffmpeg isn't installed (sudo apt install ffmpeg)")
    before = before or streams(src)
    n_subs = sum(1 for s in before["streams"] if s["type"] == "subtitle")
    dst_fmt = fmt_for(final or target_path(src))
    if dst_fmt in ("mp4", "mov"):
        # MP4 can only carry text or bitmap subtitles it knows; refuse rather than drop a track
        odd = [s["codec"] for s in before["streams"] if s["type"] == "subtitle" and s["codec"] != "mov_text"]
        if odd:
            raise EmbedError(22, f"This MP4 has a subtitle track ffmpeg can't copy ({odd[0]})")
    proc = subprocess.Popen(command(src, subs, out, n_subs, dst_fmt), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        while True:
            try:
                proc.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if checkpoint:
                    checkpoint()
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
    if proc.returncode != 0:
        raise EmbedError(5, "ffmpeg failed: " + (err.splitlines()[-1] if err else f"exit {proc.returncode}"))


def verify(src_info: dict, src_size: int, out: str, added: list[dict]) -> str | None:
    """None if `out` holds everything `src` did plus the new tracks; else what's wrong."""
    try:
        after = streams(out)
        size = os.path.getsize(out)
    except OSError as exc:
        return f"The new file can't be read ({exc.strerror or exc})"

    def count(info, kind):
        return sum(1 for s in info["streams"] if s["type"] == kind)

    for kind, word in (("video", "picture"), ("audio", "sound")):
        if count(after, kind) != count(src_info, kind):
            return f"The new file has a different number of {word} tracks"
    if count(after, "subtitle") != count(src_info, "subtitle") + len(added):
        return "The new subtitle tracks are missing from the new file"
    d0, d1 = src_info["duration"], after["duration"]
    if d0 and abs(d0 - d1) > max(2.0, d0 * 0.01):
        return f"The new file's length differs ({d1:.0f} s instead of {d0:.0f} s)"
    if size < src_size * 0.95:
        return "The new file is much smaller than the original"
    return None


def sync_wait(path: str) -> None:
    """fsync a finished file."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
