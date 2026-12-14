"""Pick the best TMDB result for a parsed filename, with a 0-100 confidence."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from .naming import MediaMatch
from .parse import MediaGuess
from .tmdb import TMDB

SURE = 75  # at or above: ticked by default; below: shown as "unsure", unticked


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = re.sub(r"^(the|a|an) ", "", s)
    return s


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and len(date) >= 4 and date[:4].isdigit() else None


def score(query: str, year: int | None, title: str, original: str, cand_year: int | None) -> float:
    q = norm(query)
    sim = max(SequenceMatcher(None, q, norm(title)).ratio(), SequenceMatcher(None, q, norm(original)).ratio())
    if year and cand_year:
        y = 1.0 if year == cand_year else 0.6 if abs(year - cand_year) == 1 else 0.0
    else:
        y = 0.5
    return 100 * (0.7 * sim + 0.3 * y)


def _rank(results: list[dict], guess: MediaGuess, kind: str) -> list[MediaMatch]:
    out = []
    for r in results:
        if kind == "movie":
            title, orig, cy = r.get("title", ""), r.get("original_title", ""), _year(r.get("release_date"))
        else:
            title, orig, cy = r.get("name", ""), r.get("original_name", ""), _year(r.get("first_air_date"))
        best = max(score(q, guess.year, title, orig, cy) for q in guess.search_titles)
        if guess.country and guess.country in (r.get("origin_country") or []):
            best += 5
        best += min(r.get("popularity", 0) or 0, 100) / 100  # tiny tie-breaker
        out.append(MediaMatch(kind=kind, title=title, year=cy, tmdb_id=r.get("id"),
                              poster_path=r.get("poster_path"), confidence=int(min(best, 100))))
    out.sort(key=lambda m: m.confidence, reverse=True)
    if len(out) > 1 and out[0].confidence - out[1].confidence < 5:
        out[0].confidence = max(0, out[0].confidence - 15)  # two near-identical candidates: unsure
    return out


def find_movie(tmdb: TMDB, guess: MediaGuess) -> list[MediaMatch]:
    results: dict[int, dict] = {}
    for q in guess.search_titles:
        for r in tmdb.search_movie(q, guess.year) or (tmdb.search_movie(q) if guess.year else []):
            results.setdefault(r["id"], r)
    ranked = _rank(list(results.values()), guess, "movie")[:10]
    if not guess.year:
        # Without a year in the name, a one-word title ("Uplift", "Network") matches far too
        # easily. Show the best guess, but never tick it by default.
        for m in ranked:
            m.confidence = min(m.confidence, SURE - 1)
    return ranked


def find_show(tmdb: TMDB, guess: MediaGuess) -> list[MediaMatch]:
    results: dict[int, dict] = {}
    for q in guess.search_titles:
        for r in tmdb.search_tv(q, guess.year) or (tmdb.search_tv(q) if guess.year else []):
            results.setdefault(r["id"], r)
    return _rank(list(results.values()), guess, "episode")[:10]


def clean_episode_title(name: str) -> str:
    """TMDB says "Episode 5" when it has no real title; that adds nothing to a filename."""
    return "" if re.fullmatch(r"(Episode|Folge|Épisode|Episodio|Aflevering) \d+", name or "") else (name or "")
