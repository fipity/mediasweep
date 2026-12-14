"""Phase 5: subtitles travel with their video, junk clean-up, folders left empty."""

import pytest
from conftest import fake_topdirs, make_drive, write
from fake_tmdb import FakeTMDB

from mediasweep.core.config import Config
from mediasweep.core.executor import apply_plan, undo_batch
from mediasweep.core.history import History
from mediasweep.core.media import renamer
from mediasweep.core.media.extras import Subtitle, find_subtitles, is_junk, name_subtitles, tags_from
from mediasweep.core.media.tmdb import TMDB
from mediasweep.core.trash import Trasher


@pytest.mark.parametrize("text,expected", [
    (".en", ("en", False, False)),
    (".eng.forced", ("en", True, False)),
    ("2_English", ("en", False, False)),
    (".en.sdh", ("en", False, True)),
    (".fr.hi", ("fr", False, True)),
    (".it", ("it", False, False)),
    (".pt-BR", ("pt", False, False)),
    ("No.Country.For.Old.Men", ("", False, False)),
    ("", ("", False, False)),
])
def test_language_tags(text, expected):
    assert tags_from(text) == expected


def test_subtitle_names_number_duplicates_and_keep_idx_pairs():
    subs = [Subtitle("/d/Subs/2_English.srt", "en"), Subtitle("/d/Subs/3_French.srt", "fr"),
            Subtitle("/d/Subs/4_English.srt", "en"), Subtitle("/d/movie.idx", "en", forced=True),
            Subtitle("/d/movie.sub", "en", forced=True)]
    names = name_subtitles("Heat (1995)", subs)
    assert names["/d/Subs/2_English.srt"] == "Heat (1995).en.srt"
    assert names["/d/Subs/4_English.srt"] == "Heat (1995).2.en.srt"
    assert names["/d/Subs/3_French.srt"] == "Heat (1995).fr.srt"
    assert names["/d/movie.idx"] == "Heat (1995).en.forced.idx"
    assert names["/d/movie.sub"] == "Heat (1995).en.forced.sub"


def test_find_subtitles():
    files = {
        "/dl": ["/dl/A.2001.mkv", "/dl/A.2001.en.srt", "/dl/B.2002.mkv", "/dl/random.srt"],
        "/dl/Pack": ["/dl/Pack/S.S01E01.mkv", "/dl/Pack/S.S01E02.mkv", "/dl/Pack/S.S01E01.eng.forced.srt"],
        "/dl/Pack/Subs/S.S01E02": ["/dl/Pack/Subs/S.S01E02/2_English.srt"],
        "/dl/Rel": ["/dl/Rel/Movie.mkv", "/dl/Rel/English.srt"],
        "/dl/Rel/Subs": ["/dl/Rel/Subs/3_French.srt"],
    }
    vids = ["/dl/A.2001.mkv", "/dl/B.2002.mkv", "/dl/Pack/S.S01E01.mkv", "/dl/Pack/S.S01E02.mkv", "/dl/Rel/Movie.mkv"]
    found = find_subtitles(vids, files)

    def got(v):
        return sorted((s.path.rsplit("/", 1)[1], s.lang, s.forced) for s in found[v])

    assert got("/dl/A.2001.mkv") == [("A.2001.en.srt", "en", False)]
    assert got("/dl/B.2002.mkv") == []  # random.srt in a folder of several videos: not guessed
    assert got("/dl/Pack/S.S01E01.mkv") == [("S.S01E01.eng.forced.srt", "en", True)]
    assert got("/dl/Pack/S.S01E02.mkv") == [("2_English.srt", "en", False)]
    assert got("/dl/Rel/Movie.mkv") == [("3_French.srt", "fr", False), ("English.srt", "en", False)]


