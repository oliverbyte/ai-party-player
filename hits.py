"""How popular songs are at parties: in how many public party playlists at Deezer they appear.

Radio charts say little about that. There are separate lists for the first dance, for quiet moments and for children."""

import asyncio
import json
import logging
import math
import random
import re
import time
from collections import Counter

from aiohttp import ClientError, ClientSession, ClientTimeout

from music import ROOT, artist_names, title_key
from rules import COUNTRIES, GERMAN_SPEAKING

log = logging.getLogger("dj")

HITS_FILE = ROOT / ".party-hits.json"
MAX_AGE = 30 * 86400
RETRY = 1800  # seconds until the next try if Deezer did not answer
PAUSE = 0.25  # seconds after each request, Deezer allows 50 in 5 seconds and we need some for the tempo
CHOICES = 500  # songs the model can choose from
FEW = 60  # with fewer playlists the counts say nothing

MOMENTS = {  # what to count separately: the phases of the party and what to search for in German and English
    "party": (
        (),
        ["Party Hits", "Partyhits Deutschland", "Party Klassiker", "Hochzeit Party", "Hochzeitsparty", "Geburtstagsparty",
         "Silvester Party", "80er Party", "90er Party", "2000er Party", "Partyschlager", "Discofox Party", "Tanzfläche",
         "Mitsingen Party", "Ü30 Party", "Ü40 Party", "Karneval Party", "Party Rock"],
        ["Party Hits", "Party Classics", "Wedding Party", "Wedding Reception", "Birthday Party", "New Year's Eve Party", "80s Party",
         "90s Party", "2000s Party", "Dance Floor Fillers", "Sing Along Party", "Party Rock"],
    ),
    "honour": (
        ("honour", "slow"),
        ["Hochzeitstanz", "Eröffnungstanz", "Hochzeit Trauung", "Kuschelrock", "First Dance Wedding"],
        ["First Dance Wedding", "Wedding Ceremony", "Slow Dance", "Love Songs Wedding"],
    ),
    "quiet": (
        ("arrival", "dinner", "breather", "outro"),
        ["Sektempfang", "Hochzeit Dinner", "Dinner Musik", "Hintergrundmusik", "Lounge Musik", "Gute Laune entspannt"],
        ["Cocktail Hour Wedding", "Dinner Party", "Dinner Music", "Background Music", "Feel Good Chill"],
    ),
    "vibes": (
        ("vibes",),
        ["Gute Laune", "Gute Laune Pop", "Gute Laune Sommer", "Sommerhits", "Sommer Vibes", "Summer Vibes", "Feel Good Pop", "Happy Pop", "Beach Bar"],
        ["Summer Vibes", "Summer Hits", "Feel Good Pop", "Happy Pop", "Good Mood", "Beach Bar", "Summer Pop"],
    ),
    "kids": (("kids",), ["Kinderdisco", "Kinderparty", "Kindergeburtstag"], ["Kids Party", "Kids Disco"]),
}  # fmt: skip


def bare(artist: str) -> str:
    return re.sub(r"^the|\W", "", artist.casefold())


