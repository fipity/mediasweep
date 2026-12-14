"""Small OpenSubtitles.com (REST API v1) client.

What is sent: the API key, your OpenSubtitles login (only to log in), and per video a
search made of the wanted languages, the OpenSubtitles file fingerprint (size plus a sum
of the first and last 64 KB, see movie_hash), and the TMDB id or title/year/season/episode.
Never paths, folder names, other file details or GPS.

The login token (valid 24 h) is cached in ~/.cache/mediasweep/opensubtitles-token.json
(mode 0600); the password is never written anywhere by this module.
"""

from __future__ import annotations

import json
import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from ... import __version__
from .. import paths

API = "https://api.opensubtitles.com/api/v1"
USER_AGENT = f"mediasweep v{__version__}"
TOKEN_TTL = 23 * 3600  # tokens last 24 h; renew a little early
HASH_CHUNK = 65536


class OpenSubsError(Exception):
    pass


class OpenSubsAuthError(OpenSubsError):
    pass


class QuotaReached(OpenSubsError):
    def __init__(self, message: str, reset: str = ""):
        super().__init__(message)
        self.reset = reset


@dataclass
class Candidate:
    file_id: int
    file_name: str
    language: str             # "en", "pt-BR", ...
    release: str
    downloads: int = 0
    hearing_impaired: bool = False
    foreign_parts_only: bool = False   # "forced" subtitles: only the foreign-language parts
    machine_translated: bool = False
    from_trusted: bool = False
    moviehash_match: bool = False
    title: str = ""
    year: int | None = None
    tmdb_id: int | None = None
    parent_tmdb_id: int | None = None
    season: int | None = None
    episode: int | None = None
    files: int = 1             # >1: split over several CDs (not used)


def movie_hash(path: str) -> str | None:
    """OpenSubtitles' fingerprint: file size + 64-bit little-endian sums of the first and last 64 KB.
    Reads only those 128 KB. None for files under 128 KB."""
    try:
        size = os.path.getsize(path)
        if size < HASH_CHUNK * 2:
            return None
        h = size
        with open(path, "rb") as f:
            for offset in (0, size - HASH_CHUNK):
                f.seek(offset)
                buf = f.read(HASH_CHUNK)
                if len(buf) != HASH_CHUNK:
                    return None
                for (v,) in struct.iter_unpack("<Q", buf):
                    h = (h + v) & 0xFFFFFFFFFFFFFFFF
        return f"{h:016x}"
    except OSError:
        return None


