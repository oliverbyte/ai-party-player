"""Apple Music: song search, charts and the token for playback in the browser.

With an Apple Developer key we use the Apple Music API and play full songs. Without one the
public iTunes search still finds the same songs, but only 30 second previews can be played.
"""

import asyncio
import contextlib
import itertools
import json
import os
import re
import time
from pathlib import Path

import jwt
from aiohttp import ClientResponse, ClientSession
from dotenv import load_dotenv

from lang import T, tell

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")

MARKET = os.getenv("MARKET", "DE").lower()
TEAM_ID = os.getenv("APPLE_TEAM_ID", "")
KEY_ID = os.getenv("APPLE_KEY_ID", "")
KEY_FILE = os.getenv("APPLE_KEY_FILE", "")

API = "https://api.music.apple.com/v1"
ITUNES = "https://itunes.apple.com"
CHARTS = "https://rss.marketingtools.apple.com/api/v2/{}/music/most-played/100/songs.json"
SONG_URI = re.compile(r"apple:\d{1,20}")
SONGS_FILE = ROOT / ".songs.jsonl"  # search results, so that nothing is searched twice
KEEP_SONGS = 30 * 86400
TOKEN_LIFE = 7 * 86400
WINDOW = 60.0
ITUNES_LIMIT = 18  # Apple allows about 20 searches a minute without a key
API_LIMIT = 120
REJECTED_PAUSES = (0.3, 1.0, 2.0)  # Apple now and then rejects a valid key, above all a new one


class UserError(Exception):
    """An error whose message is shown in the web UI, in the language of whoever sees it."""

    def __init__(self, text: str | dict, **values):
        super().__init__(text)
        self.text = T(text, **values) if isinstance(text, str) else text

    def __str__(self) -> str:
        return tell(self.text)


def artist_key(track: dict) -> str:
    return re.split(r", | & | feat\. ", track["artists"])[0].casefold()


def artist_names(track: dict) -> set[str]:
    """Everyone who performs on the track, also guests named in the title."""
    guests = re.findall(r"[(\[\s](?:feat|ft|with)\.? ([^)\]]+)", track["name"], re.I)
    names = re.split(r", | & | feat\. | x ", ", ".join([track["artists"], *guests]).casefold())
    return {key for name in names if (key := re.sub(r"\W", "", name))}


def title_key(name: str) -> str:
    """The bare title: the same for all versions and covers of a song."""
    rest = re.sub(r"^\s*[(\[][^)\]]*[)\]]", "", name)  # "(I've Had) The Time of My Life"
    title = re.split(r" [-–—] |\(|\[|\s(?:feat|ft)\.", rest, flags=re.I)[0]
    return re.sub(r"\W", "", title.casefold()) or re.sub(r"\W", "", name.casefold()) or name


def song_key(track: dict) -> str:
    """Same for album, live and remastered versions of a song by one artist."""
    return re.sub(r"\W", "", artist_key(track)) + title_key(track["name"])


