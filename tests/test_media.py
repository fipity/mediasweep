import sqlite3

import pytest
from conftest import make_drive, write
from fake_tmdb import FakeTMDB

from mediasweep.core.config import Config
from mediasweep.core.executor import apply_plan, undo_batch
from mediasweep.core.history import History
from mediasweep.core.media import renamer
from mediasweep.core.media.match import find_movie, find_show, norm
from mediasweep.core.media.naming import MediaMatch, library_relpath
from mediasweep.core.media.parse import is_personal_video, parse
from mediasweep.core.media.tmdb import TMDB, TMDBAuthError, TMDBError


@pytest.fixture
def fake():
    return FakeTMDB()


@pytest.fixture
def tmdb(fake, tmp_path):
    t = TMDB("goodkey", transport=fake.transport(), cache_path=tmp_path / "tmdb.db",
             poster_dir=tmp_path / "posters", min_interval=0)
    yield t
    t.close()


# --- parsing -----------------------------------------------------------------

@pytest.mark.parametrize("path,kind,title,year,season,eps", [
    ("The.Matrix.1999.1080p.BluRay.x264-GRP/The.Matrix.1999.1080p.BluRay.x264-GRP.mkv", "movie", "The Matrix", 1999, None, []),
    ("Downloads/Breaking.Bad.S01E01.Pilot.720p.mkv", "episode", "Breaking Bad", None, 1, [1]),
    ("TV/Show Name/Season 2/03 - Something.mkv", "episode", "Show Name", None, 2, [3]),
    ("The.Office.US.S02E01E02.HDTV.mkv", "episode", "The Office", None, 2, [1, 2]),
    ("Mission Impossible - Fallout (2018).mp4", "movie", "Mission Impossible", 2018, None, []),
])
def test_parse(path, kind, title, year, season, eps):
    g = parse(path)
    assert (g.kind, g.title, g.year, g.season, g.episodes) == (kind, title, year, season, eps)


def test_parse_extras():
    assert parse("The.Office.US.S02E01.mkv").country == "US"
    assert parse("Kill Bill Vol 1 CD1.avi").part == 1
    assert parse("Movie.Name.2010-sample.mkv").is_sample
    assert parse("Movies/sample.mkv").is_sample
    assert parse("Camera/VID_20241225_101010.mp4").kind == "personal"
    assert parse("Mission Impossible - Fallout (2018).mp4").search_titles[0] == "Mission Impossible Fallout"
    for name in ["Moving.Art.mkv", "Videodrome.1983.mkv", "Dune.2021.mkv"]:
        assert not is_personal_video(name)
    for name in ["PXL_20240101_120000123.mp4", "GOPR0012.MP4", "IMG_1234.MOV", "00012.MTS",
                 "Screencast From 2026-11-26 08-10-04.webm"]:
        assert is_personal_video(name)


# --- naming ------------------------------------------------------------------

def test_movie_and_tv_names():
    mv = MediaMatch("movie", "Mission: Impossible - Fallout", 2018)
    assert library_relpath(mv, ".mkv", "posix") == \
        "Mission: Impossible - Fallout (2018)/Mission: Impossible - Fallout (2018).mkv"
    assert library_relpath(mv, ".mkv", "exfat") == \
        "Mission - Impossible - Fallout (2018)/Mission - Impossible - Fallout (2018).mkv"
    assert library_relpath(MediaMatch("movie", "Kill Bill", 2003, part=1), ".avi", "posix") == \
        "Kill Bill (2003)/Kill Bill (2003) - pt1.avi"
    ep = MediaMatch("episode", "Breaking Bad", 2008, season=1, episodes=[1], episode_titles=["Pilot"])
    assert library_relpath(ep, ".mkv", "posix") == \
        "Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mkv"
    multi = MediaMatch("episode", "The Office", 2005, season=2, episodes=[1, 2],
                       episode_titles=["The Dundies", "Sexual Harassment"])
    assert library_relpath(multi, ".mkv", "posix") == \
        "The Office (2005)/Season 02/The Office (2005) - S02E01-E02 - The Dundies & Sexual Harassment.mkv"
    special = MediaMatch("episode", "Bluey", 2018, season=0, episodes=[3], episode_titles=[""])
    assert library_relpath(special, ".mp4", "posix") == "Bluey (2018)/Season 00/Bluey (2018) - S00E03.mp4"
    weird = MediaMatch("episode", "What If...?", 2021, season=1, episodes=[1], episode_titles=["What If... Captain Carter?"])
    assert library_relpath(weird, ".mkv", "vfat") == \
        "What If... (2021)/Season 01/What If... (2021) - S01E01 - What If... Captain Carter.mkv"