def _candidate(item: dict) -> Candidate | None:
    a = item.get("attributes") or {}
    files = a.get("files") or []
    if not files:
        return None
    fd = a.get("feature_details") or {}

    def num(v):
        try:
            return int(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    return Candidate(
        file_id=int(files[0].get("file_id")), file_name=str(files[0].get("file_name") or ""),
        language=str(a.get("language") or ""), release=str(a.get("release") or ""),
        downloads=int(a.get("download_count") or 0), hearing_impaired=bool(a.get("hearing_impaired")),
        foreign_parts_only=bool(a.get("foreign_parts_only")),
        machine_translated=bool(a.get("machine_translated") or a.get("ai_translated")),
        from_trusted=bool(a.get("from_trusted")), moviehash_match=bool(a.get("moviehash_match")),
        title=str(fd.get("parent_title") or fd.get("title") or fd.get("movie_name") or ""),
        year=num(fd.get("year")), tmdb_id=num(fd.get("tmdb_id")), parent_tmdb_id=num(fd.get("parent_tmdb_id")),
        season=num(fd.get("season_number")), episode=num(fd.get("episode_number")), files=len(files))


class OpenSubtitles:
    def __init__(self, api_key: str, username: str = "", password: str = "",
                 transport: httpx.BaseTransport | None = None, min_interval: float = 0.25,
                 token_path: Path | str | None = None):
        if not api_key:
            raise OpenSubsAuthError("No OpenSubtitles API key set. Add it in Settings.")
        self.api_key = api_key.strip()
        self.username, self.password = username.strip(), password
        self.token_path = Path(token_path) if token_path else paths.ensure(paths.cache_dir()) / \
            "opensubtitles-token.json"
        self.base = API
        self.http = httpx.Client(timeout=30, transport=transport, follow_redirects=True,
                                 headers={"User-Agent": USER_AGENT})
        self.min_interval = min_interval
        self._last = 0.0
        self.token: str | None = None
        self._load_token()

    def close(self) -> None:
        self.http.close()

    # Token -------------------------------------------------------------------

    def _load_token(self) -> None:
        try:
            data = json.loads(self.token_path.read_text())
        except (OSError, ValueError):
            return
        if data.get("user") == self.username and data.get("expires", 0) > time.time() and data.get("token"):
            self.token = data["token"]
            self.base = data.get("base") or API

    def _save_token(self) -> None:
        tmp = self.token_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"user": self.username, "token": self.token, "base": self.base,
                       "expires": time.time() + TOKEN_TTL}, fh)
        os.replace(tmp, self.token_path)

    def _drop_token(self) -> None:
        self.token = None
        self.base = API
        try:
            self.token_path.unlink()  # our own cache file
        except OSError:
            pass

    def login(self) -> None:
        if not self.username or not self.password:
            raise OpenSubsAuthError("Downloading needs your OpenSubtitles username and password (Settings).")
        data = self._request("POST", "/login", json={"username": self.username, "password": self.password},
                             auth=False)
        if not data.get("token"):
            raise OpenSubsAuthError("OpenSubtitles didn't accept the login.")
        self.token = data["token"]
        host = str(data.get("base_url") or "").strip().strip("/")
        if host:
            self.base = (host if host.startswith("http") else f"https://{host}") + \
                ("" if host.endswith("/api/v1") else "/api/v1")
        self._save_token()

    # HTTP --------------------------------------------------------------------

    def _request(self, method: str, path: str, params: dict | None = None, json: dict | None = None,
                 auth: bool = False) -> dict:
        if auth and not self.token:
            self.login()
        if params:  # the API wants sorted, lower-case parameters (else it redirects)
            params = {k.lower(): (str(v).lower() if not isinstance(v, bool) else str(v).lower())
                      for k, v in sorted(params.items()) if v not in (None, "")}
        relogged = False
        for attempt in range(6):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            headers = {"Api-Key": self.api_key, "Accept": "application/json"}
            if auth and self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            try:
                r = self.http.request(method, self.base + path, params=params, json=json, headers=headers)
            except httpx.HTTPError as exc:
                raise OpenSubsError(f"Couldn't reach OpenSubtitles: {exc.__class__.__name__}") from None
            finally:
                self._last = time.monotonic()
            if r.status_code == 429:
                try:
                    delay = float(r.headers.get("Retry-After", 1))
                except ValueError:
                    delay = 1.0
                time.sleep(min(max(delay, 0.5), 10) if self.min_interval else 0)
                continue
            if r.status_code == 401:
                if auth and not relogged and self.username:
                    relogged = True
                    self._drop_token()
                    self.login()
                    continue
                raise OpenSubsAuthError("OpenSubtitles rejected the API key or login. Check them in Settings.")
            if r.status_code in (406, 407):
                body = _json(r)
                raise QuotaReached(body.get("message") or "Daily OpenSubtitles download limit reached.",
                                   str(body.get("reset_time_utc") or body.get("reset_time") or ""))
            if r.status_code in (403, 414, 415):
                raise OpenSubsAuthError(f"OpenSubtitles refused the request ({r.status_code}). "
                                        "Check the API key in Settings.")
            if r.status_code >= 400:
                raise OpenSubsError(f"OpenSubtitles answered {r.status_code}")
            return _json(r)
        raise OpenSubsError("OpenSubtitles is busy (too many requests); try again later.")

    # API ---------------------------------------------------------------------

    def search(self, languages: list[str], **criteria) -> list[Candidate]:
        """criteria: moviehash, tmdb_id, parent_tmdb_id, query, year, season_number, episode_number, type."""
        params = dict(criteria)
        params["languages"] = ",".join(sorted({lang.lower() for lang in languages}))
        data = self._request("GET", "/subtitles", params=params)
        out = []
        for item in data.get("data") or []:
            try:
                c = _candidate(item)
            except (TypeError, ValueError):
                c = None
            if c:
                out.append(c)
        return out

    def download(self, file_id: int) -> tuple[bytes, int]:
        """The subtitle file's bytes and the downloads left today."""
        data = self._request("POST", "/download", json={"file_id": int(file_id), "sub_format": "srt"}, auth=True)
        link = data.get("link")
        remaining = int(data.get("remaining") if data.get("remaining") is not None else 1)
        if not link:
            if remaining <= 0:
                raise QuotaReached(data.get("message") or "Daily OpenSubtitles download limit reached.",
                                   str(data.get("reset_time_utc") or ""))
            raise OpenSubsError(data.get("message") or "OpenSubtitles gave no download link.")
        try:
            r = self.http.get(link)  # temporary file link: no key or token sent
        except httpx.HTTPError as exc:
            raise OpenSubsError(f"Couldn't download the subtitle: {exc.__class__.__name__}") from None
        if r.status_code != 200 or not r.content:
            raise OpenSubsError(f"Subtitle download failed ({r.status_code})")
        return r.content, remaining

    def user_info(self) -> dict:
        """{"allowed_downloads", "remaining_downloads", "level", ...} for the logged-in user."""
        return (self._request("GET", "/infos/user", auth=True).get("data") or {})


def _json(r: httpx.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def client_for(config) -> OpenSubtitles:
    """The one place the app creates an OpenSubtitles client (tests replace this)."""
    return OpenSubtitles(config.opensubs_key(), config.opensubs_user(), config.opensubs_password())
