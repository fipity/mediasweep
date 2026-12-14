"""Subtitles from OpenSubtitles (fake server) embedded into videos with ffmpeg, through the journaled executor."""

import json
import os
import shutil
import stat
import struct
import subprocess

import pytest
from conftest import fake_topdirs, make_drive, write

from mediasweep.core.config import Config
from mediasweep.core.executor import PARTIAL_PREFIX, apply_plan, recover_interrupted, undo_batch
from mediasweep.core.history import DONE, FAILED, History
from mediasweep.core.media import embed, opensubs, subfetch
from mediasweep.core.media.renamer import find_videos
from mediasweep.core.trash import Trasher

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg not installed")
SRT = "1\n00:00:00,500 --> 00:00:01,500\nMine\n"


@pytest.fixture
def fake(isolated_dirs):
    return isolated_dirs


def client(fake):
    cfg = Config(opensubtitles_api_key="oskey", opensubtitles_username="tester", opensubtitles_password="pw")
    return opensubs.client_for(cfg)


def clip(path, seconds=2, with_sub_lang=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix.lower()
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    if with_sub_lang:
        srt = path.parent / "_in.srt"
        srt.write_text(SRT)
        cmd += ["-i", str(srt), "-map", "0", "-map", "1", "-map", "2", "-metadata:s:s:0", f"language={with_sub_lang}"]
    cmd += ["-vf", "noise=alls=40:allf=t", "-c:v", "mpeg4", "-q:v", "2"]   # big enough for a fingerprint
    cmd += ["-c:a", "pcm_s16le"] if ext == ".avi" else ["-c:a", "aac"]
    if with_sub_lang:
        cmd += ["-c:s", "mov_text" if ext == ".mp4" else "srt"]
    subprocess.run(cmd + [str(path)], check=True)
    if with_sub_lang:
        (path.parent / "_in.srt").unlink()
    return path


def ref_hash(path):
    size = os.path.getsize(path)
    h = size
    with open(path, "rb") as f:
        for off in (0, size - 65536):
            f.seek(off)
            for (v,) in struct.iter_unpack("<Q", f.read(65536)):
                h = (h + v) % 2**64
    return f"{h:016x}"


def test_movie_hash(tmp_path):
    big = write(tmp_path / "a.bin", os.urandom(300_000))
    assert opensubs.movie_hash(str(big)) == ref_hash(big)
    assert opensubs.movie_hash(str(write(tmp_path / "b.bin", b"x" * 1000))) is None


def test_client_login_token_retry_and_quota(fake):
    fake.add(file_id=7, title="Fakefilm", year=2001, release="Fakefilm.2001.1080p")
    fake.rate_limit_once = True
    c = client(fake)
    found = c.search(["EN"], query="Fakefilm", year=2001, type="movie")   # sorted, lower-cased (fake asserts)
    assert [x.file_id for x in found] == [7]
    data, left = c.download(7)
    assert b"Hello" in data and left == 19 and fake.logins == 1
    tok = opensubs.paths.cache_dir() / "opensubtitles-token.json"
    assert stat.S_IMODE(tok.stat().st_mode) == 0o600
    assert "pw" not in tok.read_text()                      # the password is never stored by the client
    c2 = client(fake)                                       # reuses the cached token: no second login
    c2.download(7)
    assert fake.logins == 1
    fake.expire_token_once = True                           # 401 -> logs in again once
    c2.download(7)
    assert fake.logins == 2
    fake.quota = 0
    with pytest.raises(opensubs.QuotaReached) as exc:
        c2.download(7)
    assert exc.value.reset.startswith("2026-12-15")


def test_no_login_means_no_download(fake):
    c = opensubs.client_for(Config(opensubtitles_api_key="oskey"))
    with pytest.raises(opensubs.OpenSubsAuthError):
        c.download(1)


def _library(tmp_path, fake):
    root = tmp_path / "media"
    d = make_drive(root, "MEDIA-1")
    exact = clip(root / "Movies/Fakefilm (2001)/Fakefilm (2001).mkv")
    fake.add(title="Fakefilm", year=2001, release="Other.Release", downloads=9000)          # popular, wrong sync
    fake.add(title="Fakefilm", year=2001, release="Fakefilm.2001.EXACT", downloads=10,
             hash=opensubs.movie_hash(str(exact)), text="Exact one")
    clip(root / "Movies/Second Fake (1999)/Second Fake (1999).mp4")
    fake.add(title="Second Fake", year=1999, release="Second.Fake.1999.WEB", text="Second")
    fake.add(title="Second Fake", year=1999, release="Second.Fake.1999.MT", machine=True, downloads=99999)
    clip(root / "Downloads/Old.Fake.Movie.1987.avi")
    fake.add(title="Old Fake Movie", year=1987, release="Old.Fake.Movie.1987.DVDRip")
    own = clip(root / "Movies/Mine (2010)/Mine (2010).mkv")
    write(own.with_name("Mine (2010).en.srt"), SRT)                                          # local: no download
    clip(root / "Movies/Has Subs (2005)/Has Subs (2005).mkv", with_sub_lang="eng")            # already has English
    clip(root / "Movies/Nothing Online (2003)/Nothing Online (2003).mkv")
    return d, root


@needs_ffmpeg
def test_find_plan_and_embed_then_undo(tmp_path, fake):
    d, root = _library(tmp_path, fake)
    found = find_videos([str(root)], [d])
    plan, stats = subfetch.build_plan(found.items, [d], ["en"], client(fake), free_space=lambda drv: 10**12)
    assert stats.already == 1
    rows = {os.path.basename(m.src): m for m in plan.moves}
    assert set(rows) == {"Fakefilm (2001).mkv", "Second Fake (1999).mp4", "Old.Fake.Movie.1987.avi",
                         "Mine (2010).mkv", "Nothing Online (2003).mkv"}
    exact = rows["Fakefilm (2001).mkv"].info["choices"][0]
    assert exact.match == "exact" and exact.release == "Fakefilm.2001.EXACT"
    assert rows["Second Fake (1999).mp4"].info["choices"][0].release == "Second.Fake.1999.WEB"   # not machine-made
    assert rows["Mine (2010).mkv"].info["choices"][0].source == "local"
    assert rows["Old.Fake.Movie.1987.avi"].dst.endswith("Old.Fake.Movie.1987.mkv")
    assert not rows["Nothing Online (2003).mkv"].ok and not rows["Nothing Online (2003).mkv"].checked
    assert all(rows[n].checked for n in rows if n != "Nothing Online (2003).mkv")
    assert subfetch.downloads_needed(plan) == 3
    assert fake.quota == 20                                   # previewing downloads nothing

    before = {n: (os.path.getsize(m.src), os.stat(m.src).st_mtime_ns) for n, m in rows.items()}
    notes = subfetch.download_for_apply(plan, client(fake))
    assert notes == [] and fake.quota == 17
    trasher = Trasher(topdir_of=fake_topdirs(root))
    h = History()
    rep = apply_plan(plan, h, trasher=trasher)
    assert rep.done == 4 and not rep.failed

    mkv = rows["Fakefilm (2001).mkv"].dst
    info = embed.streams(mkv)
    subs = [s for s in info["streams"] if s["type"] == "subtitle"]
    assert [(s["codec"], s["lang"]) for s in subs] == [("subrip", "eng")]
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", mkv, "-map", "0:s:0", "-f", "srt", "-"],
                         capture_output=True, text=True).stdout
    assert "Exact one" in out
    assert os.stat(mkv).st_mtime_ns == before["Fakefilm (2001).mkv"][1]       # date kept
    mp4 = embed.streams(rows["Second Fake (1999).mp4"].dst)
    assert [(s["codec"], s["lang"]) for s in mp4["streams"] if s["type"] == "subtitle"] == [("mov_text", "eng")]
    assert not os.path.exists(rows["Old.Fake.Movie.1987.avi"].src)           # the .avi is in the Trash...
    assert embed.subtitle_langs(embed.streams(rows["Old.Fake.Movie.1987.avi"].dst)) == {"en"}   # ...an .mkv now
    assert os.path.exists(root / "Movies/Mine (2010)/Mine (2010).en.srt")     # your own .srt stays
    assert not any(n.startswith(PARTIAL_PREFIX) for _, _, fs in os.walk(root) for n in fs)
    assert len(os.listdir(root / f".Trash-{os.getuid()}" / "files")) == 4               # originals kept in the drive's Trash

    undo = undo_batch(h, rep.batch_id, [d], trasher)
    assert undo.undone == 4 and not undo.problems
    for n, m in rows.items():
        if n == "Nothing Online (2003).mkv":
            continue
        assert (os.path.getsize(m.src), os.stat(m.src).st_mtime_ns) == before[n]
        assert embed.subtitle_langs(embed.streams(m.src)) == set()
    assert not os.path.exists(rows["Old.Fake.Movie.1987.avi"].dst)
    h.close()