class Music:
    def __init__(self, http: ClientSession):
        self.http = http
        self._token, self._token_until = "", 0.0
        self.cache: dict[str, list[dict]] = {}
        self.known: dict[str, dict] = {}
        self.asked: list[float] = []
        self.blocked_until = 0.0
        self._charts: dict[str, list[dict]] = {}
        with contextlib.suppress(OSError):
            for line in SONGS_FILE.read_text().splitlines()[-3000:]:
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    entry = json.loads(line)
                    if time.time() - entry["at"] < KEEP_SONGS:
                        self.cache[entry["q"]] = entry["tracks"]
                        self.known |= {t["uri"]: t for t in entry["tracks"]}

    # --- access

    @property
    def full(self) -> bool:
        """Whether whole songs can be played."""
        return bool(TEAM_ID and KEY_ID and KEY_FILE)

    def token(self) -> str:
        """The developer token. Raises UserError if the key is unusable."""
        if time.time() > self._token_until - 86400:
            now = int(time.time())
            path = Path(KEY_FILE).expanduser()
            try:
                self._token = jwt.encode(
                    {"iss": TEAM_ID, "iat": now, "exp": now + TOKEN_LIFE},
                    (path if path.is_absolute() else ROOT / path).read_text(),
                    algorithm="ES256",
                    headers={"kid": KEY_ID},
                )
            except (OSError, ValueError, TypeError, jwt.PyJWTError) as e:
                raise UserError("The Apple key cannot be used ({error}): {file}", error=type(e).__name__, file=str(path)) from e
            self._token_until = now + TOKEN_LIFE
        return self._token

    def _load(self) -> int:
        self.asked = [t for t in self.asked if time.monotonic() - t < WINDOW]
        return len(self.asked)

    async def _get(self, url: str, patient: bool = False, **params) -> dict:
        """One request within Apple's limits. A patient caller leaves room for the guests."""
        limit = API_LIMIT if self.full else ITUNES_LIMIT
        while patient and self._load() >= limit // 2:
            await asyncio.sleep(0.5)
        if time.monotonic() < self.blocked_until or self._load() >= limit:
            raise UserError("Many are searching right now, please try again in a minute")
        self.asked.append(time.monotonic())
        headers = {"Authorization": f"Bearer {self.token()}"} if url.startswith(API) else {}
        for pause in REJECTED_PAUSES:
            async with self.http.get(url, params=params, headers=headers) as r:
                if r.status != 401:
                    return await self._read(r)
            await asyncio.sleep(pause)
        async with self.http.get(url, params=params, headers=headers) as r:
            return await self._read(r)

    async def _read(self, r: ClientResponse) -> dict:
        if r.status == 401:
            raise UserError("Apple rejects the key, please check APPLE_* in .env")
        if r.status in (403, 429):
            self.blocked_until = time.monotonic() + WINDOW
            raise UserError("Apple is limiting the search, please try again in a minute")
        if r.status != 200:
            raise UserError("Apple Music does not answer properly (HTTP {n})", n=r.status)
        try:
            return await r.json(content_type=None)
        except ValueError as e:
            raise UserError("Apple Music does not answer properly") from e

    # --- songs

    async def search(self, query: str, patient: bool = False) -> list[dict]:
        key = query.casefold().strip()
        if key in self.cache:
            return self.cache[key]
        if self.full:
            data = await self._get(
                f"{API}/catalog/{MARKET}/search", patient, term=query, types="songs", limit="10"
            )
            items = data.get("results", {}).get("songs", {}).get("data", [])
            result = self._register(map(self._from_api, items))
        else:
            data = await self._get(
                f"{ITUNES}/search", patient, term=query, entity="song", limit="10", country=MARKET
            )
            result = self._register(map(self._from_itunes, data.get("results", [])))
        self.cache[key] = result
        with contextlib.suppress(OSError), SONGS_FILE.open("a") as f:
            entry = {"q": key, "at": time.time(), "tracks": result}
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return result

    async def playlists(self, queries: list[str], genre: str = "", decade: str = "") -> list[dict]:
        """The songs of public playlists found for some words. None without an Apple key.

        Those of the genre and decade come first ("Schlager", "70"), then those of Apple's own editors."""
        if not self.full:
            return []
        url = f"{API}/catalog/{MARKET}"
        pages = await asyncio.gather(*(self._get(f"{url}/search", term=q, types="playlists", limit="10") for q in queries))
        found = {p["id"]: p for d in pages for p in d.get("results", {}).get("playlists", {}).get("data", [])}

        def order(p: dict) -> tuple:
            about = p.get("attributes") or {}
            eras = re.findall(r"\b(?:19|20)?(\d0)(?=er|s)", name := about.get("name", ""))
            return genre.casefold() not in name.casefold(), decade not in eras if eras else bool(decade) / 2, about.get("playlistType") != "editorial"

        best = [p for p in sorted(found.values(), key=order) if order(p)[1] < 1][:4]
        lists = await asyncio.gather(*(self._get(f"{url}/playlists/{p['id']}/tracks", limit="100") for p in best))
        rows = [self._register(map(self._from_api, d.get("data", []))) for d in lists]
        mixed = [t for row in itertools.zip_longest(*rows) for t in row if t]  # the first ones of each playlist first
        return list({t["uri"]: t for t in mixed}.values())

    def hits(self) -> list[dict]:
        """The best match of every search so far. The rest is often covers nobody knows."""
        return list({t["uri"]: t for tracks in self.cache.values() for t in tracks[:1]}.values())

    async def track(self, uri: str) -> dict:
        if uri not in self.known:
            await self._lookup([uri.removeprefix("apple:")])
        if uri not in self.known:
            raise UserError("Song not found")
        return self.known[uri]

    async def _lookup(self, ids: list[str]) -> list[dict]:
        data = await self._get(f"{ITUNES}/lookup", id=",".join(ids), country=MARKET)
        return self._register(map(self._from_itunes, data.get("results", [])))

    async def charts(self, country: str) -> list[dict]:
        """The most played songs, the last resort when no suggestion can be found."""
        if country not in self._charts:
            data = await self._get(CHARTS.format(country.lower()), patient=True)
            ids = [r["id"] for r in data.get("feed", {}).get("results", []) if r.get("id")]
            songs = []  # only those that the host's subscription can play
            for i in range(0, len(ids), 50):
                songs += await self._lookup(ids[i : i + 50])
            self._charts[country] = songs
        return self._charts[country]

    def _register(self, tracks) -> list[dict]:
        tracks = [t for t in tracks if t]
        self.known |= {t["uri"]: t for t in tracks}
        return tracks

    @staticmethod
    def _from_api(s: dict) -> dict | None:
        a = s.get("attributes") or {}
        if not a.get("playParams") or not str(s.get("id", "")).isdigit():
            return None  # listed, but not available for streaming
        art = (a.get("artwork") or {}).get("url", "")
        return {
            "uri": f"apple:{s['id']}",
            "name": a.get("name", ""),
            "artists": a.get("artistName", ""),
            "cover": art.replace("{w}", "600").replace("{h}", "600") or None,
            "duration_ms": a.get("durationInMillis") or 210_000,
            "isrc": a.get("isrc"),
            "year": (a.get("releaseDate") or "")[:4],
            "explicit": a.get("contentRating") == "explicit",
            "apple_genre": next((g for g in a.get("genreNames", []) if g not in ("Musik", "Music")), ""),
            "preview": next((p.get("url") for p in a.get("previews") or []), None),
        }

    @staticmethod
    def _from_itunes(s: dict) -> dict | None:
        if s.get("kind") != "song" or not s.get("isStreamable") or not s.get("trackId"):
            return None
        return {
            "uri": f"apple:{s['trackId']}",
            "name": s.get("trackName", ""),
            "artists": s.get("artistName", ""),
            "cover": (s.get("artworkUrl100") or "").replace("100x100bb", "600x600bb") or None,
            "duration_ms": s.get("trackTimeMillis") or 210_000,
            "isrc": None,
            "year": (s.get("releaseDate") or "")[:4],
            "explicit": s.get("trackExplicitness") == "explicit",
            "apple_genre": s.get("primaryGenreName", ""),
            "preview": s.get("previewUrl"),
        }