def test_junk_rules():
    assert is_junk("/r/RARBG.txt", 10, False) and is_junk("/r/x.nfo", 10, False) and is_junk("/r/Thumbs.db", 1, False)
    assert not is_junk("/r/cover.jpg", 10, False) and not is_junk("/r/movie.mkv", 10, False)
    for mine in ("readme.txt", "notes.txt", "Episode guide.html", "Contents.txt"):
        assert not is_junk(f"/r/{mine}", 10, False)
    for ad in ("Torrent Downloaded From ExtraTorrent.cc.txt", "WWW.YTS.MX.txt", "Downloaded from YIFY.html"):
        assert is_junk(f"/r/{ad}", 10, False)
    assert is_junk("/r/sample.mkv", 10, True) and not is_junk("/r/sample.mkv", 2 * 1024**3, True)


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "disk"
    d = make_drive(root, "DISK-1", label="Media")
    dl = root / "Downloads"
    rel = dl / "The.Matrix.1999.1080p.BluRay.x264-GRP"
    write(rel / "The.Matrix.1999.1080p.BluRay.x264-GRP.mkv", "matrix")
    write(rel / "The.Matrix.1999.1080p.BluRay.x264-GRP.nfo", "nfo")
    write(rel / "RARBG.txt", "ad")
    write(rel / "Sample" / "the.matrix.sample.mkv", "sample")
    write(rel / "Subs" / "2_English.srt", "en")
    write(rel / "Subs" / "3_French.srt", "fr")
    write(rel / "Subs" / "4_English.srt", "en2")
    bb = dl / "Breaking.Bad.S01.720p"
    write(bb / "Breaking.Bad.S01E01.720p.mkv", "e1")
    write(bb / "Breaking.Bad.S01E02.720p.mkv", "e2")
    write(bb / "Breaking.Bad.S01E01.720p.en.srt", "e1 subs")
    write(bb / "Subs" / "Breaking.Bad.S01E02.720p" / "2_English.srt", "e2 subs")
    write(bb / "cover.jpg", "keep me")
    mixed = dl / "Mixed"
    write(mixed / "The.Office.US.S02E01E02.HDTV.mkv", "office")
    write(mixed / "VID_20240101_101010.mp4", "my video")
    write(mixed / "readme.txt", "mine")
    solo = dl / "Office.Only"  # a release-looking folder with the owner's own note in it
    write(solo / "The.Office.US.S02E03.HDTV.mkv", "office3")
    write(solo / "readme.txt", "my note")
    write(dl / "notes.txt", "mine too")
    cfg = Config(library_roots={"DISK-1": "Library"}, clean_junk=True)
    return d, root, cfg


@pytest.fixture
def tmdb(tmp_path):
    t = TMDB("goodkey", transport=FakeTMDB().transport(), cache_path=tmp_path / "t.db",
             poster_dir=tmp_path / "posters", min_interval=0)
    yield t
    t.close()


def _plan(d, root, cfg, tmdb):
    found = renamer.find_videos([str(root / "Downloads")], [d])
    renamer.lookup(found.items, tmdb)
    return renamer.build_plan(found.items, [d], cfg, found)


