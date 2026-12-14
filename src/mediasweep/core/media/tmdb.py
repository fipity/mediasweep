"""Small TMDB v3 client with a local response cache and poster cache.

- Accepts a v3 API key (sent as api_key=) or a v4 read-access token (Bearer).
- Responses are cached in ~/.cache/mediasweep/tmdb.db; the key is never stored there.
- Posters are cached in ~/.cache/mediasweep/posters/.
- The only data sent is what's needed for a lookup: a title/year query or a TMDB id.

This product uses the TMDB API but is not endorsed or certified by TMDB.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import httpx

from .. import paths

API = "https://api.themoviedb.org/3"
IMAGES = "https://image.tmdb.org/t/p/w185"
USER_AGENT = "mediasweep (desktop app)"
SEARCH_TTL = 7 * 86400
DETAIL_TTL = 30 * 86400


class TMDBError(Exception):
    pass


class TMDBAuthError(TMDBError):
    pass


class TMDB:
    def __init__(self, api_key: str, language: str = "en-AU", cache_path: Path | str | None = None,
                 poster_dir: Path | str | None = None, transport: httpx.BaseTransport | None = None,
                 min_interval: float = 0.03):
        if not api_key:
            raise TMDBAuthError("No TMDB API key set. Add it in Settings.")
        self.api_key = api_key.strip()
        self.language = language
        cache_dir = paths.ensure(paths.cache_dir())
        self.cache_path = Path(cache_path) if cache_path else cache_dir / "tmdb.db"
        self.poster_dir = Path(poster_dir) if poster_dir else paths.ensure(cache_dir / "posters")
        self.poster_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.cache_path, timeout=30)
        self.db.execute("CREATE TABLE IF NOT EXISTS http_cache (key TEXT PRIMARY KEY, body TEXT, fetched REAL)")
        self.db.commit()
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        self._bearer = self.api_key.startswith("eyJ")  # v4 read access tokens are JWTs
        if self._bearer:
            headers["Authorization"] = f"Bearer {self.api_key}"
        self.http = httpx.Client(timeout=20, headers=headers, transport=transport, follow_redirects=True)
        self.min_interval = min_interval
        self._last = 0.0
        self._lock = threading.Lock()

    def close(self) -> None:
        self.http.close()
        self.db.close()

    # Low level -----------------------------------------------------------------

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def get(self, path: str, params: dict | None = None, ttl: int = DETAIL_TTL) -> dict:
        params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        params.setdefault("language", self.language)
        key = path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
        row = self.db.execute("SELECT body, fetched FROM http_cache WHERE key=?", (key,)).fetchone()
        if row and time.time() - row[1] < ttl:
            return json.loads(row[0])
        send = dict(params)
        if not self._bearer:
            send["api_key"] = self.api_key
        for attempt in range(4):
            self._throttle()
            try:
                r = self.http.get(API + path, params=send)
            except httpx.HTTPError as exc:
                if row:  # offline: fall back to an old cached answer
                    return json.loads(row[0])
                raise TMDBError(f"Can't reach TMDB ({exc.__class__.__name__}). Check your internet connection.")
            if r.status_code == 429:
                time.sleep(float(r.headers.get("Retry-After", 1 + attempt)))
                continue
            if r.status_code == 401:
                raise TMDBAuthError("TMDB rejected the API key. Check it in Settings.")
            if r.status_code == 404:
                return {}
            if r.status_code >= 400:
                raise TMDBError(f"TMDB error {r.status_code}")
            body = r.json()
            self.db.execute("INSERT OR REPLACE INTO http_cache (key, body, fetched) VALUES (?, ?, ?)",
                            (key, json.dumps(body), time.time()))
            self.db.commit()
            return body
        raise TMDBError("TMDB is rate-limiting requests; try again in a minute.")

    # API -------------------------------------------------------------------------

    def test_key(self) -> bool:
        self.get("/configuration", {"language": None}, ttl=0)
        return True

    def search_movie(self, query: str, year: int | None = None) -> list[dict]:
        return self.get("/search/movie", {"query": query, "year": year, "include_adult": "false"},
                        SEARCH_TTL).get("results", [])

    def search_tv(self, query: str, year: int | None = None) -> list[dict]:
        return self.get("/search/tv", {"query": query, "first_air_date_year": year, "include_adult": "false"},
                        SEARCH_TTL).get("results", [])

    def movie(self, movie_id: int) -> dict:
        return self.get(f"/movie/{movie_id}")

    def tv(self, tv_id: int) -> dict:
        return self.get(f"/tv/{tv_id}")

    def season(self, tv_id: int, season: int) -> dict:
        return self.get(f"/tv/{tv_id}/season/{season}")

    def poster(self, poster_path: str | None) -> str | None:
        """Local file for a poster, downloading it once. None if unavailable."""
        if not poster_path:
            return None
        local = self.poster_dir / os.path.basename(poster_path)
        if local.exists() and local.stat().st_size > 0:
            return str(local)
        self._throttle()
        try:
            r = self.http.get(IMAGES + poster_path, headers={"Accept": "image/*"})
        except httpx.HTTPError:
            return None
        if r.status_code != 200 or not r.content:
            return None
        tmp = local.with_suffix(".part")
        tmp.write_bytes(r.content)
        os.replace(tmp, local)
        return str(local)


def client_for(config) -> TMDB:
    """The one place the app creates a TMDB client (tests replace this)."""
    return TMDB(config.tmdb_key(), config.metadata_language)