# --- TMDB client -------------------------------------------------------------

def test_cache_and_key_never_stored(tmdb, fake, tmp_path):
    tmdb.search_movie("The Matrix", 1999)
    tmdb.search_movie("The Matrix", 1999)
    assert len(fake.calls) == 1
    dump = "\n".join(str(r) for r in sqlite3.connect(tmp_path / "tmdb.db").execute("SELECT * FROM http_cache"))
    assert "goodkey" not in dump


def test_bad_key_and_offline_fallback(fake, tmp_path):
    bad = TMDB("wrong", transport=fake.transport(), cache_path=tmp_path / "t.db", poster_dir=tmp_path / "p",
               min_interval=0)
    with pytest.raises(TMDBAuthError):
        bad.test_key()
    good = TMDB("goodkey", transport=fake.transport(), cache_path=tmp_path / "t.db", poster_dir=tmp_path / "p",
                min_interval=0)
    good.search_tv("Breaking Bad")
    fake.offline = True
    assert good.search_tv("Breaking Bad")  # served from cache
    with pytest.raises(TMDBError):
        good.search_tv("The Office")
    with pytest.raises(TMDBAuthError):
        TMDB("")


def test_bearer_token(tmp_path):
    fake = FakeTMDB(good_key="eyJfake.token")
    t = TMDB("eyJfake.token", transport=fake.transport(), cache_path=tmp_path / "t.db", poster_dir=tmp_path / "p",
             min_interval=0)
    assert t.test_key()
    assert "api_key" not in fake.calls[0]


def test_poster_cached(tmdb, fake):
    p = tmdb.poster("/matrix.jpg")
    assert open(p, "rb").read().startswith(b"\x89PNG")
    tmdb.poster("/matrix.jpg")
    assert sum("image.tmdb.org" in c for c in fake.calls) == 1


# --- matching ----------------------------------------------------------------

def test_matching(tmdb):
    m = find_movie(tmdb, parse("The.Matrix.1999.1080p.mkv"))
    assert m[0].tmdb_id == 603 and m[0].confidence >= 90
    mi = find_movie(tmdb, parse("Mission Impossible - Fallout (2018).mp4"))
    assert mi[0].tmdb_id == 353081 and mi[0].confidence >= 75
    office = find_show(tmdb, parse("The.Office.US.S02E01.mkv"))
    assert office[0].tmdb_id == 2316  # US version preferred because of "US" in the name
    unsure = find_movie(tmdb, parse("Some.Obscure.Film.mkv"))
    assert unsure[0].confidence < 75  # two equally good candidates
    assert norm("The Office: U.S.") == "office u s"


# --- end to end ----------------------------------------------------------------

@pytest.fixture
def library(tmp_path):
    d = make_drive(tmp_path / "disk", "DISK-1", label="Media", fstype="exfat", removable=True)
    root = tmp_path / "disk"
    write(root / "Downloads" / "The.Matrix.1999.1080p.BluRay.x264-GRP" / "The.Matrix.1999.1080p.BluRay.x264-GRP.mkv", "m")
    write(root / "Downloads" / "Breaking.Bad.S01E01.720p.mkv", "bb1")
    write(root / "Downloads" / "Breaking.Bad.S01E02.720p.mkv", "bb2")
    write(root / "Downloads" / "The.Office.US.S02E01E02.HDTV.mkv", "off")
    write(root / "Downloads" / "Some.Obscure.Film.mkv", "obscure")
    write(root / "Downloads" / "Totally.Unknown.Thing.2001.mkv", "unknown")
    write(root / "Downloads" / "The.Matrix.1999-sample.mkv", "sample")
    write(root / "Camera" / "VID_20241225_101010.mp4", "home video")
    write(root / "Downloads" / "notes.txt", "not a video")
    cfg = Config(library_roots={"DISK-1": "Media"})
    return d, root, cfg


