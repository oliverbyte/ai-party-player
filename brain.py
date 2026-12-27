"""Music knowledge from a language model, and the DJ rules written as plain text."""

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from datetime import datetime

from aiohttp import ClientError, ClientSession, ClientTimeout

from hits import PartyHits
import lang
from lang import T
from music import ROOT, UserError
import tempo
from rules import CALM, COUNTRIES, DECADES, GENRE_NAMES, GENRES, KINDS, LANGUAGES, PHASES, QUIET_PHASES, REMAKES, SEARCHES, SOFT_PHASES, Rules, check_rule

log = logging.getLogger("dj")

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")

GENRES_FILE = ROOT / ".genres.json"  # genre and year of each song the model has sorted

BIRTH_YEARS = ["until 1959", "1960–69", "1970–79", "1980–89", "1990–99", "from 2000"]
YOUTH = ["1960-1980", "1973-1992", "1983-2002", "1993-2012", "2003-2020", "2013-today"]

IDEAS = 10  # songs to ask for at once
MOODS = {"sad": "sad or melancholic", "calm": "calm", "happy": "happy or energetic"}
PARTY_HIT = 0.65  # from here on a song surely works, whatever the model thinks of it
OBSCURE = 100_000  # popularity at Deezer below which hardly anybody knows a song
HALF_TIME = {"hiphop", "rnb", "reggae"}  # their beat feels half as fast as it is often counted
OTHER_TAKE = re.compile(r"remix|\bmix\b(?<!radio mix)|live|karaoke|acoustic|akustik|unplugged|instrumental|tribute|version (?:20|19)", re.I)
SLOW = 130  # no sad or calm song feels faster, databases then count double time
LYRICS = "https://lrclib.net/api/search"
LYRICS_GAP = 0.4  # seconds between two requests, as its rules ask for
CACHE = 8  # raise it when genres change, songs are then sorted anew
RAVE = {"techno", "trance", "eurodance"}  # what version 8 tells apart differently
SPLIT = {"house", "techno", "eurodance"}  # what version 5 divided further, older entries of other genres stay valid
DEEZER_GENRES = {
    "electro": "house", "dance": "house", "techno/house": "house", "rock": "rock",
    "alternative": "indie", "indie rock": "indie", "metal": "metal", "rap/hip hop": "hiphop",
    "r&b": "rnb", "soul & funk": "soul", "disco": "disco", "schlager & volksmusik": "schlager",
    "latin music": "latin", "reggaeton": "latin", "reggae": "reggae", "country": "country",
    "jazz": "dinner", "classical": "classic", "films/games": "film", "kids": "kids", "pop": "pop",
}  # fmt: skip


APPLE_GENRES = {  # parts of Apple's genre names, the first match counts
    "schlager": "schlager", "volksmusik": "folk", "metal": "metal", "techno": "techno",
    "jungle": "dnb", "drum": "dnb", "dubstep": "edm", "trance": "trance", "house": "house", "dancehall": "reggae", "dance": "house",
    "elect": "house", "elekt": "house", "hip-hop": "hiphop", "rap": "hiphop", "disco": "disco",
    "funk": "soul", "r&b": "rnb", "soul": "soul", "latin": "latin", "reggaeton": "latin",
    "reggae": "reggae", "jazz": "dinner", "lounge": "easy", "easy": "easy", "punk": "punk",
    "alternativ": "indie", "indie": "indie", "rock": "rock", "country": "country",
    "klassik": "classic", "classical": "classic", "soundtrack": "film", "musical": "film",
    "kinder": "kids", "children": "kids", "world": "world", "welt": "world", "pop": "pop",
    "deutsch": "pop", "german": "pop", "neue welle": "pop",
}  # fmt: skip


def hit_value(peak) -> int:
    """How big a hit is, 0 to 10, by its best chart position."""
    if type(peak) is not int or peak < 1:
        return 0
    return next((value for top, value in ((1, 10), (3, 9), (10, 8), (20, 6), (50, 4), (100, 2)) if peak <= top), 0)


def span(decade: str) -> str:
    return f"{decade}-{int(decade) + 9}"


