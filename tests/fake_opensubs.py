"""A tiny fake OpenSubtitles.com for tests (httpx.MockTransport). No network is ever used."""

import json

import httpx

SRT = "1\n00:00:00,500 --> 00:00:01,500\n{text}\n\n2\n00:00:02,000 --> 00:00:03,000\nThe end\n"


class FakeOpenSubs:
    def __init__(self, key: str = "oskey", user: str = "tester", password: str = "pw", quota: int = 20):
        self.key, self.user, self.password = key, user, password
        self.quota = quota
        self.token = "tok-123"
        self.requests: list[httpx.Request] = []
        self.logins = 0
        self.rate_limit_once = False
        self.expire_token_once = False
        # entries: dict(file_id, lang, title, year, tmdb_id, parent_tmdb_id, season, episode, release,
        #               downloads, hash, hi, forced, machine, text)
        self.entries: list[dict] = []

    def add(self, **kw) -> dict:
        e = {"file_id": 1000 + len(self.entries), "lang": "en", "title": "", "year": None, "tmdb_id": None,
             "parent_tmdb_id": None, "season": None, "episode": None, "release": "", "downloads": 100,
             "hash": None, "hi": False, "forced": False, "machine": False, "text": "Hello"}
        e.update(kw)
        self.entries.append(e)
        return e

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.url.host == "dl.example":
            fid = int(req.url.path.rsplit("/", 1)[1].split(".")[0])
            e = next(x for x in self.entries if x["file_id"] == fid)
            return httpx.Response(200, content=SRT.format(text=e["text"]).encode(e.get("encoding", "utf-8")))
        if req.headers.get("Api-Key") != self.key:
            return httpx.Response(403, json={"message": "bad key"})
        if not req.headers.get("User-Agent", "").startswith("mediasweep v"):
            return httpx.Response(414, json={"message": "unknown user agent"})
        path = req.url.path.removeprefix("/api/v1")
        if self.rate_limit_once:
            self.rate_limit_once = False
            return httpx.Response(429, headers={"Retry-After": "0"})
        if path == "/login":
            body = json.loads(req.content)
            if body != {"username": self.user, "password": self.password}:
                return httpx.Response(401, json={"message": "bad login"})
            self.logins += 1
            return httpx.Response(200, json={"token": self.token, "base_url": "api.opensubtitles.com"})
        if path == "/subtitles":
            return httpx.Response(200, json={"data": self._search(dict(req.url.params)), "total_pages": 1})
        if req.headers.get("Authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"message": "no session"})
        if self.expire_token_once:
            self.expire_token_once = False
            self.token = "tok-456"
            return httpx.Response(401, json={"message": "expired"})
        if path == "/download":
            if self.quota <= 0:
                return httpx.Response(406, json={"message": "You have downloaded your allowed 0 subtitles",
                                                 "reset_time_utc": "2026-12-15T00:00:00Z"})
            self.quota -= 1
            fid = json.loads(req.content)["file_id"]
            return httpx.Response(200, json={"link": f"https://dl.example/file/{fid}.srt", "remaining": self.quota})
        if path == "/infos/user":
            return httpx.Response(200, json={"data": {"allowed_downloads": 20, "remaining_downloads": self.quota,
                                                      "level": "Sub leecher"}})
        return httpx.Response(404)

    def _search(self, p: dict) -> list[dict]:
        assert list(p) == sorted(p), "parameters must be sorted"
        assert all(k == k.lower() and v == v.lower() for k, v in p.items()), "parameters must be lower-case"
        langs = set(p.get("languages", "").split(","))
        out = []
        for e in self.entries:
            if e["lang"].lower() not in langs:
                continue
            hit_hash = bool(p.get("moviehash")) and p.get("moviehash") == e["hash"]
            ok = hit_hash
            if "tmdb_id" in p:
                ok = ok or str(e["tmdb_id"]) == p["tmdb_id"]
            if "parent_tmdb_id" in p:
                ok = ok or (str(e["parent_tmdb_id"]) == p["parent_tmdb_id"]
                            and str(e["season"]) == p.get("season_number") and str(e["episode"]) == p.get("episode_number"))
            if "query" in p:
                same = e["title"].lower() == p["query"]
                if "year" in p:
                    same = same and str(e["year"]) == p["year"]
                if "season_number" in p:
                    same = same and str(e["season"]) == p["season_number"] and str(e["episode"]) == p["episode_number"]
                ok = ok or same
            if not ok:
                continue
            out.append({"id": str(e["file_id"]), "type": "subtitle", "attributes": {
                "language": e["lang"], "release": e["release"], "download_count": e["downloads"],
                "hearing_impaired": e["hi"], "foreign_parts_only": e["forced"], "machine_translated": e["machine"],
                "ai_translated": False, "from_trusted": False, "moviehash_match": hit_hash,
                "files": [{"file_id": e["file_id"], "file_name": e["release"] + ".srt"}],
                "feature_details": {"title": e["title"], "year": e["year"], "tmdb_id": e["tmdb_id"],
                                    "parent_tmdb_id": e["parent_tmdb_id"], "season_number": e["season"],
                                    "episode_number": e["episode"], "parent_title": e["title"] if e["season"] else None}}})
        return out