class PartyHits:
    def __init__(self, http: ClientSession | None):
        self.http = http
        self.country = ""
        self.at = 0.0  # when the lists were made
        self.next_try = 0.0
        # moment -> number of playlists, title -> artist -> how many of them contain the song
        self.lists: dict[str, tuple[int, dict[str, dict[str, int]]]] = {}
        self.top: dict[str, int] = {}
        self.ranking: list[int] = []  # the counts of all party songs, highest first

    def biggest(self, n: int) -> int:
        """In how many party playlists a song has to be to belong to the n biggest hits, 0 if that is not known yet."""
        return self.ranking[min(n, len(self.ranking)) - 1] if self.ranking else 0

    def for_peak_time(self, track: dict) -> bool:
        """Whether the song is more at home in party playlists than in those for summer and a good mood."""
        (party, parties), (light, summers) = self.count(track, "party"), self.count(track, "vibes")
        return bool(parties and summers) and party / parties > (light + 1) / summers  # one more, as small counts say little

    def _use(self, data: dict):
        self.country, self.at = data["country"], data["at"]
        self.lists = {m: (n, songs) for m, (n, songs) in data["lists"].items()}
        for moment, (_, songs) in self.lists.items():
            counts = sorted((n for artists in songs.values() for n in artists.values()), reverse=True)
            self.top[moment] = max(counts[min(20, len(counts) - 1)], 3) if counts else 3
            if moment == "party":
                self.ranking = counts

    def _complete(self) -> bool:
        return time.time() - self.at < MAX_AGE and set(MOMENTS) <= set(self.lists)

    async def refresh(self, country: str):
        """Read the lists for the country, make them anew once a month."""
        country = country or "DE"
        if self.country == country and self._complete() or time.monotonic() < self.next_try:
            return
        self.next_try = time.monotonic() + RETRY
        if self.country != country:
            self.lists = {}
            try:
                self._use(json.loads(HITS_FILE.read_text())[country])
            except (OSError, ValueError, LookupError, TypeError, AttributeError):
                self.country = country
                self.at = 0.0
        if self._complete():
            self.next_try = 0.0
            return
        log.info("Counting songs in public party playlists, this takes a few minutes once a month")
        fresh = time.time() - self.at < MAX_AGE  # then only some are missing, for example those of a new phase
        lists = {m: fresh and self.lists.get(m) or await self._count(m, country) for m in MOMENTS}
        lists = {m: found for m, found in lists.items() if found[0]}
        if self.country != country or lists.get("party", (0,))[0] < FEW:
            log.warning("Not enough party playlists found")
            return
        data = {"country": country, "at": self.at if fresh else time.time(), "lists": lists}
        self._use(data)
        if self._complete():
            self.next_try = 0.0
        log.info("Party playlists: %s", {m: n for m, (n, _) in lists.items()})
        try:
            try:
                old = json.loads(HITS_FILE.read_text())
            except (OSError, ValueError):
                old = {}
            temp = HITS_FILE.with_suffix(".tmp")
            temp.write_text(json.dumps(old | {country: data}, ensure_ascii=False))
            temp.replace(HITS_FILE)
        except OSError as e:
            log.warning("Party playlists not saved: %s", e)

    async def _get(self, path: str, **params) -> list[dict]:
        for _ in range(3):
            try:
                async with self.http.get(f"https://api.deezer.com/{path}", params=params, timeout=ClientTimeout(total=10)) as r:
                    data = await r.json()
            except (TimeoutError, ClientError, ValueError):
                return []
            await asyncio.sleep(PAUSE)
            if isinstance(data, dict) and "error" not in data:
                return data.get("data") or []
            if not isinstance(data, dict) or (data.get("error") or {}).get("code") != 4:
                return []  # for example a playlist that is gone
            await asyncio.sleep(5)  # too many requests
        return []

    async def _count(self, moment: str, country: str) -> tuple[int, dict]:
        _, german, english = MOMENTS[moment]
        queries = german if country in GERMAN_SPEAKING else [*english, f"{english[0]} {COUNTRIES[country][1].removeprefix('the ')}"]
        found = {}
        for query in queries:
            for p in await self._get("search/playlist", q=query, limit="25"):
                if 15 <= p.get("nb_tracks", 0) <= 400:
                    found[p["id"]] = None
        counts, seen = Counter(), set()
        for playlist in found:
            tracks = await self._get(f"playlist/{playlist}/tracks", limit="400")
            songs = frozenset((title_key(t["title"]), bare(t["artist"]["name"])) for t in tracks if t.get("title") and t.get("artist"))
            if songs and songs not in seen:  # many are copies of each other
                seen.add(songs)
                counts.update(songs)
        out: dict[str, dict[str, int]] = {}
        for (title, artist), n in counts.items():
            out.setdefault(title, {})[artist] = n
        return len(seen), out

    @staticmethod
    def moment(phase: str) -> str:
        return next((m for m, (phases, *_) in MOMENTS.items() if phase in phases), "party")

    def count(self, track: dict, moment: str) -> tuple[int, int]:
        """In how many playlists the song appears, and out of how many."""
        total, songs = self.lists.get(moment, (0, {}))
        artists = songs.get(title_key(track["name"]), {})
        names = {bare(track["artists"]), *map(bare, artist_names(track)), *map(bare, re.split(r", | & ", track["artists"]))}
        whole = bare(track["artists"])  # "A & B and C" may be listed as A, as C or as "A and B"
        return sum(n for artist, n in artists.items() if artist in names or len(artist) > 3 and artist in whole), total

    def choices(self, least: int, without: set[str], moment: str = "party") -> list[str]:
        """Songs of the playlists for the moment to choose from: the most popular ones and a changing part of the others."""
        _, songs = self.lists.get(moment, (0, {}))
        found = [(n, f"{artist}: {title}") for title, artists in songs.items() if title not in without for artist, n in artists.items() if n >= least]
        found.sort(reverse=True)
        rest = [f for f in found[CHOICES:] if f[0] > 1] or found[CHOICES:]
        return [text for _, text in found[:CHOICES] + random.sample(rest, min(len(rest), CHOICES // 2))]

    def value(self, track: dict, moment: str) -> float | None:
        """Popularity from 0 to 1, None if the lists are not there yet."""
        count, total = self.count(track, moment)
        return min(math.log1p(count) / math.log1p(self.top[moment]), 1.0) if total else None