class Brain:
    def __init__(self, http: ClientSession, rules: Rules):
        self.http, self.rules = http, rules
        self.hits = PartyHits(http)
        self.genres: dict[str, str] = {}
        self.bpm: dict[str, float] = {}
        self.tempo_slots = asyncio.Semaphore(6)
        self.years: dict[str, int] = {}  # of the first release, as far as the model knows it
        self.languages: dict[str, str] = {}  # code of the language, "none" for instrumentals
        self.peaks: dict[str, int] = {}  # best chart position, 0 = never charted
        self.ranks: dict[str, int] = {}  # popularity at Deezer, up to a million
        self.moods: dict[str, str] = {}  # key of MOODS
        self.unfit: set[tuple[str, str]] = set()  # phase and song that do not go together with these guests
        self.vetted: set[tuple[str, str]] = set()
        self.profile: tuple = ()  # the mix of ages these two are about
        self.vague: set[str] = set()  # songs whose mood was judged without a look at the lyrics, not saved
        self.lyrics_lock, self.lyrics_at = asyncio.Lock(), 0.0  # when the next request is allowed
        self.originals: dict[str, str] = {}  # for covers only: who recorded the song first
        with contextlib.suppress(OSError, ValueError, AttributeError):
            for uri, song in json.loads(GENRES_FILE.read_text()).items():
                if isinstance(song, dict) and song.get("genre") in GENRES and not self._split(song) and (song.get("v") == CACHE or song.get("v") in (5, 6, 7) and song["genre"] not in RAVE or song.get("v") == 4 and song["genre"] not in SPLIT):
                    self.genres[uri] = song["genre"]
                    if isinstance(song.get("bpm"), int | float) and song["bpm"] > 0:
                        self.bpm[uri] = song["bpm"]
                        self.ranks[uri] = song.get("rank") or 0
                    if type(song.get("year")) is int:
                        self.years[uri] = song["year"]
                    if song["language"]:
                        self.languages[uri] = str(song["language"])
                    if type(song["peak"]) is int:
                        self.peaks[uri] = song["peak"]
                    if song.get("mood") in MOODS:
                        self.moods[uri] = song["mood"]
                    if song["original"]:
                        self.originals[uri] = str(song["original"])
        self.guessed: set[str] = set()  # songs whose tempo the model estimated
        self.guests = [0] * len(BIRTH_YEARS)  # how many guests of each group
        self.occasion, self.country = "", ""
        self.decade = ""  # set by the host
        self.language = ""  # set by the host
        self.progress = ""  # how far the party is, for the model

    @staticmethod
    def _split(song: dict) -> bool:
        """Whether the entry is from before Neue Deutsche Welle was a genre and may belong there."""
        year = song.get("year")
        return song.get("v") not in (6, 7, CACHE) and song["genre"] == "pop" and song.get("language") == "de" and type(year) is int and 1978 <= year <= 1989

    def resort(self, genre: str, first: int, last: int):
        """Forget the genre of songs that may belong to a new, more special one."""
        for uri in [u for u, g in self.genres.items() if g == genre and first <= self.years.get(u, first) <= last]:
            del self.genres[uri]
        self._save()

    def rename_genre(self, old: str, new: str):
        self.genres = {u: new if g == old else g for u, g in self.genres.items()}
        self._save()

    async def describe_genre(self, name: str, about: str, choices: list[str]) -> dict:
        """What the rules have to know about a genre the host adds."""
        prompt = (
            f"The host of a private party in {self.land()} adds the music genre “{name}” to the automatic DJ."
            + (f" The host describes it like this: {about}" if about else "")
            + f"\nDescribe it in {lang.NAMES[lang.current.get()]} in at most 25 words with typical artists. Name the most similar genre of this list: "
            f"{', '.join(choices)}. Name the first and the last decade in which its well-known songs came out, 2020 if there are still "
            "new ones. Name 8 of its biggest party hits, only real songs you are sure about.\n\nReply only with JSON: "
            '{"about": "...", "like": "pop", "from": 1980, "to": 1990, "songs": ["Artist Title"]}'
        )
        # Without thinking it is fast, but makes up songs.
        return await self.ask(prompt) or await self.ask(prompt, quick=True)

    def land(self) -> str:
        return COUNTRIES[self.country or "DE"][1]

    def set_country(self, country: str):
        """What counts as a local hit depends on the country, so songs are sorted anew."""
        before, self.country = self.country, country
        if before and before != country:  # not when the app starts
            self.genres.clear()
            self.peaks.clear()
            with contextlib.suppress(OSError):
                GENRES_FILE.unlink(missing_ok=True)

    async def ask(self, prompt: str, creative: bool = False, quick: bool = False, again: bool = False) -> dict:
        """One JSON object from the model, empty if it is unavailable or talks nonsense."""
        if not (LLM_BASE_URL and LLM_MODEL):
            return {}
        extra = {}
        if (creative or quick) and "qwen" in LLM_MODEL.casefold():
            # Otherwise it may ponder a list of songs until the token limit and answer nothing.
            extra = {"chat_template_kwargs": {"enable_thinking": False}}
        try:
            async with self.http.post(
                f"{LLM_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {LLM_API_KEY}"},
                json={
                    "model": LLM_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.7 if creative else 0.4 if again else 0.1,
                    "max_tokens": 6000,
                    **extra,
                },
                timeout=ClientTimeout(total=10 if creative or quick else 25),  # usually 1 to 3 seconds
            ) as r:
                r.raise_for_status()
                content = (await r.json())["choices"][0]["message"]["content"]
            # Reads the first object only, the model sometimes adds another one or remarks.
            answer, _ = json.JSONDecoder().raw_decode(content, content.index("{"))
            return answer
        except (TimeoutError, ClientError) as e:
            log.warning("Language model unavailable: %s %s", type(e).__name__, e)
            return {}
        except (ValueError, LookupError, TypeError, AttributeError) as e:
            if not again:  # now and then it only ponders or breaks off, the second answer is nearly always fine
                log.info("The language model gave no usable answer, asking again")
                return await self.ask(prompt, creative, quick=True, again=True)
            log.warning("The language model gave no usable answer twice, going on without it: %s %s", type(e).__name__, e)
            return {}

    async def objection(self, track: dict, genre: str) -> dict | None:
        """Why the rules forbid a guest's wish, None if it is fine."""
        if self.rules.blocked(genre):
            return T("{genre} is blocked today", genre=T(GENRE_NAMES[genre]))
        limits = [r["text"] for r in self.rules.all("text") if r["wishes"]]
        if not limits:
            return None
        answer = await self.ask(
            "A guest wishes a song at a party. Does it clearly break one of the host's rules? "
            "If you are unsure or the rule is about something else than single songs, it does not.\n\nRules:\n"
            + "\n".join(f"- {r}" for r in limits)
            + f"\n\nSong: {track['artists']} - {track['name']} (genre: {genre})\n\n"
            'Reply only with JSON: {"breaks_rule": false, "reason": "short sentence in ' + lang.NAMES[lang.current.get()] + '"}'
        )
        if answer.get("breaks_rule") is True:
            return T("Does not suit the rules: {reason}", reason=str(answer.get("reason", ""))[:200])
        return None

    # --- guests

    def set_guests(self, years: list[int]):
        """Count the guests by year of birth."""
        self.guests = [0] * len(BIRTH_YEARS)
        for year in years:
            self.guests[max(0, min(len(BIRTH_YEARS) - 1, (year - 1950) // 10))] += 1

    def shares(self) -> list[float]:
        total = sum(self.guests)
        return [w / total if total else 0.0 for w in self.guests]

    def _guest_text(self) -> str:
        lines = [
            f"group {i}: {share:.0%} born {years}, grew up with music from {YOUTH[i]}"
            for i, (share, years) in enumerate(zip(self.shares(), BIRTH_YEARS, strict=True))
            if share
        ]
        return "\n\nThe guests by year of birth:\n" + "\n".join(lines) if lines else ""

    async def add_tempo(self, tracks: list[dict]):
        """Set "bpm" on each track: listed by Deezer, else measured from the preview, else estimated by the model.

        Finds out the mood as well, because databases often list slow songs at double tempo."""

        async def look_up(t: dict):
            async with self.tempo_slots:
                with contextlib.suppress(TimeoutError, ClientError, ValueError, AttributeError):
                    if bpm := await self._deezer_tempo(t):
                        self.bpm[t["uri"]] = bpm
                        return
                with contextlib.suppress(TimeoutError, ClientError, ValueError, OSError):
                    if not t.get("preview"):
                        return
                    async with self.http.get(t["preview"]) as r:
                        r.raise_for_status()
                        audio = await r.read()
                    if bpm := await tempo.measure(audio):
                        self.bpm[t["uri"]] = bpm

        todo = [t for t in tracks if t["uri"] not in self.bpm]
        await asyncio.gather(self._feel(tracks), *(look_up(t) for t in todo))
        if unknown := [t for t in todo if t["uri"] not in self.bpm]:
            songs = "\n".join(f"{i} {t['artists']} - {t['name']}" for i, t in enumerate(unknown))
            answer = await self.ask(
                f"Estimate the tempo of each song in BPM.\n\nSongs:\n{songs}\n\n"
                'Reply only with JSON: {"songs": [{"i": 0, "bpm": 120}]}',
                quick=True,
            )
            for s in self._songs(answer):
                i, bpm = s.get("i"), s.get("bpm")
                if type(i) is int and 0 <= i < len(unknown) and isinstance(bpm, int | float):
                    if 40 <= bpm <= 220:
                        self.bpm[unknown[i]["uri"]] = bpm
                        self.guessed.add(unknown[i]["uri"])
        for t in tracks:
            bpm = self.bpm.get(t["uri"])
            # Databases often count double time, 172 BPM hip-hop feels like 86.
            fast_limit = 165 if self.genres.get(t["uri"]) in HALF_TIME else 185
            limit = fast_limit if self.moods.get(t["uri"], "happy") == "happy" else SLOW
            if "ballad" in (self.genres.get(t["uri"]), t.get("genre")):
                limit = 105
            if bpm and self.genres.get(t["uri"]) == "dnb":  # the other way round, it is danced fast
                fast = bpm * 2 if bpm < 110 else bpm
                t["bpm"] = 174 if t["uri"] in self.guessed and not 155 <= fast <= 190 else fast  # the model guesses badly here
            else:
                t["bpm"] = bpm / 2 if bpm and bpm >= limit else bpm
            t["bpm_guess"] = t["uri"] in self.guessed
        if todo:
            self._save()

    async def _lyrics(self, track: dict) -> str | None:
        """The first lines of the lyrics, "" if there are none, None if they are unavailable right now."""
        artist = re.split(r", | & ", track["artists"])[0]
        title = re.split(r" - |\(|\[", track["name"])[0].strip() or track["name"]
        async with self.lyrics_lock:  # one after the other
            wait = self.lyrics_at - time.monotonic()
            if wait > LYRICS_GAP:
                return None  # we asked too often and have to pause
            await asyncio.sleep(max(wait, 0))
            self.lyrics_at = time.monotonic() + LYRICS_GAP
            try:
                async with self.http.get(
                    LYRICS,
                    params={"artist_name": artist, "track_name": title},
                    headers={"User-Agent": "party-jukebox/1.0"},
                    timeout=ClientTimeout(total=5),
                ) as r:
                    if r.status == 429:
                        pause = r.headers.get("Retry-After", "")
                        self.lyrics_at = time.monotonic() + (int(pause) if pause.isdigit() else 60) * 1.3
                        return None
                    r.raise_for_status()
                    found = await r.json()
                text = next((f["plainLyrics"] for f in found if f.get("plainLyrics")), "")
            except (TimeoutError, ClientError, ValueError, AttributeError, TypeError):
                self.lyrics_at = time.monotonic() + 30  # out of order, do not hold up the music
                return None
            return re.sub(r"\s*\n\s*", " / ", text.strip())[:600]

    async def _feel(self, tracks: list[dict]):
        """Find out the mood of songs. The model hardly knows many German songs, the lyrics help."""
        todo = [t for t in tracks if t["uri"] not in self.moods]
        if not todo:
            return
        lyrics = [await self._lyrics(t) for t in todo]

        async def judge(start: int):
            part = todo[start : start + 8]
            songs = "\n".join(
                f"{i} {t['artists']} - {t['name']}" + (f"\n   Lyrics: {text}" if text else "")
                for i, (t, text) in enumerate(zip(part, lyrics[start : start + 8], strict=True))
            )
            answer = await self.ask(
                "Judge how each song feels to guests at a party. mood: sad if it is melancholic, sorrowful, "
                "heartbroken or gloomy, so that it would dampen the mood of a party, even if it is a big hit; "
                "calm if it is quiet or gentle but not sad; happy if it is cheerful, upbeat or energetic in "
                "sound, even if the lyrics are about a break-up.\n\n"
                f"Songs:\n{songs}\n\nReply only with JSON: "
                '{"songs": [{"i": 0, "about": "what the lyrics are about and how the recording sounds, at most 12 words", "mood": "happy"}]}',
                quick=True,
            )
            for s in self._songs(answer):
                if type(i := s.get("i")) is int and 0 <= i < len(part) and s.get("mood") in MOODS:
                    self.moods[part[i]["uri"]] = s["mood"]
                    if lyrics[start + i] is None:
                        self.vague.add(part[i]["uri"])

        await asyncio.gather(*(judge(n) for n in range(0, len(todo), 8)))
        self._save()

    def ages(self) -> tuple:
        """The mix of ages in steps of 20 %, so that not every single guest changes it."""
        return tuple(round(share * 5) for share in self.shares())

    async def regard_guests(self, planned: list[dict]) -> bool:
        """Check the planned songs again once the mix of ages has changed. True if it had."""
        ages = self.ages()
        if ages == self.profile:
            return False
        vetted, unfit = self.vetted, self.unfit
        self.vetted = set()
        for i in range(0, len(planned), 12):
            await self.vet(planned[i : i + 12])  # the old verdict counts until there is a new one
        phases = {(self.rules.phase, t["uri"]) for t in planned}
        # Everything else is checked again when it comes up.
        self.unfit -= {key for key in unfit | vetted if key not in phases}
        self.profile = ages
        return True

    async def vet(self, tracks: list[dict]):
        """Find the songs that do not suit the phase or the age of the guests."""
        phase = self.rules.phase
        todo = [t for t in tracks if (phase, t["uri"]) not in self.vetted]
        # A genre of another phase only plays because the host or a guest wants it.
        todo = [t for t in todo if "genre" not in t or self.rules.suits_phase(t["genre"])]
        born = ", ".join(f"{share:.0%} {years}" for share, years in zip(self.shares(), BIRTH_YEARS, strict=True) if share)
        if not todo or not (born or phase) or self.rules.get("guest_taste") is None:
            return
        name, about, _ = PHASES[phase]
        asked = []
        if phase:
            asked.append("the mood of this phase")
        if born:
            asked.append("the taste of guests of this age, so that they know it and like it at such a moment")
        songs = "\n".join(f"{i} {t['artists']} - {t['name']}" for i, t in enumerate(todo))
        if self.rules.get("era_mix") is None:
            taste = (
                "Songs from their youth and later hits suit, also timeless classics everybody still plays today. "
                "Music of their parents' or grandparents' generation, unknown songs and the wrong mood do not."
            )
        else:
            taste = (
                "They like variety: well-known hits of every decade suit, older than they are as well as brand-new, "
                "if people still play them at parties. Today's big hits suit every age, also if nobody is that young. Unknown songs, styles only a much older generation dances to and the wrong mood do not."
            )
        answer = await self.ask(
            f"You check the song list of a DJ at a private party in {self.land()}."
            + (f" Guests by year of birth: {born}." if born else "")
            + (f" Current phase: {name}. {about}" if phase else "")
            + f"\nFor each song decide whether it suits {' and '.join(asked)}. {taste}\n\nSongs:\n{songs}\n\nReply only with JSON: "
            '{"songs": [{"i": 0, "why": "at most 8 words", "fits": true}]}',
            quick=True,
        )
        for s in self._songs(answer):
            if type(i := s.get("i")) is int and 0 <= i < len(todo) and isinstance(s.get("fits"), bool):
                key = phase, todo[i]["uri"]
                self.vetted.add(key)
                self.unfit.discard(key)
                if not s["fits"]:
                    self.unfit.add(key)
                    log.info("Does not suit the guests or the phase: %s - %s (%s)", todo[i]["artists"], todo[i]["name"], s.get("why"))

    def _save(self):
        def mood(uri: str) -> str | None:
            return None if uri in self.vague else self.moods.get(uri)

        with contextlib.suppress(OSError):
            GENRES_FILE.write_text(
                json.dumps({
                    u: {"v": CACHE, "genre": g, "year": self.years.get(u), "language": self.languages.get(u), "peak": self.peaks.get(u), "original": self.originals.get(u), "mood": mood(u), "bpm": None if u in self.guessed else self.bpm.get(u), "rank": self.ranks.get(u)}
                    for u, g in self.genres.items()
                })
            )

    def fame(self, track: dict) -> float:
        """How popular a song is at parties, from 0 to 1, judged by public party playlists.

        Until these are counted, chart success and popularity today have to do."""
        peak, rank = self.peaks.get(track["uri"]), self.ranks.get(track["uri"])
        party = self.hits.value(track, self.hits.moment(self.rules.phase))
        if party is not None:
            return 0.8 * party + 0.2 * min((rank or 0) / 1_000_000, 1.0)
        known = [hit_value(peak) / 10] if peak is not None else []
        if rank:  # 0 means that Deezer did not find it, which says little
            known.append(min(rank / 1_000_000, 1.0))
        return sum(known) / len(known) if known else 0.0

    def party_hit(self, track: dict) -> bool:
        """Whether many people play the song at parties or, in other phases, at such a moment."""
        return (self.hits.value(track, self.hits.moment(self.rules.phase)) or 0) >= PARTY_HIT

    def unheard(self, track: dict) -> bool:
        """Whether hardly anybody knows the song."""
        rank = self.ranks.get(track["uri"])
        if rank is None or rank >= OBSCURE:
            return False
        return not any(self.hits.count(track, m)[0] for m in self.hits.lists) if self.hits.lists else not self.peaks.get(track["uri"])

    async def _deezer_search(self, track: dict) -> list[dict]:
        """The versions of the song at Deezer."""
        artist = re.split(r", | & ", track["artists"])[0].replace('"', "")
        title = re.split(r" - |\(|\[", track["name"])[0].strip().replace('"', "")
        found = await self._deezer_find(f'artist:"{artist}" track:"{title}"')
        if not found:  # the exact search misses many well-known songs, and at times all of them
            plain = [re.sub(r"\W", "", x.casefold()) for x in (artist, title)]
            found = [
                f for f in await self._deezer_find(f"{artist} {title}")
                if all(
                    a and re.sub(r"\W", "", str(b).casefold()).startswith(a)
                    for a, b in zip(plain, ((f.get("artist") or {}).get("name"), f.get("title")), strict=True)
                )
            ]  # fmt: skip
        return found

    async def _deezer_tempo(self, track: dict) -> float | None:
        """The tempo Deezer lists for the song. It often knows it only for another release of the same recording."""
        found = await self._deezer_search(track)
        self.ranks[track["uri"]] = max((f.get("rank") or 0 for f in found), default=0)
        length = (track.get("duration_ms") or 0) / 1000
        same = [f for f in found if not OTHER_TAKE.search(f.get("title") or "") and abs((f.get("duration") or 0) - length) <= 60]
        same.sort(key=lambda f: abs(f["duration"] - length))
        releases = [f"isrc:{track['isrc']}"] if track.get("isrc") else []
        for release in releases + [f["id"] for f in same[:5]]:
            for wait in (2, 0):
                async with self.http.get(f"https://api.deezer.com/track/{release}") as r:
                    answer = await r.json()
                if (answer.get("error") or {}).get("code") != 4 or not wait:
                    break
                await asyncio.sleep(wait)  # too many requests
            bpm = answer.get("bpm")
            if isinstance(bpm, int | float) and bpm > 0:
                return bpm
        return None

    async def _deezer_find(self, query: str) -> list[dict]:
        async with self.http.get("https://api.deezer.com/search", params={"q": query, "limit": "10"}) as r:
            return (await r.json()).get("data") or []

    # --- music

    async def classify(self, tracks: list[dict]) -> list[str]:
        todo = [t for t in tracks if t["uri"] not in self.genres]
        if todo:
            genres = "\n".join(f"{k}: {v}" for k, v in GENRES.items())
            songs = "\n".join(
                f"{i} {t['artists']} - {t['name']} (this release: {t.get('year') or '?'})"
                for i, t in enumerate(todo)
            )
            answer = await self.ask(
                "Assign one genre to each song so a party DJ can group them, the most special one that fits, and the year in which this "
                "artist first released the song. The release given is often a later compilation or "
                f"remaster. Leave the year out if you do not know the song. "
                "If, and only if, the recording is a cover of a song that another artist released first, "
                f"name that artist as original. Give as peak the best position of this recording in the "
                f"singles charts of {self.land()}, or worldwide if it is unknown there: 1 for a number one, "
                f"null if it never charted. Give the language of the lyrics "
                f"as a two-letter code, or none for instrumentals.\n\nGenres:\n{genres}"
                f"\n\nSongs:\n{songs}\n\nReply only with JSON: "
                '{"songs": [{"i": 0, "genre": "house", "year": 1998, "peak": 7, "language": "en", "original": "only for covers"}]}',
                quick=True,
            )
            for s in self._songs(answer):
                if type(i := s.get("i")) is int and 0 <= i < len(todo):
                    if s.get("genre") in GENRES:
                        self.genres[todo[i]["uri"]] = s["genre"]
                    if type(year := s.get("year")) is int and 1900 <= year <= datetime.now().year:
                        self.years[todo[i]["uri"]] = year
                    if re.fullmatch("[a-z]{2}|none", language := str(s.get("language")).casefold()):
                        self.languages[todo[i]["uri"]] = language
                    if "peak" in s:
                        self.peaks[todo[i]["uri"]] = s["peak"] if type(s["peak"]) is int and s["peak"] > 0 else 0
                    if isinstance(original := s.get("original"), str) and "only for" not in original:
                        first, artists = (re.sub(r"\W", "", x.casefold()) for x in (original, todo[i]["artists"]))
                        if first and first not in artists and artists not in first:
                            self.originals[todo[i]["uri"]] = original[:100]
            for t in todo:
                if t["uri"] not in self.genres and (
                    genre := await self._deezer_genre(t) or self._apple_genre(t)
                ):
                    self.genres[t["uri"]] = genre
            self._save()
        return [self.genres.get(t["uri"], "other") for t in tracks]

    def year_of(self, track: dict, sure: bool = False) -> int | None:
        """Year of the first release. "sure" ignores Apple's date, often that of a compilation."""
        years = [self.years[track["uri"]]] if track["uri"] in self.years else []
        if (released := track.get("year") or "").isdigit() and (years or not sure):
            years.append(int(released))  # no song is younger than one of its releases
        return min(years, default=None)

    def decade_of(self, track: dict, sure: bool = False) -> str:
        """The key of the decade, "" if unknown."""
        year = self.year_of(track, sure)
        decade = str(year // 10 * 10) if year else ""
        return decade if decade in DECADES else ""

    def speaks(self, track: dict, language: str) -> bool:
        """Whether the lyrics are in the language chosen by the host. Instrumentals always fit."""
        code = self.languages.get(track["uri"], "")
        if language == "int":
            return code not in ("", "de", "en")
        return code in (language, "none")

    @staticmethod
    def _songs(answer: dict) -> list[dict]:
        songs = answer.get("songs")
        return [s for s in songs if isinstance(s, dict)] if isinstance(songs, list) else []

    def _apple_genre(self, track: dict) -> str | None:
        name = (track.get("apple_genre") or "").casefold()
        return next((g for part, g in APPLE_GENRES.items() if part in name), None)

    async def _deezer_genre(self, track: dict) -> str | None:
        if not track.get("isrc"):
            return None
        try:
            async with self.http.get(f"https://api.deezer.com/track/isrc:{track['isrc']}") as r:
                album = (await r.json())["album"]["id"]
            async with self.http.get(f"https://api.deezer.com/album/{album}") as r:
                names = [g["name"].casefold() for g in (await r.json())["genres"]["data"]]
        except (TimeoutError, ClientError, ValueError, KeyError):
            return None
        return next((DEEZER_GENRES[n] for n in names if n in DEEZER_GENRES), None)

    def _host_rules(self) -> str:
        text = (
            f"\n\nIn every genre prefer the party classics and favourites that people in {self.land()} "
            f"really know and love, also local artists.\n\nIt is {datetime.now():%A, %d %B, %H:%M}."
        )
        text += f" {self.progress}"
        if self.occasion:
            text += f" The occasion of the party: {self.occasion}."
        else:
            text += " The host names no occasion. Infer it from the date if that is obvious, else assume an ordinary private party."
        if self.rules.phase:
            name, about, _ = PHASES[self.rules.phase]
            text += f" The host says this is the current phase of the party and it outranks every rule: {name}. {about}"
        if self.rules.texts:
            rules = "\n".join(f"{i}. {r}" for i, r in enumerate(self.rules.texts, 1))
            text += f" Obey the host's rules, the first is the most important:\n<<<\n{rules}\n>>>"
        return text

    async def suggest(
        self,
        genre: str,
        recent: list[dict],
        min_bpm: float | None = None,
        avoid: list[str] | None = None,
        late: bool = False,
        decade: str = "",
        language: str = "",
        mix: dict[str, int] | None = None,
        since: int | None = None,
        choices: list[str] | None = None,
    ) -> list[dict]:
        """Songs for a block. "mix" says how many should come from which decade, "since" excludes earlier ones, "choices" are the songs to choose from."""
        played = "\n".join(f"{t['artists']} - {t['name']}" for t in recent)
        kind = "pleasant, well-known" if genre in CALM or self.rules.phase in QUIET_PHASES else "cheerful, summery" if self.rules.phase == "vibes" else "popular, danceable"
        tempo = f" Each must have at least {min_bpm:.0f} BPM." if min_bpm else ""
        if since and not decade:
            tempo += f" Only songs first released in {since} or later, not a single older one."
        if not self.rules.suits_phase(genre):
            tempo += f" The host has explicitly asked for {genre} now although it is unusual in this phase, so choose the best-known songs of exactly this genre."
        if self.rules.phase in SOFT_PHASES and self.rules.suits_phase(genre) and self.rules.get("soft_start") is not None:
            tempo += " Nothing hard or loud, no rock, metal or punk."
        if late:
            kind = "harder, wilder and quirkier than usual but singable or danceable"
            tempo += (
                " It is late at night, so be bold: for ballermann weird cult and nonsense party hits, "
                "for metal real heavy metal, for techno hard and fast tracks."
            )
        if decade:
            tempo += f" Only songs first released {span(decade)}, no later covers or remixes."
        if self.rules.phase == "vibes" and self.rules.suits_phase(genre):
            tempo += " Take well-known, light feel-good songs that sound like summer. No album tracks or insider tips, no Schlager and nothing that sounds like it."
            if self.rules.get("save_hits") is not None:
                tempo += " Leave out the biggest party hits that fill every dance floor and all R&B, hip-hop and dancehall bangers, they are saved for later."
        elif self.rules.get("song_known") is not None:
            tempo += (
                f" Take the songs that people in {self.land()} really play at such a moment of a private party, those found in most "
                "party playlists first. A radio or chart hit that nobody plays at parties does not count. No album tracks or insider tips."
            )
        if genre in REMAKES and any(self.guests) and self.rules.get("version_remake") is not None and not decade:
            tempo += (
                " About half of the songs should be modern, fast dance covers or remakes, released since 2005, of hits the guests know from "
                "their own youth" + ("" if genre in SEARCHES else ", for example I'm Good (Blue) by David Guetta & Bebe Rexha, Infinity 2008 by Guru Josh Project, "
                "What Is Love by Lost Frequencies, Freed from Desire by Drenchill or Ain't Nobody by Felix Jaehn") + ". Vary them, every song has to be real " + GENRE_NAMES[genre] + ". Only remakes that were hits "
                "themselves. Name the artist and the year of the remake. The other songs are originals, never cover versions."
            )
        elif self.rules.get("version_original") is not None:
            tempo += " Always name the artist who recorded the song first, never a cover version."
        if self.rules.too_sad("sad", genre):
            tempo += " No sad, melancholic or heartbroken songs, not even if they are big hits."
        if language:
            tempo += f" Only songs sung {LANGUAGES[language][1]}."
        guests = self._guest_text()
        if mix:
            guests += "\nThey want to hear more than the music of their own youth. By year of first release suggest exactly: "
            guests += ", ".join(f"{n} from {span(d)}" for d, n in sorted(mix.items())) + ". From every decade take its " + ("best feel-good songs." if self.rules.phase == "vibes" else "biggest party hits.")
        elif guests and not decade:
            guests += f"\nDivide the {IDEAS} songs between the groups according to these shares."
        if choices:
            tempo += (
                f" Choose only songs from the list below that really belong to the genre {genre}, and write artist and title correctly. "
                "Only if the list has too few of this genre, add others " + ("in the same mood." if self.rules.phase == "vibes" else "that are played at almost every party.")
            )
        listed = "\n\nSongs to choose from:\n" + "\n".join(choices) if choices else ""
        unusable = "\n\nDo not suggest these either:\n" + "\n".join(avoid) if avoid else ""
        answer = await self.ask(
            f"You are a DJ at a private party in {self.land()} such as a wedding, a birthday or New Year's Eve, with guests of all ages. It is neither a club nor a festival. Suggest {IDEAS} {kind} songs of the "
            f"genre {genre} ({GENRES[genre]}) that fit well after the last songs in style and "
            f"energy. Only real songs you are sure about, each by a different artist, none of "
            f"those already played.{tempo}{guests}{self._host_rules()}\n\nAlready played, latest last:\n{played}"
            f"{unusable}{listed}"
            '\n\nReply only with JSON: {"songs": [{"artist": "...", "title": "...", "year": 1999, "group": 0}]}',
            creative=True,
        )
        return self._songs(answer)

    async def next_genre(
        self, options: list[str], recent: list[dict], wished: dict[str, int], dancers: dict[str, int], short: list[str] | None = None, later: list[str] | None = None
    ) -> tuple[str, dict | str, str, str] | None:
        """The genre that suits the party best, why, and decade and language to focus on ("" = mixed).

        None if the model has no answer."""
        likes = ", ".join(f"{g} {n}" for g, n in wished.items())
        likes = f"\n\nVotes of the guests tonight by genre: {likes}" if likes else ""
        if dancers:
            likes += "\n\nNumber of guests who say they surely dance to a genre: "
            likes += ", ".join(f"{g} {n}" for g, n in dancers.items())
        played = ", ".join(f"{t['genre']} {self.decade_of(t)} {self.languages.get(t['uri'], '')}".strip() for t in recent)
        if self.decade:
            decade = f" Only songs first released {span(self.decade)} will play, so choose a genre with well-known hits of that time."
            field = ""
        else:
            decade = " Also choose the decade the songs should come from, or an empty string for a mix. Vary the decades and mind the age of the guests."
            if later:
                decade += f" The decade has to be later than that of the last songs, so choose one of these: {', '.join(span(d) for d in later)}."
            elif short:
                decade += f" Too rare so far and therefore welcome now: {', '.join(span(d) for d in short)}."
            field = f'"decade": "one of {", ".join(d for d in DECADES if d)} or empty", '
        if self.language:
            decade += f" Only songs sung {LANGUAGES[self.language][1]} will play, so choose a genre with well-known hits of that kind."
        else:
            decade += (
                f" Also choose the language of the songs: de for German, en for English, int for any other, or an empty string for a mix. "
                f"Vary it like at a party in {self.land()}, where songs to sing along in the local language belong to every evening."
            )
            field += '"language": "de, en, int or empty", '
        answer = await self.ask(
            f"You are a DJ at a private party in {self.land()} such as a wedding, a birthday or New Year's Eve, with guests of all ages. It is neither a club nor a festival. Choose the genre for the next few songs. Vary, "
            f"but suit the occasion, the time and what the guests like.{decade}"
            f"{self._guest_text()}{likes}{self._host_rules()}\n\nGenres played so far, latest "
            f"last: {played}\nChoose one of: {', '.join(options)}\n\n"
            "The reason is one short sentence for the guests, at most 12 words, why this genre fits now. Write it in "
            f"{' and in '.join(lang.NAMES.values())}, each without words of the other language.\n\n"
            'Reply only with JSON: {"genre": "...", ' + field + f'"reason": {json.dumps(dict.fromkeys(lang.NAMES, "..."))}}}',
            creative=True,
        )
        if answer.get("genre") in options:
            focus = str(answer.get("decade") or "")
            focus = focus if focus in DECADES and not self.decade else ""
            language = str(answer.get("language") or "")
            language = language if language in LANGUAGES and not self.language else ""
            reason = answer.get("reason") or ""
            if isinstance(reason, dict):
                reason = {k: str(v)[:140] for k, v in reason.items() if k in lang.NAMES and v}
                reason = lang.each(reason) if reason else ""
            else:
                reason = str(reason)[:140]
            return answer["genre"], reason, focus, language
        return None

    async def understand(self, text: str) -> list[dict]:
        """Turn a wish of the host into rules. What fits no kind of rule stays as text."""
        kinds = "\n".join(
            f"{k}: {t}. {about} params: {json.dumps({n: p['type'] for n, p in params.items()})}"
            for k, (_, t, about, params, _) in KINDS.items()
        )
        answer = await self.ask(
            "A party host describes in their own words what the automatic DJ should do. Express it with "
            f"these kinds of rules:\n{kinds}\n\ntime is HH:MM. genres is a list of these keys: "
            f"{', '.join(f'{k} ({v})' for k, v in GENRE_NAMES.items())}. words is a list. wishes is true if the rule forbids certain songs, false if it is about order, mood or timing.\n"
            'Use the kind "text" with a clear sentence in the language of the host for everything that no other kind '
            f"expresses completely. Never invent anything.\n\nThe host says:\n<<<\n{text}\n>>>\n\n"
            'Reply only with JSON: {"rules": [{"kind": "block_max", "params": {"n": 4}}]}'
        )
        found = []
        for rule in answer.get("rules") if isinstance(answer.get("rules"), list) else []:
            with contextlib.suppress(UserError):
                found.append(check_rule({k: rule.get(k) for k in ("kind", "params")}))
        return found or [check_rule({"kind": "text", "params": {"text": text}})]