def test_subtitles_junk_and_empty_folders_apply_and_undo(library, tmdb, tmp_path):
    d, root, cfg = library
    plan = _plan(d, root, cfg, tmdb)
    rows = {m.src.split("Downloads/")[1]: m for m in plan.moves}
    movie = "Library/Movies/The Matrix (1999)/The Matrix (1999)"
    assert rows["The.Matrix.1999.1080p.BluRay.x264-GRP/Subs/2_English.srt"].dst_rel == movie + ".en.srt"
    assert rows["The.Matrix.1999.1080p.BluRay.x264-GRP/Subs/4_English.srt"].dst_rel == movie + ".2.en.srt"
    assert rows["The.Matrix.1999.1080p.BluRay.x264-GRP/Subs/3_French.srt"].dst_rel == movie + ".fr.srt"
    ep2 = rows["Breaking.Bad.S01.720p/Subs/Breaking.Bad.S01E02.720p/2_English.srt"]
    assert ep2.dst_rel.endswith("S01E02 - Cat's in the Bag....en.srt")
    junk = sorted(k for k, m in rows.items() if m.action == "trash")
    assert junk == ["The.Matrix.1999.1080p.BluRay.x264-GRP/RARBG.txt",
                    "The.Matrix.1999.1080p.BluRay.x264-GRP/Sample/the.matrix.sample.mkv",
                    "The.Matrix.1999.1080p.BluRay.x264-GRP/The.Matrix.1999.1080p.BluRay.x264-GRP.nfo"]
    # Never junk outside a release folder, never the scan root or a folder with personal videos
    assert "Mixed/readme.txt" not in rows and "notes.txt" not in rows and "Office.Only/readme.txt" not in rows
    assert not any("Mixed" in c for c in plan.cleanup_dirs)
    assert str(root / "Downloads") not in plan.cleanup_dirs

    h = History(tmp_path / "h.db")
    trasher = Trasher(topdir_of=fake_topdirs(root), uid=1000)
    rep = apply_plan(plan, h, trasher=trasher)
    assert not rep.failed, rep.failed
    assert len(rep.trashed) == 3
    assert not (root / "Downloads" / "The.Matrix.1999.1080p.BluRay.x264-GRP").exists()  # emptied, removed
    assert (root / "Downloads" / "Breaking.Bad.S01.720p" / "cover.jpg").exists()      # not empty: kept
    assert not (root / "Downloads" / "Breaking.Bad.S01.720p" / "Subs").exists()
    assert (root / f"{movie}.fr.srt").read_text() == "fr"
    assert (root / "Downloads" / "Mixed" / "readme.txt").exists()
    assert (root / "Downloads" / "Office.Only" / "readme.txt").read_text() == "my note"
    assert (root / ".Trash-1000" / "files" / "RARBG.txt").exists()  # the drive's own Trash

    undo = undo_batch(h, rep.batch_id, [d], trasher=trasher)
    assert not undo.problems, undo.problems
    assert (root / "Downloads" / "The.Matrix.1999.1080p.BluRay.x264-GRP" / "Sample" / "the.matrix.sample.mkv").read_text() == "sample"
    assert (root / "Downloads" / "The.Matrix.1999.1080p.BluRay.x264-GRP" / "RARBG.txt").read_text() == "ad"
    assert (root / "Downloads" / "Breaking.Bad.S01.720p" / "Subs" / "Breaking.Bad.S01E02.720p" / "2_English.srt").exists()
    assert not (root / "Library").exists()
    h.close()


def test_junk_off_by_default_and_unticked_video_keeps_its_extras(library, tmdb):
    d, root, cfg = library
    plain = _plan(d, root, Config(library_roots={"DISK-1": "Library"}), tmdb)
    assert not any(m.action == "trash" for m in plain.moves)
    sample = next(m for m in plain.moves if "sample" in m.src)
    assert "junk clean-up" in sample.problems[0]
    assert Config().clean_junk is False and Config().move_subtitles and Config().remove_empty_folders

    plan = _plan(d, root, cfg, tmdb)
    matrix = next(m for m in plan.moves if m.src.endswith("x264-GRP.mkv"))
    matrix.checked = False
    dropped = renamer.prepare_apply(plan)
    assert dropped == 5  # 3 subtitles + .nfo + RARBG.txt stay with the movie
    left = [m for m in plan.moves if "x264-GRP/" in m.src and m.checked]
    assert [m.src.rsplit("/", 1)[1] for m in left] == ["the.matrix.sample.mkv"]  # a sample is junk on its own


def test_option_change_rebuild_keeps_ticks(library, tmdb):
    d, root, cfg = library
    plan = _plan(d, root, cfg, tmdb)
    office = next(m for m in plan.moves if "Office" in m.src)
    office.checked = False
    cfg.clean_junk = False
    cfg.move_subtitles = False
    renamer.rebuild(plan, [d], cfg)
    assert not any(m.action == "trash" or "subtitle_of" in m.info for m in plan.moves)
    assert not next(m for m in plan.moves if "Office" in m.src).checked