@needs_ffmpeg
def test_failed_check_leaves_original(tmp_path, fake, monkeypatch):
    d, root = _library(tmp_path, fake)
    found = find_videos([str(root / "Movies/Mine (2010)")], [d])
    plan, _ = subfetch.build_plan(found.items, [d], ["en"], client(fake), free_space=lambda drv: 10**12)
    subfetch.download_for_apply(plan, client(fake))
    src = plan.moves[0].src
    size = os.path.getsize(src)
    monkeypatch.setattr(embed, "verify", lambda *a: "The new file's length differs (1 s instead of 2 s)")
    h = History()
    rep = apply_plan(plan, h, trasher=Trasher(topdir_of=fake_topdirs(root)))
    assert rep.done == 0 and "length differs" in rep.failed[0][1]
    assert os.path.getsize(src) == size and sorted(os.listdir(os.path.dirname(src))) == ["Mine (2010).en.srt",
                                                                                         "Mine (2010).mkv"]
    assert h.ops(rep.batch_id)[0].status == FAILED
    h.close()


@needs_ffmpeg
def test_quota_reached_unticks_rows(tmp_path, fake):
    d, root = _library(tmp_path, fake)
    found = find_videos([str(root / "Movies")], [d])
    plan, _ = subfetch.build_plan(found.items, [d], ["en"], client(fake), free_space=lambda drv: 10**12)
    fake.quota = 1
    notes = subfetch.download_for_apply(plan, client(fake))
    assert len(notes) == 1 and "daily OpenSubtitles limit" in notes[0][1]
    ticked = sorted(os.path.basename(m.src) for m in plan.active())
    assert ticked == ["Fakefilm (2001).mkv", "Mine (2010).mkv"]          # one download + the local file


