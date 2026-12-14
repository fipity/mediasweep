"""A tiny fake TMDB for tests (httpx.MockTransport). No network is ever used."""

import struct
import zlib

import httpx


def _png(w: int = 2, h: int = 3) -> bytes:
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\x00" + b"\x80\x40\x20" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


POSTER = _png()

MOVIES = {
    "the matrix": [
        {"id": 603, "title": "The Matrix", "original_title": "The Matrix", "release_date": "1999-03-30",
         "poster_path": "/matrix.jpg", "popularity": 80},
        {"id": 604, "title": "The Matrix Reloaded", "original_title": "The Matrix Reloaded",
         "release_date": "2003-05-15", "poster_path": "/reloaded.jpg", "popularity": 50},
    ],
    "mission impossible fallout": [
        {"id": 353081, "title": "Mission: Impossible - Fallout", "original_title": "Mission: Impossible - Fallout",
         "release_date": "2018-07-13", "poster_path": "/mi6.jpg", "popularity": 60},
    ],
    "some obscure film": [
        {"id": 1, "title": "Some Obscure Film", "original_title": "", "release_date": "1990-01-01"},
        {"id": 2, "title": "Some Obscure Film", "original_title": "", "release_date": "1991-01-01"},
    ],
}
SHOWS = {
    "breaking bad": [{"id": 1396, "name": "Breaking Bad", "original_name": "Breaking Bad",
                      "first_air_date": "2008-01-20", "origin_country": ["US"], "poster_path": "/bb.jpg"}],
    "the office": [
        {"id": 2996, "name": "The Office", "original_name": "The Office", "first_air_date": "2001-07-09",
         "origin_country": ["GB"], "popularity": 30},
        {"id": 2316, "name": "The Office", "original_name": "The Office", "first_air_date": "2005-03-24",
         "origin_country": ["US"], "popularity": 90},
    ],
}
SEASONS = {
    (1396, 1): [{"episode_number": 1, "name": "Pilot"}, {"episode_number": 2, "name": "Cat's in the Bag..."},
                {"episode_number": 3, "name": "...And the Bag's in the River"}],
    (2316, 2): [{"episode_number": 1, "name": "The Dundies"}, {"episode_number": 2, "name": "Sexual Harassment"}],
    (2996, 2): [{"episode_number": 1, "name": "Episode 1"}],
}


class FakeTMDB:
    def __init__(self, good_key: str = "goodkey"):
        self.good_key = good_key
        self.calls: list[str] = []
        self.offline = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        self.calls.append(str(request.url))
        url = request.url
        if url.host == "image.tmdb.org":
            return httpx.Response(200, content=POSTER)
        key = url.params.get("api_key") or request.headers.get("Authorization", "").removeprefix("Bearer ")
        if key != self.good_key:
            return httpx.Response(401, json={"status_message": "Invalid API key"})
        path = url.path.removeprefix("/3")
        q = (url.params.get("query") or "").lower()
        if path == "/configuration":
            return httpx.Response(200, json={"images": {}})
        if path == "/search/movie":
            year = url.params.get("year")
            res = [r for r in MOVIES.get(q, []) if not year or r["release_date"].startswith(year)]
            return httpx.Response(200, json={"results": res})
        if path == "/search/tv":
            year = url.params.get("first_air_date_year")
            res = [r for r in SHOWS.get(q, []) if not year or r["first_air_date"].startswith(year)]
            return httpx.Response(200, json={"results": res})
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[0] == "tv" and parts[2] == "season":
            eps = SEASONS.get((int(parts[1]), int(parts[3])))
            return httpx.Response(200, json={"episodes": eps}) if eps else httpx.Response(404)
        return httpx.Response(404)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