def test_rename_end_to_end_with_undo(library, tmdb, tmp_path):
    d, root, cfg = library
    found = renamer.find_videos([str(root)], [d])
    assert [p.split("/")[-1] for p in found.personal] == ["VID_20241225_101010.mp4"]
    assert len(found.items) == 7
    renamer.lookup(found.items, tmdb)
    plan = renamer.build_plan(found.items, [d], cfg)
    by_name = {m.src.split("/")[-1]: m for m in plan.moves}

    def rel(name):
        return by_name[name].dst_rel

    assert rel("The.Matrix.1999.1080p.BluRay.x264-GRP.mkv") == "Media/Movies/The Matrix (1999)/The Matrix (1999).mkv"
    assert rel("Breaking.Bad.S01E01.720p.mkv") == \
        "Media/TV Shows/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01 - Pilot.mkv"
    # Dots inside a name are fine on exFAT; only a trailing dot at the very end isn't
    assert rel("Breaking.Bad.S01E02.720p.mkv").endswith("S01E02 - Cat's in the Bag....mkv")
    assert rel("The.Office.US.S02E01E02.HDTV.mkv").endswith(
        "The Office (2005) - S02E01-E02 - The Dundies & Sexual Harassment.mkv")
    assert by_name["Some.Obscure.Film.mkv"].info["unsure"] and not by_name["Some.Obscure.Film.mkv"].checked
    assert "No match" in by_name["Totally.Unknown.Thing.2001.mkv"].problems[0]
    assert "Sample" in by_name["The.Matrix.1999-sample.mkv"].problems[0]

    h = History(tmp_path / "h.db")
    rep = apply_plan(plan, h)
    assert rep.done == 4, rep.failed
    assert (root / "Media" / "Movies" / "The Matrix (1999)" / "The Matrix (1999).mkv").read_text() == "m"
    undo = undo_batch(h, rep.batch_id, [d])
    assert undo.undone == 4 and not undo.problems
    assert (root / "Downloads" / "Breaking.Bad.S01E01.720p.mkv").read_text() == "bb1"
    assert not (root / "Media").exists()
    h.close()


def test_no_library_folder_blocks(library, tmdb):
    d, root, _ = library
    found = renamer.find_videos([str(root / "Downloads")], [d])
    renamer.lookup(found.items, tmdb)
    plan = renamer.build_plan(found.items, [d], Config())
    matrix = next(m for m in plan.moves if "Matrix.1999.1080p" in m.src)
    assert "library folder" in matrix.problems[0] and not plan.active()


def test_rematch_whole_show(library, tmdb):
    d, root, cfg = library
    found = renamer.find_videos([str(root / "Downloads")], [d])
    renamer.lookup(found.items, tmdb)
    plan = renamer.build_plan(found.items, [d], cfg)
    row = next(i for i, m in enumerate(plan.moves) if "S01E01" in m.src)
    uk = MediaMatch("episode", "Breaking Bad", 2008, tmdb_id=1396)
    changed = renamer.rematch(plan, row, uk, tmdb, [d], cfg)
    assert len(changed) == 2  # both Breaking Bad episodes
    assert all(plan.moves[i].info["match"].source == "manual" and plan.moves[i].checked for i in changed)
    # A movie picked by hand for an unknown file
    unknown = next(i for i, m in enumerate(plan.moves) if "Totally.Unknown" in m.src)
    renamer.rematch(plan, unknown, MediaMatch("movie", "Totally Unknown Thing", 2001, tmdb_id=99), tmdb, [d], cfg)
    assert plan.moves[unknown].ok and plan.moves[unknown].dst_rel.endswith(
        "Totally Unknown Thing (2001)/Totally Unknown Thing (2001).mkv")


# --- regressions from the first real run (2026-12-14) ---------------------------

def test_typescript_is_not_video(tmp_path):
    from mediasweep.core.media.parse import is_video
    code = write(tmp_path / "src" / "network.ts", "export const network = 1;\n" * 40)
    assert not is_video(str(code))
    stream = tmp_path / "rec.ts"
    stream.write_bytes(b"".join(b"\x47" + b"\x00" * 187 for _ in range(4)))
    assert is_video(str(stream))
    m2ts = tmp_path / "00001.m2ts"
    m2ts.write_bytes(b"".join(b"\x00\x00\x00\x00\x47" + b"\x00" * 187 for _ in range(4)))
    assert is_video(str(m2ts))
    assert not is_video(str(write(tmp_path / "x.mts", "nope")))


def test_renamer_skips_hidden_app_and_code_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    d = make_drive(tmp_path, "HOME-1")
    write(tmp_path / ".claude" / "plugins" / "The.Matrix.1999.mkv", "x")
    write(tmp_path / "snap" / "app" / "common" / "Dune.2021.mkv", "x")
    write(tmp_path / "proj" / "node_modules" / "pkg" / "Alien.1979.mp4", "x")
    write(tmp_path / "Videos" / "Heat.1995.mkv", "x")
    found = renamer.find_videos([str(tmp_path)], [d])
    assert [i.path.split("/")[-1] for i in found.items] == ["Heat.1995.mkv"]


def test_movie_without_year_is_never_ticked(tmdb):
    m = find_movie(tmdb, parse("src/lessons/The.Matrix.mkv"))
    assert m[0].tmdb_id == 603 and m[0].confidence < 75