@needs_ffmpeg
def test_recovery_after_crash_between_trash_and_rename(tmp_path, fake):
    """Simulate a crash after the verified new file was written and the original trashed."""
    d, root = _library(tmp_path, fake)
    src = root / "Movies/Mine (2010)/Mine (2010).mkv"
    h = History()
    batch = h.start_batch("subtitles", "Embed subtitles")
    op = h.add_op(batch, 1, "remux", d.uuid, "", str(src.relative_to(root)), src.stat().st_size,
                  dst_rel=str(src.relative_to(root)))
    partial = src.parent / f"{PARTIAL_PREFIX}{op}"
    embed.remux(str(src), [{"path": str(src.with_name("Mine (2010).en.srt")), "lang": "en", "title": "English"}],
                str(partial))
    trasher = Trasher(topdir_of=fake_topdirs(root))
    trasher.trash(str(src))
    assert recover_interrupted(h, [d], trasher) == 1
    o = h.ops(batch)[0]
    assert o.status == DONE and o.trash_rel and src.exists() and not partial.exists()
    assert embed.subtitle_langs(embed.streams(str(src))) == {"en"}
    h.finish_batch(batch)
    assert undo_batch(h, batch, [d], trasher).undone == 1
    assert embed.subtitle_langs(embed.streams(str(src))) == set()
    h.close()


@needs_ffmpeg
def test_free_space_counts_trashed_originals(tmp_path, fake):
    d, root = _library(tmp_path, fake)
    found = find_videos([str(root / "Movies")], [d])
    one = os.path.getsize(root / "Movies/Mine (2010)/Mine (2010).mkv")
    plan, _ = subfetch.build_plan(found.items, [d], ["en"], client(fake), free_space=lambda drv: one * 2)
    probs = [p for m in plan.moves for p in m.problems if "free space" in p]
    assert probs and "Trash" in probs[0]


@needs_ffmpeg
def test_only_search_terms_are_sent(tmp_path, fake):
    d, root = _library(tmp_path, fake)
    found = find_videos([str(root)], [d])
    plan, _ = subfetch.build_plan(found.items, [d], ["en"], client(fake), free_space=lambda drv: 10**12)
    subfetch.download_for_apply(plan, client(fake))
    sent = " ".join(str(r.url) + r.content.decode("utf-8", "replace") for r in fake.requests)
    for private in (str(tmp_path), "media", "Movies", "Downloads", ".mkv", ".avi", "MEDIA-1"):
        assert private not in sent.replace("api.opensubtitles.com", "").replace("dl.example", "")
    allowed = {"languages", "moviehash", "query", "year", "type", "tmdb_id", "parent_tmdb_id",
               "season_number", "episode_number"}
    for r in fake.requests:
        assert set(r.url.params) <= allowed
        if r.content:
            assert set(json.loads(r.content)) <= {"username", "password", "file_id", "sub_format"}


@needs_ffmpeg
def test_dialog_finds_and_embeds(qtbot, tmp_path, fake, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from mediasweep.core import trash as trash_mod
    from mediasweep.ui.subtitles_dialog import SubtitlesDialog

    d, root = _library(tmp_path, fake)
    monkeypatch.setattr(trash_mod, "find_topdir", fake_topdirs(root))
    cfg = Config(opensubtitles_api_key="oskey", opensubtitles_username="tester", opensubtitles_password="pw")

    class Panel:
        drives = [d]

        def selected_roots(self):
            return [str(root / "Movies")]

    dlg = SubtitlesDialog(Panel(), cfg, lambda: None)
    qtbot.addWidget(dlg)
    assert "English" in dlg.langs.text()
    dlg.find()
    qtbot.waitUntil(lambda: dlg.preview.model is not None, timeout=30000)
    assert "4 ready" not in dlg.status.text() and "3 ready" in dlg.status.text()
    assert "1 already has your languages" in dlg.status.text() and "downloads 2 subtitles" in dlg.status.text()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    dlg.preview.apply_btn.click()
    qtbot.waitUntil(lambda: dlg.applied_batch is not None, timeout=60000)
    assert dlg.status.text().startswith("Added subtitles to 3 videos")
    h = History()
    ops = h.ops(dlg.applied_batch)
    assert [o.op for o in ops] == ["remux"] * 3 and all(o.status == DONE for o in ops)
    h.close()


def test_settings_save_subtitle_options(qtbot):
    from mediasweep.ui.settings_dialog import SettingsDialog

    cfg = Config()
    dlg = SettingsDialog(cfg, [])
    qtbot.addWidget(dlg)
    dlg.os_key.setText(" k ")
    dlg.os_user.setText("someone")
    dlg.os_pass.setText("secret")
    dlg.sub_langs.setText("EN, fr ; pt_br, en")
    dlg.sub_hi.setChecked(True)
    dlg._save()
    again = Config.load()
    assert (again.opensubtitles_api_key, again.opensubtitles_username, again.subtitle_languages,
            again.subtitle_hearing_impaired) == ("k", "someone", ["en", "fr", "pt-BR"], True)
    assert stat.S_IMODE(Config.path().stat().st_mode) == 0o600


@needs_ffmpeg
@pytest.mark.parametrize("ext", [".mkv", ".mp4"])
def test_adds_second_language_keeps_existing_track(tmp_path, fake, ext):
    root = tmp_path / "m"
    d = make_drive(root, "M-1")
    v = clip(root / f"Movies/Twin Lights (2005)/Twin Lights (2005){ext}", with_sub_lang="eng")
    fake.add(title="Twin Lights", year=2005, lang="fr", release="Twin.Lights.2005.FRENCH", text="Bonjour à tous")
    fake.add(title="Twin Lights", year=2005, lang="en", release="Twin.Lights.2005", text="Not needed")
    found = find_videos([str(root)], [d])
    plan, stats = subfetch.build_plan(found.items, [d], ["en", "fr"], client(fake), free_space=lambda drv: 10**12)
    (row,) = plan.moves
    assert not stats.errors, stats.errors
    assert [c.lang for c in row.info["choices"]] == ["fr"] and row.info["existing"] == ["en"]
    subfetch.download_for_apply(plan, client(fake))
    rep = apply_plan(plan, History(), trasher=Trasher(topdir_of=fake_topdirs(root)))
    assert rep.done == 1, rep.failed
    subs = [s for s in embed.streams(str(v))["streams"] if s["type"] == "subtitle"]
    assert [embed.lang2(s["lang"]) for s in subs] == ["en", "fr"]
    text = subprocess.run(["ffmpeg", "-v", "error", "-i", str(v), "-map", "0:s:1", "-f", "srt", "-"],
                          capture_output=True).stdout.decode()
    assert "Bonjour à tous" in text                                    # UTF-8 kept
