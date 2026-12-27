"""The party: wishes and votes of the guests, the Auto-DJ and what the player has to do."""

import asyncio
import contextlib
import copy
import hashlib
import itertools
import json
import logging
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field

from aiohttp import ClientError

import genres
import journal
import push
from brain import BIRTH_YEARS, IDEAS, MOODS, Brain
from lang import N, T, join, original, sentences, speak, spellings, tell, word
from music import MARKET, ROOT, Music, UserError, artist_names, song_key, title_key
from plan import Need, Situation, by_tempo, fits, genre_tests, main_decade, make_plan, rank, score, votes
from rules import (
    CALM, COUNTRIES, DANCE_TEMPO, DANCED_TO, DATED, DECADES, EARLY_PHASES, GENRE_ERAS, GENRE_NAMES, GERMAN_SPEAKING, HOMELY, LANGUAGE_NAMES, LANGUAGES, LEGACY, NICHE, NOT_DANCED, PHASES, QUIET_PHASES, REMAKES, SEARCHES, SOFT_PHASES, Rules, choose, clock_now, close, minutes,
    title,
)  # fmt: skip

log = logging.getLogger("party")

PARTY_FILE = ROOT / ".party.json"
SETTINGS_FILE = ROOT / ".settings.json"
EVENING = 12 * 3600  # songs older than this may play again
TICK = 1.0
IDEAS_PAUSE = 15.0  # before asking again after nothing was found
ENOUGH_OF_ERA = 3  # with fewer songs of a decade the Auto-DJ tries another one before the block begins
NOTICE = 120.0  # how long the host sees that no songs were found
IDEAS_TRIES = 2
MOST_FAILURES = 3  # songs in a row that the player could not play, then it tries more slowly
PREPARE = 15  # seconds before the end of a song when the player loads the next one
SKIP_BLOCKS = 2  # so many other blocks play before a genre that the host left out may return
RETRY = 10.0
STALLED = 15.0  # seconds without sound after which the next song starts
CHILDHOOD = 10  # songs this many years older than a guest still belong to their childhood
FAMOUS = 300_000  # popularity at Deezer from which on a song may be older than the guests if all times are mixed
LATEST = 2010  # even for very young guests songs from this year on will do, else there are too few
MODERN = 2005  # year from which on a new version of an old hit counts as modern
LOOK_BACK = 24  # songs that count for the mix of decades
EVERGREEN = 700_000  # popularity at Deezer from which a song of any age is still well known
MODERN = 2010  # music of today begins here
SOON = 130.0  # seconds before a song that its fans get a notification
LOOKING = 5.0  # seconds since the page of a guest was last on screen, then it shows the news itself
DEVICES = 4  # of one guest that get notifications
PROPOSALS = 10  # songs shown to a guest who has none in mind
PROPOSED = 600.0  # seconds until the model is asked again for a kind of songs it knew no more of
ACTIVE = 600  # seconds a guest counts as active after the page was last open, phones sleep in between
STOCK = 12  # songs kept ready for when suggestions are late
START_PATIENCE = 15.0  # how long the first song may wait for a proper suggestion
SKIP_PATIENCE = 12.0  # how long a skip waits for songs of the genre the host chose
SEASON = re.compile(
    r"christmas|xmas|weihnacht|ring out the bells|glöckchen|schneeflöck|santa|jingle|rudolph|let it snow|feliz navidad|"
    r"driving home|sleigh|winter wonderland|mistletoe|boy child|holy night|stille nacht|drummer boy|frosty|noel|"
    r"holly jolly|most wonderful time|advent|holiday", re.I)
EXPIRED = (UserError, ClientError, TimeoutError)
# Parts of a title that tell the version. Only what follows a dash or bracket counts, so that
# "Live Is Life" is not a live version.
FAKE = re.compile(r"[-(\[].*\b(karaoke|instrumental|demo|cover|tribute|sped up|slowed)\b", re.I)
LIVE = re.compile(r"[-(\[].*\b(live|acoustic|akustik|unplugged)\b", re.I)
MIXED = re.compile(r"[-(\[].*\bmixed\b", re.I)  # cut out of a DJ mix
RADIO = re.compile(r"[-(\[].*\b(radio|single)\s+(edit|mix|version|cut)\b", re.I)
LONG = re.compile(r"[-(\[].*\b(extended|club mix|mixed|remix|rework|bootleg|mashup|12\s*(\"|''|inch)|maxi)", re.I)
MIX = re.compile(r"[(\[]([^)\]]*)[)\]]|\s-\s(.+)$")  # what follows the title
VERSION = re.compile(r"\b(mix|edit|version|cut|remix|rework|bootleg|mashup|dub|radiocut)\b|\d+\s?mix\b", re.I)
# Words that tell nothing about who made the version. With any other word it is somebody's remix.
PLAIN = re.compile(
    r"radio|single|edit|mix|version|versión|cut|original|album|short|main|special|classic|video|vocal|german|english|deutsch\w*|"
    r"uk|us|euro|mono|stereo|the|no|rap|part|parts|pt|inch|digital|new|\d+|(?:digital(?:ly)?)?remaster\w*|explicit|clean|from|feat|with", re.I)
RADIO_SEARCH = 270_000  # ms, for longer songs it is worth looking for a radio edit
SHOWN = ("uri", "name", "artists", "cover", "genre", "duration_ms", "bpm", "bpm_guess", "by",
         "pos", "of")  # fmt: skip

HOME = MARKET.upper() if MARKET.upper() in COUNTRIES else "DE"  # the country for "Automatic"
# For each property the host can set, "" means that the Auto-DJ decides.
SETTINGS = {
    "occasion": "",
    "title": "",  # name of the party, for everybody to see and for the model
    "phase": "",
    "decade": "",
    "language": "",
    "country": "",  # whose party classics to play, not the country of the subscription
    "autodj": True,
    "volume": 80,
}


def radio_edit(track: dict) -> bool:
    """Whether this is the radio edit of the original, not the radio mix of somebody else."""
    return bool(RADIO.search(track["name"])) and not foreign_mix(track)


def foreign_mix(track: dict) -> bool:
    """Whether somebody else mixed the song, for example "(Boy Wunder Radio Mix)"."""
    artists = re.sub(r"\W", "", track["artists"].casefold())
    for m in MIX.finditer(track["name"]):
        part = m.group(1) or m.group(2) or ""
        if not VERSION.search(part) or re.match(r"\s*(feat|ft|with|from|live)\b", part, re.I):
            continue
        others = [w for w in re.findall(r"[^\W_]+", re.sub(r"['’]s\b", "", part)) if not PLAIN.fullmatch(w)]
        if any(w.casefold() not in artists for w in others if not VERSION.fullmatch(w)):
            return True
    return False


def mismatch(track: dict, title: str) -> tuple[bool, bool]:
    """Sorts the song that was meant first, and its original before other versions."""

    extra = re.sub(r"[(\[](feat|with|from)\b[^)\]]*[)\]]", "", track["name"], flags=re.I)
    plain = not re.search(r" - |\(|\[", extra) or radio_edit(track) or re.search("remaster", extra, re.I)
    return title_key(track["name"]) != title_key(title), not plain


def check_settings(new: dict) -> dict:
    """The known settings among the values, raises UserError if one is unusable."""
    out = {}
    for key, value in new.items():
        if key not in SETTINGS:
            continue
        if key == "occasion" and isinstance(value, str):
            value = original(value)
        if key == "volume" and type(value) is int:
            value = max(0, min(100, value))
        elif type(value) is not type(SETTINGS[key]) or value not in {"phase": PHASES, "decade": DECADES, "language": LANGUAGES, "country": ["", *COUNTRIES]}.get(key, [value]):
            raise UserError("Invalid setting")
        if key == "title":
            value = re.sub(r"\s+", " ", value).strip()[:60]
        out[key] = value[:300] if isinstance(value, str) else value
    return out


@dataclass
class Proposals:
    """Songs looked up for guests who have none in mind, all of the same genre, decade and language."""

    songs: list[dict] = field(default_factory=list)
    waiting: list[dict] | None = None  # from playlists, not sorted in yet. None if these were not looked for
    pause: float = 0.0  # until then the model is not asked again
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one after the other, the next guest may want the same
    asking: asyncio.Task | None = None


class Party:
    def __init__(self, music: Music, brain: Brain, rules: Rules):
        self.music, self.brain, self.rules = music, brain, rules
        self.seen: dict[str, float] = {}  # when the guest page was last open, by guest
        self.guests: dict[str, dict] = {}  # id -> name and time of the last wish
        self.aliases: dict[str, str] = {}  # further devices of a guest -> id
        self.wishes: list[dict] = []
        self.ideas: list[dict] = []
        self.spare: list[dict] = []
        self.current: dict | None = None
        self.count = 0  # songs of the running genre block
        self.goal = 0  # how many songs the host wants in it if that is more than usual
        self.history: list[dict] = []
        self.paused = False
        self.forced: str | None = None  # genre the host chose for the next block
        self.chosen: str | None = None  # the same, until that block is over
        self.auto: tuple[str, dict | str] | None = None
        self.proposed: dict[tuple, Proposals] = {}  # by genre, decade and language
        self.pushes: dict[str, list[dict]] = {}  # where to send notifications, by guest
        self.told: set[tuple] = set()  # guest, song and occasion of those sent
        self.looking: dict[str, float] = {}  # when the page of a guest was last on screen
        self.shown: dict[tuple, set[str]] = {}  # titles a guest has seen already, by guest, genre, decade and language
        self.disliked: set[str] = set()  # titles the guests voted out
        self.order: list[str] = []  # how the host arranged the rest of the running block
        self.later: list[tuple[list[str], bool]] = []  # the same for later blocks, see Situation
        self.settings = dict(SETTINGS)
        # The player is a browser tab, connected through a WebSocket.
        self.player = None
        self.position = (0.0, time.monotonic(), False)  # seconds, when reported, running
        self.duration = 0.0
        self.serial = 0  # tells late reports about an earlier song apart
        self.failures = 0
        self.prepared = 0  # serial of the song during which the next one was announced
        self.stalls = 0  # songs in a row without any sound
        self.sound_at = time.monotonic()  # when music was last heard
        self.retry_at = 0.0
        self.stocking: asyncio.Task | None = None
        self.counting: asyncio.Task | None = None
        self.regarding: asyncio.Task | None = None
        self.stock_at = 0.0
        self.error: dict | str = ""
        self.notice: tuple[dict | str, float] = "", 0.0  # what the host has to know although the music plays on, and until when
        self.given_up: set[str] = set()  # genres that only had songs of the decade before
        self.cramped = False  # the Auto-DJ had to choose a genre again too soon
        self.scarce: set[tuple[str, int]] = set()  # genre and decade of which nothing more was found, so a block may go beyond
        self.listed: dict[tuple, list[dict]] = {}  # songs of public playlists by genre, decade and language
        self.empty_eras: set[tuple[str, str]] = set()  # genre and decade without a single song
        self.eased: str | None = None  # chosen genre of which the party playlists have too few songs
        self.saved: asyncio.Future | None = None
        self.thinking: asyncio.Task | None = None
        self.focus: dict[str, tuple[str, str]] = {}  # decade and language the Auto-DJ chose, by genre
        self.skipped: dict[str, dict] = {}  # genres the host left out: for how many blocks, and songs that still play
        self.barren: set[str] = set()  # genres without any song left to suggest
        self.resting: dict[tuple, float] = {}  # searches that found nothing, and until when
        self.jobs: set[asyncio.Task] = set()
        self._read()
        self._count_guests()

    # --- storage

    def _read(self):
        with contextlib.suppress(OSError, ValueError, UserError, AttributeError):
            stored = json.loads(SETTINGS_FILE.read_text())
            if stored.get("phase") not in PHASES:  # some phases no longer exist
                stored["phase"] = ""
            self.settings |= check_settings(stored)
        self._apply()
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
            old = json.loads(PARTY_FILE.read_text())
            if time.time() - old["at"] < EVENING:
                self.guests, self.wishes = old["guests"], old["wishes"]
                self.current, self.count, self.goal = old["current"], old["count"], old.get("goal", 0)
                self.disliked = set(old.get("disliked", []))
                self.history = [t for t in old["history"] if time.time() - t["at"] < EVENING]
                for t in self.wishes + self.history + ([self.current] if self.current else []):
                    t["genre"] = LEGACY.get(t["genre"], t["genre"])
                for guest in self.guests.values():
                    if "genres" in guest:
                        guest["genres"] = list(dict.fromkeys(LEGACY.get(g, g) for g in guest["genres"]))
                self.aliases = {k: g for k, g in old.get("aliases", {}).items() if g in self.guests}
                self.pushes = {k: p for k, p in old.get("pushes", {}).items() if k in self.guests}
                self._recount()
                for key in list(self.guests):  # signed up twice before that was noticed
                    if key in self.guests and (twin := self._twin(self.guests[key]["name"], self.guests[key].get("year"), key)):
                        self._merge(twin, key)
                self.seen = {k: time.monotonic() - (time.time() - g["here"]) for k, g in self.guests.items() if g.get("here")}
                self.paused = old["paused"]
                self.position = (old["position"], time.monotonic(), False)
                known = self.wishes + self.history + ([self.current] if self.current else [])
                self.music.known |= {t["uri"]: t for t in known if "preview" in t}

    def save(self):
        data = {
            "at": time.time(), "guests": self.guests, "aliases": self.aliases, "pushes": self.pushes, "wishes": self.wishes,
            "current": self.current, "count": self.count, "goal": self.goal, "history": self.history,
            "paused": self.paused, "position": self.elapsed(), "disliked": sorted(self.disliked),
        }  # fmt: skip
        with contextlib.suppress(OSError):
            temp = PARTY_FILE.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False))
            temp.replace(PARTY_FILE)

    async def configure(self, new: dict):
        new = check_settings(new)
        if any(new.get(k, self.settings[k]) != self.settings[k] for k in ("occasion", "title", "phase", "decade", "language", "country")):
            self.forget_ideas()
        self.settings |= new
        self._apply()
        if "country" in new:
            self.spare, self.stock_at = [], 0.0
        if "phase" in new and self.chosen and not self.rules.suits_phase(self.chosen):
            self.forced = self.chosen = None
        if new.keys() & {"phase", "decade", "language"}:
            self._hurry()
        SETTINGS_FILE.write_text(json.dumps(self.settings, ensure_ascii=False))
        if "volume" in new:
            await self._tell(cmd="volume", volume=self.settings["volume"])

    def _apply(self):
        about = [self.settings["occasion"], self.settings["title"]]
        self.brain.occasion = ", ".join(a for a in about if a)
        self.rules.phase = self.settings["phase"]
        self.brain.decade, self.brain.language = self.settings["decade"], self.settings["language"]
        country = self.settings["country"] or HOME
        genres.apply(country)
        self.brain.set_country(country)

    # --- genres of the host

    def genres(self) -> list[dict]:
        """All genres for the host page."""
        out = []
        for key, name in genres.sorted_names().items():
            if key == "other":
                continue
            mine = genres.own.get(key) or genres.edits.get(key) or {}
            out.append({"about": "", "like": "", "from": None, "to": None, "songs": []} | mine | {
                "key": key, "name": name, "own": key in genres.own, "edited": key in genres.edits, "blocked": self.rules.blocked(key),
            })  # fmt: skip
        return out

    async def save_genre(self, data: dict) -> str:
        """Add an own genre or change one. What the host leaves empty is filled in by the model."""
        key = data.get("key") or ""
        if key and (key not in GENRE_NAMES or key == "other"):
            raise UserError("This genre no longer exists")
        entry = genres.check(data, key)
        if key and key not in genres.own:
            # A name the host left as it is may still change with the country.
            name = entry["name"] if entry["name"] not in spellings(GENRE_NAMES[key]) or genres.edits.get(key, {}).get("name") else ""
            genres.edits[key] = {"name": name, "about": entry["about"]}
            if not name and not entry["about"]:
                del genres.edits[key]
            self._genres_changed()
            return entry["name"]
        if not key and len(genres.own) >= genres.MOST:
            raise UserError("More than {n} genres of your own are not possible", n=genres.MOST)
        if not all(entry[k] for k in ("about", "like", "from", "to", "songs")):
            choices = [g for g in genres.BUILT_IN["GENRE_NAMES"] if g != "other"]
            idea = genres.check(await self.brain.describe_genre(entry["name"], entry["about"], choices) | {"name": entry["name"]}, key)
            entry = genres.check({k: v or idea[k] for k, v in entry.items()}, key)
        entry["like"] = entry["like"] or "pop"
        key = key or genres.new_key(entry["name"])
        genres.own[key] = entry
        self.brain.resort(entry["like"], entry["from"] or 0, (entry["to"] or 9990) + 9)
        self.brain.resort(key, 0, 9999)
        self._genres_changed()
        waiting = [t for t in self.wishes + self.spare if t["genre"] in (key, entry["like"])]
        if waiting:
            for t, genre in zip(waiting, await self.brain.classify(waiting), strict=True):
                t["genre"] = genre
            self.save()
        return entry["name"]

    def delete_genre(self, key: str):
        """Remove an own genre, its songs go back to the related one. A built-in genre gets back its name and meaning."""
        if key in genres.edits:
            del genres.edits[key]
        elif key in genres.own:
            like = genres.own.pop(key)["like"] or "pop"
            self.brain.rename_genre(key, like)
            for t in [*self.wishes, *self.history, *self.ideas, *self.spare, *([self.current] if self.current else [])]:
                t["genre"] = like if t["genre"] == key else t["genre"]
            for guest in self.guests.values():
                guest["genres"] = list(dict.fromkeys(like if g == key else g for g in guest.get("genres", [])))
            self.forced = None if self.forced == key else self.forced
            self.chosen = None if self.chosen == key else self.chosen
            self.auto = None if self.auto and self.auto[0] == key else self.auto
            self.skipped.pop(key, None)
        else:
            raise UserError("This genre no longer exists")
        self._genres_changed()

    def block_genre(self, key: str, blocked: bool):
        """Switch a genre off or on, with the rule for that."""
        if key not in GENRE_NAMES:
            raise UserError("This genre no longer exists")
        items = copy.deepcopy(self.rules.items)
        for rule in [i for i in items if i["kind"] == "block_genres"]:
            rule["params"]["genres"] = [g for g in rule["params"]["genres"] if g != key]
        items = [i for i in items if i["kind"] != "block_genres" or i["params"]["genres"]]
        if blocked:
            rule = next((i for i in items if i["kind"] == "block_genres" and i["on"]), None)
            if not rule:
                items.append(rule := {"kind": "block_genres", "params": {"genres": []}})
            rule["params"]["genres"].append(key)
        self.rules.replace(items, self.rules.version)
        self.forget_ideas()

    def _genres_changed(self):
        genres.save()
        self._apply()
        for rule in self.rules.items:  # they may name a genre that is gone
            if "genres" in rule["params"]:
                rule["params"]["genres"] = [g for g in rule["params"]["genres"] if g in GENRE_NAMES]
        self.rules.replace([r for r in self.rules.items if r["kind"] != "block_genres" or r["params"]["genres"]], self.rules.version)
        self.forget_ideas()
        self.save()

    def forget_ideas(self):
        """Suggestions made under other circumstances no longer fit."""
        self.spare = [*self.ideas, *self.spare][: STOCK * 3]  # keeps the music going meanwhile
        self.ideas, self.auto = [], None
        self.focus.clear()
        self.empty_eras.clear()
        self.given_up.clear()
        self.scarce.clear()
        self.listed.clear()
        self.resting.clear()

    # --- guests

    def join(self, guest: str, name: str, year, genres):
        """Sign up, or change the details later. The same name and year of birth again is the same guest, maybe with another device."""
        guest = self.known_as(guest)
        name = re.sub(r"\s+", " ", name).strip()[:24]
        if not name:
            raise UserError("Please enter your name")
        if type(year) is not int or not 1920 <= year <= time.localtime().tm_year - 3:
            raise UserError("Please enter your year of birth, for example 1985")
        chosen = [g for g in GENRE_NAMES if isinstance(genres, list) and g in genres and g not in NOT_DANCED]
        if not chosen:
            raise UserError("Please tick at least one genre you dance to")
        if twin := self._twin(name, year, guest):
            if len(self.aliases) >= 5000:
                raise UserError("Too many guests")
            if guest in self.guests:
                self._merge(guest, twin)
            self.aliases[guest] = guest = twin
        if guest not in self.guests and len(self.guests) >= 2000:
            raise UserError("Too many guests")
        self.guests[guest] = self.guests.get(guest, {"last": 0, "joined": time.time(), "did": {}}) | {"name": name, "year": year, "genres": chosen, "changed": time.time()}
        for t in self.wishes:
            if t["guest"] == guest:
                t["by"] = name
        self._count_guests()
        self.save()

    def known_as(self, device: str) -> str:
        """The id of the guest who uses this device."""
        return self.aliases.get(device, device)

    def _twin(self, name: str, year: int | None, guest: str) -> str | None:
        """Another entry of the same person."""
        return next((k for k, g in self.guests.items() if year and k != guest and g.get("year") == year and g["name"].casefold() == name.casefold()), None)

    def _tracks(self) -> list[dict]:
        return [*self.wishes, *self.ideas, *self.spare, *self.history, *([self.current] if self.current else [])]

    def _merge(self, old: str, guest: str):
        """Make two entries one guest, with everything both did."""
        gone, kept = self.guests.pop(old), self.guests[guest]
        for t in self._tracks():
            for key in ("votes", "downs"):
                if old in (t.get(key) or []):
                    t[key] = list(dict.fromkeys(guest if g == old else g for g in t[key]))
            if t.get("guest") == old:
                t["guest"] = guest
            if guest in (t.get("votes") or []) or t.get("guest") == guest:
                t["downs"] = [g for g in t.get("downs") or [] if g != guest]
        latest = max((gone, kept), key=lambda g: g.get("changed") or g.get("joined") or 0)  # the newest details count
        kept |= {k: latest[k] for k in ("name", "genres", "changed") if k in latest}
        did, more = kept.setdefault("did", {}), gone.get("did", {})
        did |= {k: did.get(k, 0) + n for k, n in more.items()}
        kept["last"] = max(kept.get("last", 0), gone.get("last", 0))
        for key, pick in (("joined", min), ("here", max)):
            if times := [g[key] for g in (kept, gone) if g.get(key)]:
                kept[key] = pick(times)
        if seen := [self.seen[k] for k in (old, guest) if k in self.seen]:
            self.seen[guest] = max(seen)
        self.seen.pop(old, None)
        if more_devices := self.pushes.pop(old, []):
            self.pushes[guest] = (self.pushes.get(guest, []) + more_devices)[-DEVICES:]
        self.aliases = {k: guest if g == old else g for k, g in self.aliases.items()} | {old: guest}

    @staticmethod
    def tag(guest: str) -> str:
        """Names a guest for the host page. The id itself is the key to the guest's page."""
        return hashlib.sha256(guest.encode()).hexdigest()[:16]

    def remove_guest(self, tag: str):
        """Host: forget a guest with all open wishes and votes. Whoever is still there can sign up again."""
        guest = next((k for k in self.guests if self.tag(k) == tag), None)
        if not guest:
            raise UserError("This guest is no longer there")
        for t in self._tracks():
            wished = votes(t) > 0
            for key in ("votes", "downs"):
                if guest in (t.get(key) or []):
                    t[key] = [g for g in t[key] if g != guest]
            mine = t.get("guest") == guest
            if mine:
                t["guest"], t["by"] = None, ""
            if wished and not votes(t) and any(w is t for w in self.wishes):
                self.wishes = [w for w in self.wishes if w is not t]
                if not mine:  # a suggestion of the Auto-DJ this guest voted for
                    self.ideas.append(t)
        del self.guests[guest]
        self.seen.pop(guest, None)
        self.pushes.pop(guest, None)
        self.aliases = {k: g for k, g in self.aliases.items() if g != guest}
        self._count_guests()
        self.save()

    def new_event(self):
        """Forget guests, wishes, votes and history. The current song plays on."""
        self.guests, self.aliases, self.seen, self.disliked = {}, {}, {}, set()
        self.wishes, self.history = [], []
        self.shown.clear()
        self.pushes.clear()
        self.told.clear()
        self.order, self.later, self.forced, self.chosen, self.skipped = [], [], None, None, {}
        if self.current:
            self.current = self.current | {"guest": None, "by": "", "votes": [], "downs": []}
        self.forget_ideas()
        self._count_guests()
        self.save()

    def _count_guests(self):
        self.brain.set_guests([g["year"] for g in self.guests.values() if g.get("year")])

    def _recount(self):
        """What guests of an older version did, as far as the songs still tell."""
        tracks = self.wishes + self.history
        for key, guest in self.guests.items():
            if "did" not in guest:
                guest["did"] = {
                    "wishes": sum(t.get("guest") == key for t in tracks),
                    "ups": sum(key in (t.get("votes") or []) and t.get("guest") != key for t in tracks),
                    "downs": sum(key in (t.get("downs") or []) for t in tracks),
                }

    def _did(self, guest: str | None, what: str, n: int = 1):
        """Count what a guest did. Songs may go, but the count stays."""
        if n and guest in self.guests:
            did = self.guests[guest].setdefault("did", {})
            did[what] = max(did.get(what, 0) + n, 0)

    def allow_push(self, guest: str, to: dict, on: bool = True):
        """Send notifications to a device of the guest, or no more."""
        if guest not in self.guests:
            raise UserError("Please enter your name first")
        for key in list(self.pushes):  # whoever signed up last on the device
            self.pushes[key] = [p for p in self.pushes[key] if p["endpoint"] != to["endpoint"]]
        if on:
            self.pushes.setdefault(guest, []).append(to)
            self.pushes[guest] = self.pushes[guest][-DEVICES:]
        self.pushes = {k: p for k, p in self.pushes.items() if p}
        self.save()

    def news(self):
        """Tell guests that their song comes soon or plays, on the phone if they do not have the page on screen."""
        if not self.pushes or not self.current or self.paused or self.player is None or self.player.closed:
            return
        left = self.duration - self.elapsed()
        songs = [(self.current, "now")] if self.elapsed() < 30 else []
        if left <= SOON and (plan := self.plan()[0]):
            songs.append((plan[0], "next"))
        for t, when in songs:
            for guest in self.pushes:
                mine = t.get("guest") == guest
                if not mine and guest not in (t.get("votes") or []) or (guest, t["uri"], when) in self.told:
                    continue
                self.told.add((guest, t["uri"], when))
                if time.monotonic() - self.looking.get(guest, -LOOKING) < LOOKING:
                    continue
                if when == "now":
                    title, more = T("Your song is playing now!" if mine else "A song you like is playing now!"), T("Off to the dance floor!")
                else:
                    title = T("Your song is next!" if mine else "A song you like is next!")
                    more = N(max(round(left / 60), 1), "It starts in about {n} minute.", "It starts in about {n} minutes.")
                for to in self.pushes[guest]:
                    text = speak(to["lang"], {"title": title, "body": join([f"{t['name']} – {t['artists']}", more], "\n")})
                    self._background(self._notify(guest, to, text | {"icon": t.get("cover") or "/web/icon-192.png", "url": to["page"]}))

    async def _notify(self, guest: str, to: dict, message: dict):
        try:
            journal.write("notification", guest=self.tag(guest), title=message["title"], body=message["body"])
            if not await push.send(self.music.http, to, message):
                self.pushes[guest] = [p for p in self.pushes.get(guest, []) if p is not to]
        except (ClientError, TimeoutError, ValueError) as e:
            log.warning("Notification: %s", type(e).__name__)  # not more, the address is a secret of the guest

    def see(self, guest: str, looking: bool = True):
        """The guest has the guest page open, and with "looking" also on screen."""
        self.seen[guest] = time.monotonic()
        if looking:
            self.looking[guest] = time.monotonic()
        else:
            self.looking.pop(guest, None)
        self.guests[guest]["here"] = time.time()

    def crowd(self) -> list[dict]:
        """Every guest with taste and activity, for the host only."""
        since, now = time.monotonic() - ACTIVE, time.time()
        played = Counter(t.get("guest") for t in self.history)
        return [
            {
                "id": self.tag(key), "name": g["name"], "year": g.get("year"), "genres": g.get("genres", []),
                "active": self.seen.get(key, since - 1) >= since,
                "away": round(now - g["here"]) if g.get("here") else None,
                "played": played[key],
            } | {k: g.get("did", {}).get(k, 0) for k in ("wishes", "ups", "downs")}
            for key, g in self.guests.items()
        ]  # fmt: skip

    def _guest(self, guest: str) -> dict:
        if guest not in self.guests:
            raise UserError("Please enter your name first")
        return self.guests[guest]

    def forbidden(self, track: dict) -> dict | None:
        """Why the host's settings rule out a song."""
        text = f"{track['artists']} {track['name']}".casefold()
        for bad in (w for rule in self.rules.all("block_words") for w in rule["words"]):
            if re.search(rf"(?<!\w){re.escape(bad.casefold())}(?!\w)", text):
                return T("“{word}” is blocked today", word=bad)
        if rule := self.rules.get("no_far_right"):
            # In the title only as a guest, the names are also ordinary words.
            singers = " ".join([track["artists"], *re.findall(r"\b(?:feat|ft|with|mit)\b.*", track["name"], re.I)]).casefold()
            for artist in rule["artists"]:
                if re.search(rf"(?<!\w){re.escape(artist.casefold())}(?!\w)", singers):
                    return T("Songs by {artist} do not play here", artist=artist)
        if track.get("explicit") and (rule := self.rules.get("explicit")):
            if not rule["from"]:
                return T("Explicit titles are blocked today")
            start = minutes(rule["from"])
            if (clock_now() - start) % 1440 >= (6 * 60 - start) % 1440:
                return T("Explicit titles are only possible from {time}", time=rule["from"])
        return None

    def _suits(self, track: dict, genre: str = "", era: tuple[str, str] | None = None, bridge: bool = False) -> bool:
        """Whether the Auto-DJ may pick the song, for a block of the genre if one is given.

        Wishes of the guests may be of any decade or language and also covers. With "era" a guest asks for
        this decade and language, then the taste of the others does not matter. With "bridge" the song may be of
        another decade if the rules let it end a block, the plan takes care of that."""
        if votes(track) and era is None:
            return True
        if self._unwanted_cover(track, genre or track.get("genre", "")):
            return False
        if era is None and self._sounds_hard(track, genre):
            return False
        if era is None and not self._party_song(track, genre or track.get("genre", "")):
            return False
        sad = self.rules.too_sad(self.brain.moods.get(track["uri"], ""), genre or track.get("genre", ""))
        if sad and not self.brain.party_hit(track):
            return False
        if era is None and not self._suits_guests(track, genre or track.get("genre", "")):
            return False
        dance = "discofox" if self.rules.phase == "couples" and (genre or track.get("genre")) == "schlager" else genre or track.get("genre", "")
        slowest, fastest = DANCE_TEMPO.get(dance, (0, 999))
        if not slowest <= (track.get("bpm") or slowest) <= fastest:
            return False
        decade, language = self._era(genre) if era is None else era
        if language and not self.brain.speaks(track, language):
            return False
        if era is None and (self.brain.year_of(track) or 9999) < self._earliest(genre):
            return False
        if bridge and self.rules.get("one_decade") is not None:
            return True
        return not decade or self.brain.decade_of(track) == decade or era is None and self._near(track, int(decade))

    def _sounds_hard(self, track: dict, genre: str) -> bool:
        """Whether Apple lists a song as rock although it is filed under pop, which is too hard for the calm start.

        The same goes for Schlager right before the dancing."""
        if self.rules.get("soft_start") is None or self.rules.phase not in SOFT_PHASES or genre and not self.rules.suits_phase(genre):
            return False
        words = ("rock", "metal", "punk", "schlager") if self.rules.phase == "vibes" else ("rock", "metal", "punk")
        return any(w in (track.get("apple_genre") or "").casefold() for w in words)

    def _earliest(self, genre: str = "") -> int:
        """The Auto-DJ plays no older songs right now, 0 if any will do. What the host chose on purpose goes first."""
        if self.settings["decade"]:
            return 0
        return max(self._genre_since(genre), self._phase_since(genre))

    def _genre_since(self, genre: str) -> int:
        """The first year of the genre by the rules of the host."""
        return max((r["since"] for r in self.rules.all("genre_since") if genre in r["genres"]), default=0)

    def _phase_since(self, genre: str) -> int:
        """The first year of songs that suit the phase."""
        if genre and not self.rules.suits_phase(genre):
            return 0
        if self.rules.phase == "couples":
            rule, born = self.rules.get("couples_own"), sorted(self._born())
            if not rule or genre in DATED:  # nobody would find a waltz or swing from later on
                return 0
            return min(born[len(born) // 2] + rule["age"], LATEST) if born else 1990
        rule = self.rules.get("warmup_modern")
        return rule["since"] if rule and self.rules.phase in EARLY_PHASES else 0

    def _party_only(self, genre: str) -> int:
        """In how many public party playlists a song has to be right now, 0 if that does not matter."""
        rule = self.rules.get("party_only")
        return 0 if not rule or self.rules.phase in QUIET_PHASES | {"kids"} or genre in NICHE or not self.rules.suits_phase(genre) or genre == self.chosen == self.eased else rule["n"]

    def _choices(self, genre: str, used: set[str]) -> list[str]:
        hits = self.brain.hits
        if self.rules.phase == "vibes" and self.rules.suits_phase(genre):
            songs = hits.choices(2, used, "vibes")
            return [s for s in songs if not self._saved(dict(zip(("artists", "name"), s.split(": ", 1), strict=True)), genre)]
        least = self._party_only(genre)
        return hits.choices(least, used) if least else []

    def _saved(self, track: dict, genre: str) -> bool:
        """Whether the song is such a big party hit that it has to wait until everybody is dancing."""
        rule = self.rules.get("save_hits")
        if not rule or self.rules.phase != "vibes" or not self.rules.suits_phase(genre):
            return False
        hits = self.brain.hits
        least = hits.biggest(rule["n"])
        return bool(least) and hits.count(track, "party")[0] >= least or hits.for_peak_time(track)

    def _party_song(self, track: dict, genre: str) -> bool:
        if self._saved(track, genre):
            return False
        least = self._party_only(genre)
        if not least:
            return True
        count, total = self.brain.hits.count(track, "vibes" if self.rules.phase == "vibes" else "party")
        return not total or count >= least  # the playlists may not be counted yet

    def _remake(self, track: dict, genre: str) -> bool:
        """Whether the song is an old hit in a new dance version, which is welcome in such a genre."""
        year = self.brain.year_of(track)
        return (
            genre in REMAKES and self.rules.get("version_remake") is not None
            and track["uri"] in self.brain.originals and (not year or year >= MODERN)
        )  # fmt: skip

    def _unwanted_cover(self, track: dict, genre: str) -> bool:
        cover = track["uri"] in self.brain.originals
        return cover and self.rules.get("version_original") is not None and not self._remake(track, genre)

    def _born(self) -> list[int]:
        return [g["year"] for g in self.guests.values() if g.get("year")]

    def _grew_up(self, year: int) -> int:
        """How many guests know songs of that year from their childhood or later."""
        return sum(year >= born - CHILDHOOD for born in self._born())

    def _suits_guests(self, track: dict, genre: str) -> bool:
        """Whether the guests are likely to know the song and to like it in this phase."""
        brain, uri, born = self.brain, track["uri"], self._born()
        rank = brain.ranks.get(uri)
        if self.rules.get("song_known") is not None and brain.unheard(track):
            return False
        if self.rules.get("guest_taste") is None or brain.party_hit(track):
            return True
        if genre == self.chosen and not self.rules.suits_guests(genre, born):
            return True  # the host wants this old genre
        if (self.rules.phase, uri) in brain.unfit:
            return False
        year = brain.year_of(track)
        if not born or not year or self.settings["decade"] or (rank or 0) >= (FAMOUS if self._eras() else EVERGREEN):
            return True
        return self._grew_up(year) * 3 >= len(born)

    def _eras(self) -> dict[str, float]:
        """Which share of the songs should come from which decade, empty if that does not matter."""
        rule = self.rules.get("era_mix")
        if rule is None or self.settings["decade"]:
            return {}
        fresh = 2 if self.rules.phase in EARLY_PHASES else 1
        weights = {"1960": 1, "1970": 2, "1980": 3, "1990": 3, "2000": 3, "2010": 3 * fresh, "2020": 3 * fresh}
        weights = {d: w for d, w in weights.items() if int(d) + 9 >= self._earliest()}
        born = self._born()
        # The youth is from 10 to 28, a decade counts by the years it shares with that time.
        own = {d: sum(max(min(b + 28, int(d) + 9) - max(b + 10, int(d)) + 1, 0) for b in born) for d in weights}
        if not any(own.values()):
            return {d: w / sum(weights.values()) for d, w in weights.items()}
        middle = sum(b + 19 for b in born) / len(born)
        parts = [(own, rule["own"] / 100)]
        rest = {d: w for d, w in weights.items() if own[d] < max(own.values()) / 2}
        sides = [{d: w for d, w in rest.items() if (int(d) + 5 > middle) == newer} for newer in (True, False)]
        sides = [side for side in sides if side]
        parts += [(side, (1 - rule["own"] / 100) / len(sides)) for side in sides]
        total = sum(share for _, share in parts)
        eras = {d: sum(part.get(d, 0) / sum(part.values()) * share for part, share in parts) / (total or 1) for d in weights}
        # Known songs of today suit every age, so they get their share even if nobody is that young, the latest at least half of it.
        least, now = rule.get("modern", 40) / 100, max(eras)
        fresh = {d: share for d, share in eras.items() if int(d) >= MODERN}
        if (short := least - sum(fresh.values())) > 0:
            older = sum(eras.values()) - sum(fresh.values())
            eras = {d: share + short / len(fresh) if d in fresh else share - share / older * short for d, share in eras.items()}
        if (short := least / 2 - eras[now]) > 0:
            others = sum(eras.values()) - eras[now]
            eras = {d: share + short if d == now else share - share / others * short for d, share in eras.items()}
        return eras

    def _heard(self) -> Counter:
        """How many of the last and the planned songs come from which decade."""
        planned = [t for t in self.wishes + self.ideas if t is not self.current]
        return Counter(d for t in (self.history + planned)[-LOOK_BACK:] if (d := self.brain.decade_of(t)))

    def _mix(self, genre: str, n: int) -> dict[str, int]:
        """From which decades the next songs of the genre should come, so that all get their share."""
        first, last = GENRE_ERAS.get(genre, (0, 9999))
        eras = {d: share for d, share in self._eras().items() if share and first <= int(d) <= last}
        if not eras:
            return {}
        heard, whole = self._heard(), sum(eras.values())
        total, mix = sum(heard[d] for d in eras) + n, Counter()
        for _ in range(n):
            mix[max(eras, key=lambda d: eras[d] / whole * total - heard[d] - mix[d])] += 1
        return dict(mix)

    def _pick_decade(self, genre: str) -> str:
        """A decade for the next block of the genre: one that came too short so far, "" if any will do."""
        if self.rules.get("one_decade") is None or self.settings["decade"]:
            return ""
        if sum(g == genre for g, _ in self.empty_eras) >= 2:
            return ""  # better any song of the genre than searching on and on
        eras = self._open_decades(genre)
        if self.rules.get("no_same_decade") is not None and (before := str(self._decade_before(genre))) in eras and len(eras) > 1:
            del eras[before]
        if steps := self._next_decades(list(eras), genre):
            eras = {d: eras[d] for d in steps}
        heard = self._heard()
        whole, total = sum(eras.values()), sum(heard[d] for d in eras) + 4
        return max(eras, key=lambda d: eras[d] / whole * total - heard[d], default="")

    def _open_decades(self, genre: str) -> dict[str, float]:
        """Decades a block of the genre may be from right now, with the share each should have."""
        first, last = GENRE_ERAS.get(genre, (0, 9999))
        first = max(first, self._earliest(genre) // 10 * 10)
        eras = {d: share for d, share in self._eras().items() if share} or dict.fromkeys([d for d in DECADES if d], 1.0)
        return {d: share for d, share in eras.items() if first <= int(d) <= last and (genre, d) not in self.empty_eras}

    def _decade_before(self, genre: str | None = None) -> int | None:
        """The main decade of the block before the next one of the genre, or of the last one planned."""
        blocks = [self.history[-self.count :]] if self.current and 0 < self.count <= len(self.history) else []
        for t in self.plan()[0] if genre is None or genre != self.forced else []:  # what the host chose comes next
            if t["pos"] == 1:
                if t["genre"] == genre:
                    break
                blocks.append([])
            if blocks:
                blocks[-1].append(t)
        return next((d for block in reversed(blocks) if (d := main_decade(block, self._decade))), None)

    def _repeats(self, genre: str, before: int | None) -> bool:
        """Whether a block of the genre could only be of the same decade as the one before."""
        if not before or self.rules.get("no_same_decade") is None or self.settings["decade"]:
            return False
        return set(self._open_decades(genre)) == {str(before)}

    def _next_decades(self, decades: list[str], genre: str | None = None) -> list[str]:
        """The one or two decades after that of the last block, or the oldest ones to start over, [] if the rules do not care."""
        if self.rules.get("genre_newer") is None or self.settings["decade"]:
            return []
        if not (before := self._decade_before(genre)):
            return []
        decades = sorted(decades)
        return ([d for d in decades if int(d) > before] or [d for d in decades if int(d) != before] or decades)[:2]

    def _lean(self, year: int | None) -> float:
        """More than 1 for songs of a decade that came too short, less for one that was on too often."""
        eras, heard = self._eras(), self._heard()
        if not eras or not year:
            return 1.0
        decade = str(year // 10 * 10)
        return min(max(1 + 3 * (eras.get(decade, 0) - heard[decade] / max(sum(heard.values()), 8)), 0.3), 1.6)

    def _era(self, genre: str) -> tuple[str, str]:
        """Decade and language for a block, "" if any will do. The host outranks the Auto-DJ."""
        decade, language = self.focus.get(genre, ("", ""))
        return self.settings["decade"] or decade, self.settings["language"] or language

    def _played(self) -> set[str]:
        played = {title_key(t["name"]) for t in self.history}
        return played | ({title_key(self.current["name"])} if self.current else set())

    async def wish(self, track: dict, guest: str | None = None) -> dict:
        """A guest's wish, or the host's if there is no guest."""
        who = self._guest(guest) if guest else {"name": "DJ", "last": 0}
        track = await self.best_version(track)

        def check() -> dict | None:
            """The song if it was wished before and the wish became a vote."""
            for t in self.wishes:
                if title_key(t["name"]) == title_key(track["name"]):
                    if song_key(t) != song_key(track):
                        raise UserError("“{song}” by {artist} is on the wish list already, vote for it", song=t["name"], artist=t["artists"])
                    voter = guest or "host"
                    self._did(guest, "downs", -(voter in t.get("downs", [])))
                    t["downs"] = [g for g in t.get("downs", []) if g != voter]
                    if voter in t["votes"]:
                        raise UserError("You have already voted for it")
                    t["votes"].append(voter)
                    self._did(guest, "ups")
                    return t
            if self.current and title_key(self.current["name"]) == title_key(track["name"]):
                raise UserError("This title is playing right now")
            repeat = self.rules.get("no_repeat")
            since = time.time() - (repeat["hours"] * 3600 if repeat else 0)
            if any(title_key(t["name"]) == title_key(track["name"]) for t in self.history if t["at"] > since):
                raise UserError("This title has already played today")
            if guest:
                limit = (self.rules.get("guest_max") or {"n": 1000})["n"]
                if sum(t["guest"] == guest for t in self.wishes) >= limit:
                    raise UserError("More than {n} open wishes are not possible, wait a moment", n=limit)
                wait = (self.rules.get("guest_wait") or {"minutes": 0})["minutes"]
                left = who["last"] + wait * 60 - time.time()
                if left > 0:
                    raise UserError("You can make your next wish in {n} min", n=int(left // 60) + 1)
            return None

        if guest and (reason := self.forbidden(track)):
            raise UserError(reason)
        genre = None
        if not (voted := check()):
            genre = (await self.brain.classify([track]))[0]
            if guest and (reason := await self.brain.objection(track, genre)):
                raise UserError(reason)
            voted = check()  # again, since others wished while the model was thinking
        if voted:
            self.save()
            return {"voted": True, "uri": voted["uri"]}
        entry = {k: v for k, v in track.items() if k not in ("why", "place", "pos", "of", "hint")} | {
            "genre": genre, "guest": guest, "by": who["name"], "votes": [guest or "host"],
            "at": time.time(),
        }  # fmt: skip
        self.wishes.append(entry)
        self.ideas = [t for t in self.ideas if title_key(t["name"]) != title_key(track["name"])]
        who["last"] = time.time()
        self._did(guest, "wishes")
        self._background(self._measure(entry))
        self.save()
        return {"uri": track["uri"], "name": track["name"], "genre": genre, "opens": self.rules.opens(genre)}

    async def propose(self, guest: str | None, genre: str, decade: str, language: str) -> list[dict]:
        """Well-known songs of a genre, decade or language for a guest who has none in mind, others every time until there are no more."""
        if genre and (genre not in GENRE_NAMES or genre in NOT_DANCED) or decade not in DECADES or language not in LANGUAGES:
            raise UserError("That is not one of the choices")
        if not (genre or decade or language):
            raise UserError("Choose at least a genre, decade or language")
        if genre and self.rules.blocked(genre):
            raise UserError("{genre} is blocked today", genre=T(GENRE_NAMES[genre]))
        era = decade, language
        pool = self.proposed.setdefault((genre, *era), Proposals())
        shown = self.shown.setdefault((guest, genre, *era), set())
        used = self._played() | {title_key(t["name"]) for t in self.wishes if guest in t["votes"]}
        # Without a genre those the guest dances to come first, then all others that may play now.
        fitting = [g for g in GENRE_NAMES if g not in NOT_DANCED and self.rules.allowed(g) and self.rules.suits_phase(g)]
        likes = self.guests.get(guest, {}).get("genres") or []
        first = [genre] if genre else [g for g in likes if g in fitting] or likes or fitting

        def known() -> list[dict]:
            """The best of all songs known so far, those of the first genres ahead."""
            songs = {}
            for t in pool.songs + self.ideas + self.spare + self.music.hits():
                key, kind = title_key(t["name"]), self.brain.genres.get(t["uri"], t.get("genre", "other"))
                mine = next((g for g in (first if genre else first + fitting) if close(kind, g)), None)
                if mine and key not in used | songs.keys() and self._welcome(t) and self._usable(t) and self._suits(t, mine, era):
                    songs[key] = dict(t) | {"genre": mine}
            best, seen, again = self._best_known(list(songs.values())), set(), {}
            for t in best:  # every artist once before anybody comes a second time
                again[t["uri"]] = bool(artist_names(t) & seen)
                seen |= artist_names(t)
            return sorted(best, key=lambda t: (t["genre"] not in first, again[t["uri"]]))

        def fresh() -> list[dict]:
            return [t for t in known() if title_key(t["name"]) not in shown]

        async def more():
            """Ask the model for songs that nobody has found yet. This takes a while, so they are for the next time."""
            before, avoid = len(known()), [f"{t['artists']} - {t['name']}" for t in known()[:60]]
            pool.pause = time.monotonic() + PROPOSED
            try:
                for g in random.sample(first, min(len(first), 2)):
                    ideas = await self.brain.suggest(g, self.history[-60:], None, avoid, False, *era)
                    pool.songs += await self._check(ideas, g, used | shown, patient=False, era=era, genres=None if genre else fitting)
                if len(known()) > before:
                    pool.pause = 0.0
            except EXPIRED as e:
                log.warning("Songs to choose from: %s", e or type(e).__name__)
                pool.pause = time.monotonic() + 30
            except Exception:
                log.exception("Songs to choose from")

        if len(fresh()) < PROPOSALS:
            async with pool.lock:
                try:
                    if pool.waiting is None:
                        pool.waiting = await self._from_playlists(genre, era)
                    for _ in range(2):
                        if pool.waiting and len(fresh()) < PROPOSALS:
                            part, pool.waiting = pool.waiting[:60], pool.waiting[60:]
                            pool.songs += await self._sorted_in(part, genre, era)
                    if len(fresh()) < PROPOSALS and time.monotonic() >= pool.pause and (not pool.asking or pool.asking.done()):
                        pool.asking = asyncio.create_task(more())
                    if not known() and pool.asking:
                        await asyncio.wait([pool.asking])
                except EXPIRED as e:
                    log.warning("Songs to choose from: %s", e or type(e).__name__)
                    if not known():
                        raise UserError("Nothing can be found right now, please try again in a minute") from e
        songs = fresh()
        top = songs[: PROPOSALS * 2]
        chosen = [top[i] for i in sorted(random.sample(range(len(top)), min(PROPOSALS, len(top))))]
        if len(chosen) < PROPOSALS:  # nearly all seen, so it starts over with some of the others
            shown.clear()
            others = [t for t in known() if t not in chosen]
            chosen += random.sample(others, min(PROPOSALS - len(chosen), len(others)))
        shown |= {title_key(t["name"]) for t in chosen}
        return chosen

    async def _from_playlists(self, genre: str, era: tuple[str, str]) -> list[dict]:
        """Songs of public playlists for a genre, decade and language, the most promising first."""
        decade, language = era
        local = self.brain.country in GERMAN_SPEAKING
        name = GENRE_NAMES[genre].split(" & ")[0] if genre else ""
        when = decade[2:] + ("er" if local else "s") if decade else ""
        sung = {"de": "Deutsch" if local else "German", "int": "International"}.get(language, "")
        queries = [" ".join(filter(None, words)) for words in ((when, name or "Party Hits", sung), (when, name or "Hits"), (name or "Party", sung))]
        songs = {}
        for t in await self.music.playlists(list(dict.fromkeys(queries)), name, decade[2:]):
            if self._welcome(t) and self._usable(t):
                songs.setdefault(title_key(t["name"]), t)
        # A later year may be that of a compilation, an earlier one is right.
        years = {k: int(t["year"]) if (t.get("year") or "").isdigit() else 9999 for k, t in songs.items()}
        first = int(decade or 0)
        good = sorted((k for k in songs if years[k] >= first), key=lambda k: bool(decade) and years[k] >= first + 10)
        return [dict(songs[k]) for k in good]

    async def _sorted_in(self, found: list[dict], genre: str, era: tuple[str, str]) -> list[dict]:
        """Those of the songs that really belong to the genre, decade and language."""
        kinds = await asyncio.gather(*(self.brain.classify(found[i : i + 20]) for i in range(0, len(found), 20)))
        found = [t | {"genre": g} for t, g in zip(found, itertools.chain(*kinds), strict=True)]
        return [t for t in found if (not genre or close(t["genre"], genre)) and self._suits(t, genre, era)]

    def _idea_fame(self, idea: dict) -> float:
        year = idea.get("year")
        fame = self.brain.fame({"uri": "", "artists": str(idea.get("artist")), "name": str(idea.get("title"))})
        return (fame + 0.05) * self._lean(year if type(year) is int else None)

    async def _measure(self, track: dict):
        await self.brain.add_tempo([track])
        self.save()

    def _background(self, job):
        task = asyncio.create_task(job)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    def vote(self, uri: str, guest: str, way: int | None = None):
        """Vote for (1) or against (-1) any song to come, or take the vote back (0).

        Without a way a vote for the song is given or taken back. A suggestion of the Auto-DJ that
        somebody votes for becomes a wish, one that too many vote against is replaced."""
        self._guest(guest)
        track = next((t for t in self.wishes + self.ideas + self.spare if t["uri"] == uri), None)
        if not track:
            raise UserError("This song is no longer waiting")
        if track.get("guest") == guest:
            raise UserError("That is your own wish")
        if way is None:
            way = 0 if guest in (track.get("votes") or []) else 1
        ups = [g for g in track.get("votes") or [] if g != guest] + [guest] * (way == 1)
        downs = [g for g in track.get("downs") or [] if g != guest] + [guest] * (way == -1)
        wished = votes(track) > 0
        self._did(guest, "ups", (way == 1) - (guest in (track.get("votes") or [])))
        self._did(guest, "downs", (way == -1) - (guest in (track.get("downs") or [])))
        track["votes"], track["downs"] = ups, downs
        if ups and not wished:
            self.ideas = [t for t in self.ideas if t is not track]
            self.spare = [t for t in self.spare if t is not track]
            track |= {"guest": None, "by": "", "at": time.time()}
            self.wishes.append(track)
        elif wished and not ups:
            self.wishes = [t for t in self.wishes if t is not track]
            self.ideas.insert(0, track)
        limit = self.rules.get("vote_out")
        if limit and not ups and len(downs) >= limit["n"] and uri not in self._arranged():
            self.disliked.add(title_key(track["name"]))
            self.ideas = [t for t in self.ideas if t is not track]
            self.spare = [t for t in self.spare if t is not track]
        self.save()

    def remove(self, uri: str, guest: str | None = None):
        """Withdraw a wish. The host may remove any song that is planned."""
        rest = self.rest_of_block()
        if guest:
            self._did(guest, "wishes", -sum(t["uri"] == uri and t["guest"] == guest for t in self.wishes))
        self.wishes = [t for t in self.wishes if t["uri"] != uri or (guest and t["guest"] != guest)]
        if not guest:
            if self.goal and any(t["uri"] == uri for t in rest):
                self.goal -= 1  # else another song would take its place
            self.ideas = [t for t in self.ideas if t["uri"] != uri]
        self.save()

    def _native(self, track: dict) -> bool:
        """Whether the song is sung in the language of the country."""
        code = self.brain.languages.get(track["uri"], "")
        return code == "de" if self.brain.country in GERMAN_SPEAKING else code not in ("", "en", "none")

    def _on_stage(self) -> set[str]:
        """Artists of the running block so far."""
        return set().union(*map(artist_names, self.history[-self.count :])) if self.count and self.current else set()

    def rest_of_block(self) -> list[dict]:
        """The songs planned for the running block."""
        rest = []
        for t in self.plan()[0] if self.current else []:
            if t["pos"] == 1:
                break
            rest.append(t)
        return rest

    def _arranged(self) -> set[str]:
        """Songs the host put in order."""
        return {*self.order, *(uri for uris, moved in self.later if moved for uri in uris)}

    def reorder(self, uris):
        """Host: play the rest of the running block, or a later block, in this order.

        The plan may have changed while the host was dragging: songs that are gone are left out, new ones follow."""
        rest = [t["uri"] for t in self.rest_of_block()]
        blocks: list[tuple[str | None, list[str]]] = [(None, rest)]
        for t in self.plan()[0][len(rest) :]:
            if t["pos"] == 1:
                blocks.append((t["genre"], []))
            blocks[-1][1].append(t["uri"])
        planned = {uri for _, block in blocks for uri in block}
        wanted = [uri for uri in uris if isinstance(uri, str) and uri in planned] if isinstance(uris, list) else []
        at = next((i for i, (_, block) in enumerate(blocks) if wanted and set(wanted) <= set(block)), None)
        if at is None:
            raise UserError("The plan has just changed, please drag again")
        uris = list(dict.fromkeys(wanted + blocks[at][1]))
        if at == 0:
            self.order = uris
            return
        # Earlier blocks of the genre keep their songs, else they would take those arranged here.
        mine, by_host, later = blocks[at][0], self._arranged(), []
        for i, (genre, block) in enumerate(blocks[1:], 1):
            if i == at:
                later.append((uris, True))
            elif by_host & set(block) or i < at and genre == mine:
                later.append((block, bool(by_host & set(block))))
        self.later = later

    # --- the plan

    def plan(self) -> tuple[list[dict], list[Need]]:
        rules, now = self.rules, self.current
        genre = now["genre"] if now else (self.history[-1]["genre"] if self.history else None)

        def allowed(g: str) -> bool:
            return rules.allowed(g) or g == self.chosen or self.goal and g == genre  # the host may ignore time and phase

        def distinct(tracks: list[dict], used: set[str]) -> list[dict]:
            """Every title only once, no matter which version or artist."""
            first = {}
            for t in tracks:
                first.setdefault(title_key(t["name"]), t)
            return [t for key, t in first.items() if key not in used]

        wishes = distinct(sorted(self.wishes, key=rank), set())
        taken = self._played() | {title_key(t["name"]) for t in wishes}

        return make_plan(
            Situation(
                rules=rules,
                genre=genre,
                count=self.count,
                goal=self.goal,
                bpm=now.get("bpm") if now else None,
                wishes=[t for t in wishes if allowed(t["genre"]) and not self._left_out(t)],
                ideas=[
                    t for t in distinct(self.ideas, taken)
                    if allowed(t["genre"]) and not self._left_out(t) and self._suits(t, t["genre"], bridge=True) and not self.forbidden(t)
                ],
                over=bool(genre)
                and not allowed(genre)
                and (rules.off_phase(genre) or self.count >= rules.least),
                forced=self.forced,
                chosen=genre is not None and genre == self.chosen,
                auto=self.auto if self.auto and rules.allowed(self.auto[0]) else None,
                autodj=self.settings["autodj"],
                cramped=self.cramped,
                played=[t["genre"] for t in self.history],
                dancers=self.dancers(),
                heard=Counter(t["guest"] for t in self.history if t.get("guest")),
                artists=self._on_stage(),
                current=now or (self.history[-1] if self.history else None),
                native=self._native,
                decade=self._decade,
                near=self._near,
                heard_block=self.history[-self.count :] if now and self.count else [],
                era=self._home(self.history[-self.count]) if now and 0 < self.count <= len(self.history) else None,
                wanted=int(self.settings["decade"]) if self.settings["decade"] else None,
                decades={g: int(d) for g, (d, _) in self.focus.items() if d},
                scarce=set(self.scarce),
                order=self.order,
                later=self.later,
                fame=self._appeal,
            )
        )

    def _ahead(self) -> list[dict]:
        """The plan, or the song that bridges the time until there is one."""
        plan = self.plan()[0]
        return plan or [t for t in [self._stopgap()] if t]

    def _next(self) -> dict | None:
        return next(iter(self._ahead()), None)

    def _stopgap(self) -> dict | None:
        """A song for when the plan is empty, because the music must never stop.

        It starts a block of its genre, which the Auto-DJ then fills up as usual."""
        now, rules = self.current or {}, self.rules
        played = self._played()
        stock = [t for t in self.wishes + self.ideas + self.spare if not self.forbidden(t) or votes(t)]
        fresh = [t for t in stock if votes(t) or title_key(t["name"]) not in played]
        fresh = [t for t in fresh if not self._left_out(t)] or fresh
        fits_now = [t for t in fresh if rules.allowed(t["genre"])]
        in_phase = [t for t in fits_now if not rules.phase or rules.suits_phase(t["genre"])]
        later = [t for t in fresh if not rules.blocked(t["genre"]) and not rules.opens(t["genre"])]
        later = [t for t in later if not rules.too_hard(t["genre"])] or ([] if self.history else later)  # rather repeat a song
        in_decade = [t for t in in_phase if self._suits(t)]
        native = bool(now) and self._native(now)
        levels = (in_decade, in_phase, fits_now, later)
        genre = now.get("genre")
        suited = [
            [t for t in songs if t["genre"] != genre and rules.suits_crowd(genre, t["genre"], native)] for songs in levels
        ]
        for songs in (*suited, *levels):
            other = [t for t in songs if t["genre"] != now.get("genre")]
            if songs := other or songs:
                genres = list(dict.fromkeys(t["genre"] for t in songs))
                heard = [t["genre"] for t in self.history]
                tests = genre_tests(rules, now.get("genre"), self.wishes, heard, self.dancers())
                best, _ = choose(genres, [(k, f) for k, f in tests if f])
                some = by_tempo(self._best_known([t for t in songs if t["genre"] == best[0]])[:4])
                # The block can only become more modern from here on.
                track = min(some, key=lambda t: self._decade(t) or 9999) if rules.modern else some[0]
                why = T("{genre} fills the gap so that it never gets quiet. The Auto-DJ keeps filling up the block", genre=T(GENRE_NAMES[best[0]]))
                return track | {"pos": 1, "of": 1, "why": [why], "place": [], "opening": why}
        # Nothing new at all, for example without internet access for suggestions.
        old = [t for t in self.history if t["uri"] != now.get("uri") and not self.forbidden(t)]
        if not old:
            return None
        return old[0] | {"pos": 1, "of": 1, "why": [T("Repeated because no new song is available right now and it should never get quiet")], "place": []}

    def _best_known(self, tracks: list[dict]) -> list[dict]:
        """Well-known songs first if the rules ask for it."""
        if self.rules.get("song_known") is None:
            return tracks
        return sorted(tracks, key=lambda t: -self._appeal(t))

    def _appeal(self, track: dict) -> float:
        """Popularity, with songs of decades that came too short or from the youth of the guests ahead of others."""
        fame, born, year = self.brain.fame(track), self._born(), self.brain.year_of(track)
        if self._eras():
            return fame * self._lean(year)
        if not born or not year or self.rules.get("guest_taste") is None:
            return fame
        return fame * (0.7 + 0.3 * sum(b + 10 <= year <= b + 28 for b in born) / len(born))

    # --- playback

    def elapsed(self) -> float:
        seconds, at, running = self.position
        return seconds + (time.monotonic() - at if running else 0)

    def _length(self, track: dict) -> float:
        return track["duration_ms"] / 1000 if self.music.full else 30.0

    async def _tell(self, **message) -> bool:
        if self.player is None or self.player.closed:
            return False
        with contextlib.suppress(ClientError, OSError):
            await self.player.send_json(message)
            return True
        return False

    async def _play(self, track: dict, at: float = 0.0):
        self.serial += 1
        self.sound_at = time.monotonic()
        self.position, self.duration = (at, time.monotonic(), False), self._length(track)
        song = {k: track.get(k) for k in ("uri", "name", "artists", "preview")}
        await self._tell(cmd="play", serial=self.serial, song=song, at=at, volume=self.settings["volume"])

    async def _start(self, track: dict):
        """Make the song the current one and remember it."""
        self._note_end()
        same = self.current and self.current["genre"] == track["genre"] and track.get("pos", 1) > 1
        self.count = self.count + 1 if same else 1
        if not same:
            self.goal = 0
            self.skipped = {g: s | {"left": s["left"] - 1} for g, s in self.skipped.items() if s["left"] > 1 and g != track["genre"]}
        ahead = next((g for g in self.later if track["uri"] in g[0]), None)
        if ahead:
            self.later.remove(ahead)
        if not same:
            self.order = ahead[0] if ahead and ahead[1] else []
        self.order = [uri for uri in self.order if uri != track["uri"]]
        if self.current and self.current["genre"] != track["genre"]:
            self.focus.pop(self.current["genre"], None)  # that block is over
            self.empty_eras.clear()
            self.given_up.clear()
        opening, after = track.get("opening"), track.get("after")
        if same and not opening:
            opening, after = self.current.get("opening"), self.current.get("after")
        self.current = track | {"started": time.time(), "opening": opening or "", "after": after}
        title = title_key(track["name"])
        self.wishes = [t for t in self.wishes if title_key(t["name"]) != title]
        self.ideas = [t for t in self.ideas if title_key(t["name"]) != title]
        # More of the stock in this genre lets the block go on at once.
        rest = [t for t in self.spare if t["uri"] != track["uri"]]
        if not any(t["genre"] == track["genre"] for t in self.ideas):
            played = self._played() | {title_key(track["name"])}
            more = [t for t in rest if t["genre"] == track["genre"] and title_key(t["name"]) not in played]
            self.ideas += [t for t in more if self._suits(t, t["genre"])]
        self.spare = [t for t in rest if t not in self.ideas]
        if track["genre"] == self.forced:
            self.forced = None
        elif not self.forced:
            if track["genre"] != self.chosen or track.get("pos") == 1:
                self.chosen = None
        if self.auto and (
            track["genre"] == self.auto[0]
            or not self.rules.suits_crowd(track["genre"], self.auto[0], self._native(track))
        ):
            self.auto = None
        self.history = [*self.history, track | {"at": time.time()}][-500:]
        self.paused = False
        self.save()
        self._note_start()
        await self._play(self.current)

    def _note_start(self):
        """For the diary: the song, everything that led to it and for whom it was chosen."""
        t = self.current
        journal.write(
            "song", song=journal.song(t) | {"decade": self.brain.decade_of(t), "popularity": round(self.brain.fame(t), 2), "mood": self.brain.moods.get(t["uri"])},
            place=f"{t.get('pos', self.count)} of {t.get('of', '?')}", why=[*(t.get("why") or []), *(t.get("place") or [])], why_genre=t.get("opening") or None,
            wished_by=self.tag(t["guest"]) if t.get("guest") else None, votes=[self.tag(g) for g in t.get("votes") or []],
            downs=[self.tag(g) for g in t.get("downs") or []], phase=PHASES[self.rules.phase][0] or None, guests=len(self.guests),
            here=sum(time.monotonic() - at < 60 for at in self.seen.values()), next=[f"{n['genre']}: {n['name']}" for n in self.plan()[0][:6]],
        )  # fmt: skip

    def _note_end(self):
        """For the diary: how much of the song before was heard."""
        if self.current:
            heard, whole = self.elapsed(), self.duration
            ended = "played to the end" if heard >= whole - 15 else "cut short"
            journal.write("song over", song=journal.song(self.current), seconds=round(heard), of=round(whole), how=ended)

    async def next(self):
        if track := self._next():
            await self._start(track)
        else:
            self._note_end()
            self.count = 0
            self.current = None
            self.position, self.duration = (0.0, time.monotonic(), False), 0.0
            self.save()
            await self._tell(cmd="stop")

    def _need_player(self):
        if self.player is None or self.player.closed:
            raise UserError("Please press “Play music here” on the big screen first")

    async def skip(self):
        """Go on. The current song keeps playing while the genre just chosen is being searched."""
        self._need_player()
        until, serial = time.monotonic() + SKIP_PATIENCE, self.serial
        while time.monotonic() < until and (self.settings["autodj"] or self.chosen or self.goal):
            plan, _ = self.plan()
            if plan and self.forced in (None, plan[0]["genre"]):
                break
            if not self._searching():
                break  # waiting would not help
            await asyncio.sleep(0.3)
            if self.serial != serial:
                return  # the song ended meanwhile
        if not self._next():
            raise UserError("There is no next song yet")
        await self.next()

    def _searching(self) -> bool:
        if self.thinking and not self.thinking.done():
            return True
        now = time.monotonic()
        return any(self.resting.get((n.genre, n.floor, n.since, n.decade), 0) < now for n in self.plan()[1])

    async def play_now(self, track: dict):
        self._need_player()
        track = await self.best_version(track)
        genre = (await self.brain.classify([track]))[0]
        track = dict(next((t for t in self.wishes if t["uri"] == track["uri"]), track)) | {"genre": genre}
        await self.brain.add_tempo([track])
        same = self.current and self.current["genre"] == genre and self.count < max(self.rules.most, self.goal)
        pos = self.count + 1 if same else 1
        why = [T("The DJ started this song at once")]
        await self._start(track | {"pos": pos, "of": max(pos, min(self.rules.most, 4)), "why": why, "place": []})

    async def jump(self, uri: str):
        """Host: go straight to the block that this song is in. Wishes before it are not lost, they are planned anew."""
        self._need_player()
        if self.current and self.current["uri"] == uri:
            return  # it has just begun
        first = None
        for t in self._ahead():
            if t["pos"] == 1:
                first = t
            if t["uri"] == uri:
                break
        else:
            first = None
        if not first:
            raise UserError("The plan has just changed, please try again")
        if self.forced != first["genre"]:  # else the choice still counts, the rest of the block may depend on it
            self.forced = None  # the host has changed their mind
        opening = T("The DJ jumped straight to {genre}", genre=T(GENRE_NAMES[first["genre"]]))
        await self._start(first | {"opening": opening, "after": self.current and self.current["genre"], "why": [opening, *first["why"][1:]]})

    def skip_block(self, uri: str):
        """Host: leave out the block with this song. Its genre pauses for the next blocks, wishes for it wait."""
        rest = [t["uri"] for t in self.rest_of_block()]
        track = next((t for t in self._ahead()[len(rest) :] if t["uri"] == uri), None)
        if not track:
            raise UserError("The plan has just changed, please try again")
        genre = track["genre"]
        self.skipped[genre] = {"left": SKIP_BLOCKS, "keep": set(rest)}
        if self.forced == genre:
            self.forced = None
        if self.chosen == genre and not (self.current and self.current["genre"] == genre):
            self.chosen = None
        if self.auto and self.auto[0] == genre:
            self.auto = None
        self._hurry()
        return word(GENRE_NAMES[genre])

    def _left_out(self, track: dict) -> bool:
        """Whether the host skipped this genre. What is left of the running block still plays."""
        skip = self.skipped.get(track["genre"])
        return bool(skip) and track["uri"] not in skip["keep"]

    async def pause(self, paused: bool):
        self._need_player()
        if paused:
            self.position = (self.elapsed(), time.monotonic(), False)
        self.paused, self.failures, self.error = paused, 0, ""
        self.save()
        if self.current:
            await self._tell(cmd="pause" if paused else "resume")

    def change_genre(self, genre: str):
        """Host: the next song starts a block of this genre. "" leaves the choice to the Auto-DJ."""
        if not genre:
            self.forced = self.chosen = None
            self._hurry()
            return
        if self.current and self.current["genre"] == genre:
            raise UserError("{genre} is playing already", genre=T(GENRE_NAMES[genre]))
        self.skipped.pop(genre, None)
        self.goal, self.eased, self.notice = 0, None, ("", 0.0)
        self.forced = self.chosen = genre
        self.focus.pop(genre, None)
        self._hurry()

    def message(self) -> dict | str:
        """What went wrong, for the host."""
        text, until = self.notice
        return self.error or (text if time.monotonic() < until else "")

    def extend(self):
        """Host: one more song in the running block than planned, the Auto-DJ looks for it."""
        self._need_player()
        if not self.current:
            raise UserError("Nothing is playing")
        self.forced = None  # the host has changed their mind
        missing = sum(n.songs for n in self.plan()[1] if n.running)  # still being looked for
        self.goal = self.count + len(self.rest_of_block()) + missing + 1
        self._hurry()
        self.save()

    def _hurry(self):
        """Drop the running search, something else is more urgent now."""
        self.resting.clear()
        if self.thinking:
            self.thinking.cancel()

    # --- messages of the player

    async def connect(self, ws):
        old, self.player = self.player, ws
        if old is not None and not old.closed:
            await old.send_json({"cmd": "replaced"})
            await old.close()
        self.failures, self.error = 0, ""
        self.sound_at = time.monotonic()
        if self.current:
            await self._play(self.current, self.elapsed())
            if self.paused:
                await self._tell(cmd="pause")

    def disconnect(self, ws):
        if self.player is ws:
            self.player = None
            self.position = (self.elapsed(), time.monotonic(), False)
            self.save()

    async def report(self, msg: dict):
        kind = msg.get("type")
        if kind == "saved" and self.saved and not self.saved.done():
            self.saved.set_result(str(msg.get("error") or ""))
        if msg.get("serial") != self.serial or not self.current:
            return
        if kind == "state":
            position, duration = msg.get("position"), msg.get("duration")
            if isinstance(position, int | float) and isinstance(duration, int | float):
                self.position = (float(position), time.monotonic(), msg.get("playing") is True)
                self.duration = float(duration) or self.duration
                if msg.get("playing") is True:
                    self.sound_at = time.monotonic()
                if self.duration - position < PREPARE and self.duration > 2 * PREPARE and self.prepared != self.serial:
                    self.prepared = self.serial
                    if track := self._next():  # only loaded, votes until then may still change it
                        song = {k: track.get(k) for k in ("uri", "name", "artists", "preview")}
                        await self._tell(cmd="prepare", song=song)
                if msg.get("playing") and position > 5:
                    self.failures, self.stalls, self.error = 0, 0, ""
        elif kind == "ended":
            await self.next()
        elif kind == "failed":
            self.failures += 1
            self.error = T("“{song}” cannot be played: {error}", song=self.current["name"], error=str(msg.get("error"))[:200])
            log.warning(tell(self.error))
            if self.failures < MOST_FAILURES:
                await self.next()
            else:  # probably the connection or the sign-in, keep trying
                self.retry_at = time.monotonic() + RETRY

    async def save_playlist(self) -> int:
        """Save the songs of the evening to the host's Apple Music library."""
        if not self.music.full:
            raise UserError("This needs an Apple key (README.md)")
        self._need_player()
        if not self.history:
            raise UserError("No song has played yet")
        ids = [t["uri"].removeprefix("apple:") for t in self.history]
        self.saved = asyncio.get_running_loop().create_future()
        name = f"Party {time.strftime(word('%Y-%m-%d'))}"
        await self._tell(cmd="save", name=name, ids=list(dict.fromkeys(ids)))
        if error := await asyncio.wait_for(self.saved, 20):
            raise UserError("Apple Music: {error}", error=error[:200])
        return len(set(ids))

    # --- Auto-DJ

    async def _learn(self):
        """What is known about the restored songs, so that the host page can explain them."""
        songs = self.wishes + ([self.current] if self.current else [])
        with contextlib.suppress(*EXPIRED):
            if songs:
                await self.brain.classify(songs)
                await self.brain.add_tempo([dict(t) for t in songs])

    async def run(self):
        self._background(self._learn())
        # Tempos of songs kept from before the restart may have been estimates.
        self._background(self.brain.add_tempo([*self.wishes, *([self.current] if self.current else [])]))
        while True:
            await asyncio.sleep(TICK)
            if not self.counting or self.counting.done():
                self.counting = asyncio.create_task(self._count_hits())
            if not self.regarding or self.regarding.done():
                self.regarding = asyncio.create_task(self._regard_guests())
            try:
                await self.tick()
                self.news()
            except EXPIRED as e:
                log.warning("%s", e or type(e).__name__)
            except Exception:
                log.exception("Unexpected error")  # the party goes on

    async def _count_hits(self):
        try:
            await self.brain.hits.refresh(self.brain.country)
        except Exception:
            log.exception("Party playlists")

    async def _regard_guests(self):
        """New guests change what suits the party, also for songs and genres planned already."""
        try:
            changed = await self.brain.regard_guests(self.ideas + self.spare)
        except Exception:
            log.exception("Age of the guests")
            return
        if changed:
            log.info("The mix of ages has changed, %d songs checked again", len(self.ideas + self.spare))
            self.barren.clear()
            self.resting.clear()
        if self.auto and not self.rules.suits_guests(self.auto[0], self._born(), {*self.liked(), *self.dancers()}):
            self.auto = None  # choose another genre

    async def tick(self):
        online = self.player is not None and not self.player.closed
        now = time.monotonic()
        if online and not self.paused:
            silent = now - self.sound_at
            if not self.current:
                if self.plan()[0] or silent > START_PATIENCE and self._stopgap():
                    await self.next()
            elif self.retry_at:
                if now > self.retry_at:
                    self.retry_at = 0.0
                    await self.next()
            elif silent > STALLED:
                self.stalls += 1
                if self.stalls == 1:
                    log.warning("No sound for %.0f s, going on with the next song", silent)
                    await self.next()
                else:  # not the fault of the song, so do not use up one after the other
                    log.warning("No sound for %.0f s, trying the same song again", silent)
                    await self._play(self.current, self.elapsed())
                    self.error = T("There is no sound from the big screen. Reload it and press “Play music here”.")
        ready = [t for t in self.spare if title_key(t["name"]) not in self._played() and self._suits(t)]
        if online and len(ready) < STOCK and now > self.stock_at and (not self.stocking or self.stocking.done()):
            self.stocking = asyncio.create_task(self._fill_stock())
        idle = self.thinking is None or self.thinking.done()
        if idle and (self.settings["autodj"] and online or self.chosen or self.goal):
            _, needs = self.plan()
            for need in needs:
                if self.resting.get((need.genre, need.floor, need.since, need.decade), 0) < now:
                    self.thinking = asyncio.create_task(self._think(need))
                    break

    async def _fill_stock(self):
        """Keep songs of several genres ready that follow the rules, also without the Auto-DJ."""
        self.stock_at = time.monotonic() + 60
        try:
            planned = {title_key(t["name"]) for t in self.wishes + self.ideas + self.spare} | self._played() | self.disliked
            known, chosen = self.music.hits(), []
            stock = [t for t in self.spare if self._suits(t)]
            # Songs of another decade or language are better than silence, but only if nothing else is left.
            for songs, strict in ((known, True), (None, True), (known, False)):
                if not strict and (chosen or self.spare):
                    break
                if songs is None:
                    songs = await self.music.charts(self.brain.country)
                songs = [t for t in songs if self._welcome(t) and self._usable(t)]
                for i in range(0, min(len(songs), 100), 20):
                    part = songs[i : i + 20]
                    genres = dict(zip((t["uri"] for t in part), await self.brain.classify(part), strict=True))
                    for t in self._best_known(part):
                        genre = genres[t["uri"]]
                        many = sum(c["genre"] == genre for c in chosen + stock) >= 4
                        if genre == "other" or genre in NICHE or many or title_key(t["name"]) in planned:
                            continue
                        if strict and not self._suits(t) or self._unwanted_cover(t, genre):
                            continue
                        planned.add(title_key(t["name"]))
                        chosen.append(dict(t) | {"genre": genre, "hint": ""})
                    if len(chosen) >= STOCK * 2:
                        break
                if len(chosen) >= STOCK * 2:
                    break
            await self.brain.add_tempo(chosen)
            await asyncio.gather(*(self.brain.vet(chosen[i : i + 12]) for i in range(0, len(chosen), 12)))
            suited = [t for t in chosen if self._suits(t)]
            self.spare += suited or chosen
            log.info("Stock: %d songs", len(self.spare))
        except EXPIRED as e:
            log.warning("Stock: %s", e or type(e).__name__)
        except Exception:
            log.exception("Stock")

    def _progress(self) -> str:
        if not self.history:
            return "The party is just starting, no song has been played yet."
        ago = (time.time() - self.history[0]["at"]) / 60
        return f"The music began {ago:.0f} minutes ago, {len(self.history)} songs have been played."

    async def _think(self, need: Need):
        self.brain.progress = self._progress()
        found: list | bool = []
        try:
            if need.genre is None:
                found = await self._choose_genre(need.after, need.native)
            else:
                began = time.monotonic()
                found = await self._find(need)
                log.info("%s, found: %d in %.0f s", need, len(found), time.monotonic() - began)
                decade = self._era(need.genre)[0]
                rest = [t for t in self.ideas + self.wishes if t["genre"] == need.genre]
                bound = self.rules.get("one_decade") is not None and (need.decade or sum(self.brain.decade_of(t) == decade or bool(decade) and self._near(t, int(decade)) for t in rest) >= ENOUGH_OF_ERA)
                if not found and not bound and any(focus := self.focus.pop(need.genre, ("", ""))):
                    if focus[1] and focus[0] and not self.settings["language"]:
                        self.focus[need.genre] = focus[0], ""  # rather the decade than the language
                        return
                    self.empty_eras.add((need.genre, focus[0]))
                    ahead = self.auto and need.genre == self.auto[0] and self.rest_of_block()  # there is time for a second thought
                    if ahead and len(self.given_up) < 3 and need.genre not in self.given_up and self._repeats(need.genre, self._decade_before(need.genre)):
                        self.given_up.add(need.genre)
                        self.auto = None  # another genre is better than the same decade again
                    return  # next time another decade, or a mix of all
                if not found and bound and not self.settings["decade"] and (era := need.decade or int(decade or 0)):
                    known = (need.genre, era) in self.scarce
                    self.scarce.add((need.genre, era))
                    self.empty_eras.add((need.genre, str(era)))
                    if self.focus.pop(need.genre, None) and not known:  # else the same search would go on without a break
                        return  # look for other decades at once
                if not found and need.genre == self.chosen != self.eased and self._party_only(need.genre):
                    self.eased = need.genre  # the host insists on it, so songs from no party playlist are fine as well
                    return
                some = any(t["genre"] == need.genre for t in self.ideas + self.wishes)  # a short block is better than none
                if not found and not some and self.auto and need.genre == self.auto[0]:
                    self.auto = None  # try another genre
                    self.barren.add(need.genre)
                if not found and not some and need.genre == self.forced:
                    self.forced = self.chosen = None
                    decade, language = self.settings["decade"], self.settings["language"]
                    wanted = [GENRE_NAMES[need.genre], decade and DECADES[decade], language and LANGUAGES[language][0]]
                    text = T("No songs found for {wanted}", wanted=join([T(w) for w in wanted if w]))
                    self.notice = text, time.monotonic() + NOTICE
        except EXPIRED as e:
            log.warning("Auto-DJ: %s", e or type(e).__name__)
        except Exception:
            log.exception("Auto-DJ")
        if not found:
            self.resting[need.genre, need.floor, need.since, need.decade] = time.monotonic() + IDEAS_PAUSE

    def liked(self) -> dict[str, int]:
        """Votes of the guests by genre, over the whole evening."""
        total = Counter()
        for t in self.history + self.wishes:
            total[t["genre"]] += score(t)
        return {g: n for g, n in total.most_common() if n > 0}

    def dancers(self) -> Counter:
        """How many guests said they surely dance to a genre."""
        return Counter(g for guest in self.guests.values() for g in guest.get("genres", []))

    async def _choose_genre(self, after: str | None, native: bool = False) -> bool:
        """Without wishes the same rules narrow down the genres, the model picks from the rest."""
        liked, played = self.liked(), [t["genre"] for t in self.history + self.plan()[0]]
        dancers = self.dancers()
        options, late = self.rules.auto_genres(after, played, {*liked, *dancers}, native, self._born())
        # Genres that hardly have songs in the language the host chose.
        language = self.settings["language"] if self.brain.country in GERMAN_SPEAKING else ""
        wrong = {"de": {"latin"}, "": set()}.get(language, {"schlager", "ballermann", "folk", "ndw"})
        options = [g for g in options if g not in wrong] or options
        options = [g for g in options if g not in self.barren] or options
        last = self._decade_before()
        options = [g for g in options if g not in self.given_up and not self._repeats(g, last)] or options
        options = [g for g in options if g not in self.skipped] or options
        self.barren.clear()
        # Wishes that do not suit those who dance now: lead over to them.
        waiting = {t["genre"] for t in self.wishes if self.rules.allowed(t["genre"]) and t["genre"] != after}
        waiting = {g for g in waiting if not self.rules.suits_crowd(after, g, native)}

        def leads(genre: str) -> list[str]:
            """The waiting genres that may follow this one."""
            return [g for g in waiting if genre not in CALM and self.rules.suits_crowd(genre, g, native=True)]

        options = [g for g in options if leads(g)] or options
        eras = [d for d, share in self._eras().items() if share] or [d for d in DECADES if d]
        steps = self._next_decades(eras)
        before = int(steps[0]) - 1 if steps else None  # the genre needs songs from then on
        # Whether anyone dances is enough here, else the same few genres would always win.
        anyone = Counter(dict.fromkeys(dancers, 1))
        tests, rule = genre_tests(self.rules, after, self.wishes, played, anyone, before, self._decade), None
        kinds = [k for k, _ in tests]
        if late:  # alternate instead of asking for the most suitable one every time
            tests = [t for t in tests if t[0] not in ("genre_mood", "genre_rest")]
            tests += genre_tests(Rules([{"kind": "genre_rest"}]), after, [], played, anyone)
            kinds = []
        at = kinds.index("genre_mood") if "genre_mood" in kinds else len(tests)
        options, rule = choose(options, tests[:at])
        if at < len(tests) and len(options) > 1:
            short = [d for d in self._eras() if self._lean(int(d)) > 1.2]
            if answer := await self.brain.next_genre(options, self.history[-30:], liked, dancers, short, steps):
                genre, reason, *focus = answer
                born = self._born()
                if focus[0] and born and self.rules.get("guest_taste") is not None and self._grew_up(int(focus[0]) + 9) * 3 < len(born):
                    focus[0] = focus[0] if self._eras() else ""  # before the time of these guests
                if focus[0] and int(focus[0]) + 9 < self._earliest(genre):
                    focus[0] = ""  # too old for this phase
                if focus[0] and self._lean(int(focus[0])) < 1:
                    focus[0] = ""  # was on often enough, a mix is better
                if focus[0] not in (steps or DECADES):
                    focus[0] = ""
                focus[0] = focus[0] or self._pick_decade(genre)
                self.focus[genre] = tuple(focus)
                focus = [T(name) for name in (DECADES[focus[0]], LANGUAGES[focus[1]][0]) if name != DECADES[""]]
                reason = reason and T("Auto-DJ: {reason}", reason=reason)
                self._bridge(genre, sentences(reason, focus and T("Focus on {focus}", focus=join(focus))), leads(genre), played)
                return True
        options, later = choose(options, tests[at + 1 :])
        rule = later or rule
        # What the guests like breaks a tie.
        best = max(options, key=lambda g: liked.get(g, 0) + dancers[g], default=None)
        if best:
            if late:
                rule = "late"
            self.focus[best] = self._pick_decade(best), ""
            self._bridge(best, T("Decided by the rule “{rule}”", rule=title(rule)) if rule else "", leads(best), played)
        return best is not None

    def _bridge(self, genre: str, reason: dict | str, targets: list[str], played: list[str]):
        """Plan the genre as the next one, as a transition if guests wait for one that does not fit yet."""
        if targets:
            reason = sentences(T("Leads over to {genre}, which guests wish for", genre=T(GENRE_NAMES[targets[0]])), reason)
            if genre == "pop" and targets[0] in HOMELY and self.brain.country in GERMAN_SPEAKING:
                self.focus[genre] = self.focus.get(genre, ("", ""))[0], "de"
        self.auto = genre, reason
        self.cramped = genre in self.rules.recent(played)
        journal.write("genre planned", genre=genre, why=reason, focus=[f for f in self.focus.get(genre, ()) if f], leads_to=targets or None)

    async def _find(self, need: Need) -> list[dict]:
        """Songs of the genre: suggestions of the model, then known songs, then charts."""
        genre, floor, want = need.genre, need.floor, need.songs
        planned = self.wishes + self.ideas
        used = self._played() | self.disliked | {title_key(t["name"]) for t in planned}
        recent = self.history[-60:] + [t for t in planned if t["genre"] == genre]
        found, avoid, version = [], [], self.rules.version
        stars = set()  # who may not appear again in this block
        if self.rules.get("one_artist") is not None:
            block = [t for t in planned if t["genre"] == genre]
            stars = set().union(*map(artist_names, block))
            if self.current and self.current["genre"] == genre:
                stars |= self._on_stage()
        # Someone waits for these songs, so they may use the searches kept free for guests.
        urgent = genre == self.chosen or not self.plan()[0]

        def add(songs: list[dict]):
            found.extend(songs)
            if version == self.rules.version:  # else made for rules that have changed
                self.ideas += songs  # at once, so that they can still play in this block

        def lacking() -> int:
            good = [t for t in found if fits(t, floor, need.since, self._decade(t)) and (not era[0] or self.brain.decade_of(t) == era[0] or self._near(t, int(era[0])))]
            exact = sum(era[0] in ("", self.brain.decade_of(t)) for t in good)
            return want - exact - (1 if want > 1 and len(good) > exact else 0)  # one may be a few years off

        if self.rules.get("one_decade") is not None and not self.settings["decade"]:
            decade, language = self.focus.get(genre, ("", ""))
            self.focus[genre] = str(need.decade or decade or self._pick_decade(genre)), language
        era = self._era(genre)
        if era[0] and int(era[0]) + 9 + self._leeway() < (need.since or 0):
            return []  # the block is already past this decade
        # The model knows some genres badly, then searching for typical songs is quicker than asking again.
        for _ in range(1 if genre in SEARCHES else IDEAS_TRIES):
            late = genre in self.rules.late_genres()
            mix = {} if era[0] or need.since else self._mix(genre, IDEAS)
            earliest = max(need.since or 0, self._earliest(genre)) or None
            try:
                ideas = await self.brain.suggest(genre, recent, floor, avoid, late, *era, mix, earliest, self._choices(genre, used))
            except EXPIRED as e:  # the playlists below may do without the model
                log.warning("No suggestions: %s", e or type(e).__name__)
                ideas = []
            avoid += [f"{i.get('artist')} - {i.get('title')}" for i in ideas]
            # What is in no party playlist would be dropped later anyway, this saves the search.
            ideas = [i for i in ideas if self._party_song({"artists": str(i.get("artist") or ""), "name": str(i.get("title") or "")}, genre)]
            if self.rules.get("song_known") is not None:
                ideas.sort(key=self._idea_fame, reverse=True)
            while ideas and lacking() > 0:
                some, ideas = ideas[:2], ideas[2:]
                add(new := await self._check(some, genre, used, patient=not urgent))
                if self.rules.get("one_artist") is not None:
                    stars.update(*map(artist_names, new))
            if lacking() > 0 and (genre, *era) not in self.listed:
                with contextlib.suppress(*EXPIRED):
                    self.listed[genre, *era] = await self._from_playlists(genre, era)
            if lacking() > 0:  # real songs, where the model knows too few
                add(await self._pick(self.listed.get((genre, *era), []), T("suits the genre"), need, used, lacking(), stars))
            if lacking() <= 0:
                return found
        for query in SEARCHES.get(genre, []):
            if lacking() > 0:
                add(await self._pick(await self.music.search(query, not urgent), T("suits the genre"), need, used, lacking(), stars))
        if lacking() <= 0:
            return found
        for songs, hint in (
            (self.music.hits(), T("suits the genre")),
            (None, T("from the current charts")),
        ):
            if lacking() > 0:
                songs = await self.music.charts(self.brain.country) if songs is None else songs
                add(await self._pick(songs, hint, need, used, lacking(), stars))
        return found

    def _decade_name(self, track: dict) -> dict | str:
        """The decade of a song for the pages, "" if it is not certain."""
        decade = self.brain.decade_of(track, sure=True)
        return T(DECADES[decade]) if decade else ""

    def _decade(self, track: dict) -> int | None:
        """The decade of the first release as a number."""
        decade = self.brain.decade_of(track)
        return int(decade) if decade else None

    def _leeway(self) -> int:
        """How many years a song may be older or newer than the decade of its block."""
        rule = self.rules.get("one_decade")
        return rule["years"] if rule else 0

    def _near(self, track: dict, decade: int) -> bool:
        """Whether a song was released in the decade or only a few years before or after it."""
        year = self.brain.year_of(track)
        return bool(year) and decade - self._leeway() <= year <= decade + 9 + self._leeway()

    def _home(self, track: dict) -> int | None:
        """The decade of the block that begins with the song."""
        return track.get("home") or self._decade(track)

    async def _pick(self, songs, hint, need: Need, used, want, stars) -> list[dict]:
        genre = need.genre

        def wanted(t: dict) -> bool:
            return close(self.brain.genres.get(t["uri"], "other"), genre) and self._suits(t, genre)

        songs = [t for t in songs if title_key(t["name"]) not in used and self._welcome(t) and self._usable(t)]
        # Sorting hundreds of unknown songs would take too long, the most popular ones have to do.
        new = [t for t in songs if t["uri"] not in self.brain.genres]
        songs = [t for t in songs if wanted(t)] + self._best_known(new)[:40]
        for i in range(0, len(songs), 20):
            await self.brain.classify(songs[i : i + 20])
            known = [t for t in songs[: i + 20] if wanted(t)]
            if len(known) >= want * 2:
                break
        songs = {title_key(t["name"]): t for t in reversed(songs) if wanted(t)}  # the first one wins
        songs = [dict(t) | {"genre": genre, "hint": hint} for t in self._best_known(list(songs.values())[::-1])[:12]]
        await self.brain.add_tempo(songs)
        songs = [t for t in songs if fits(t, need.floor, need.since, self._decade(t)) and self._suits(t, genre)]
        await self.brain.vet(songs)
        songs = [t for t in songs if self._suits(t, genre)]
        if self.rules.get("song_known") is None:
            songs = by_tempo(songs)
        else:
            songs = self._best_known(songs)
        if decade := self._era(genre)[0]:
            songs.sort(key=lambda t: self.brain.decade_of(t) != decade)  # rather those that are really of the decade
        picked = []
        for t in songs:
            if len(picked) < want and not artist_names(t) & stars:
                picked.append(t)
                if self.rules.get("one_artist") is not None:
                    stars |= artist_names(t)
        songs = by_tempo(picked)
        used |= {title_key(t["name"]) for t in songs}
        return songs

    def _usable(self, track: dict) -> bool:
        """Whether this version of a song is fine for the Auto-DJ."""
        studio = self.rules.get("version_studio") is not None
        remix = self.rules.get("version_radio") is not None and foreign_mix(track)
        return not FAKE.search(track["name"]) and not (studio and LIVE.search(track["name"])) and not self._from_mix(track) and not remix

    def _from_mix(self, track: dict) -> bool:
        return self.rules.get("version_mixed") is not None and bool(MIXED.search(track["name"]))

    def arrange(self, tracks: list[dict]) -> list[dict]:
        """Search results with the unwanted versions at the end."""
        studio = self.rules.get("version_studio") is not None
        radio = self.rules.get("version_radio") is not None

        def unwanted(t: dict) -> tuple:
            name = t["name"]
            return bool(FAKE.search(name)), self._from_mix(t), studio and bool(LIVE.search(name)), radio and (bool(LONG.search(name)) or foreign_mix(t))

        return sorted(tracks, key=unwanted)

    async def best_version(self, track: dict, patient: bool = False) -> dict:
        """The radio edit of the song if there is one and the rules ask for it, and no excerpt from a DJ mix."""
        if self._from_mix(track):
            def whole(tracks) -> list[dict]:
                return [t for t in self.arrange(tracks) if song_key(t) == song_key(track) and self._usable(t)]

            found = whole(self.music.known.values())
            if not found:
                with contextlib.suppress(*EXPIRED):  # better than nothing
                    found = whole(await self.music.search(f"{track['artists']} {re.split(r' - |[(]|[[]', track['name'])[0].strip()}", patient))
            track = found[0] if found else track
        name = track["name"]
        if self.rules.get("version_radio") is None or radio_edit(track) or LIVE.search(name):
            return track

        def edits(tracks) -> list[dict]:
            same = [t for t in tracks if song_key(t) == song_key(track) and radio_edit(t)]
            same = [t for t in same if not LIVE.search(t["name"]) and not FAKE.search(t["name"]) and not self._from_mix(t)]
            return [t for t in same if t["duration_ms"] <= track["duration_ms"] + 5000]

        found = edits(self.music.known.values())
        if not found and track["duration_ms"] > RADIO_SEARCH:
            title = re.split(r" - |\(|\[", name)[0].strip()
            with contextlib.suppress(*EXPIRED):  # the song itself is good enough
                query = f"{track['artists']} {title} radio edit"
                found = edits(await self.music.search(query, patient))
        return found[0] if found else track

    def _welcome(self, track: dict) -> bool:
        season = self.settings["occasion"] == "Christmas party" or not SEASON.search(
            f"{track['name']} {track.get('apple_genre') or ''}"
        )
        return season and not self.forbidden(track)

    async def _check(
        self, ideas: list[dict], genre: str, used: set[str], patient: bool,
        era: tuple[str, str] | None = None, genres: list[str] | None = None,
    ) -> list[dict]:  # fmt: skip
        """The ideas as real songs, without those that are wrong, used or of another genre."""
        found = []
        # A guest who chooses from the songs may well pick an artist the Auto-DJ has in store.
        stars = set() if era else set().union(*map(artist_names, self.ideas + self.wishes + self.history[-12:]))
        for idea in ideas:
            artist, title = str(idea.get("artist") or ""), str(idea.get("title") or "")
            if not artist or not title:
                continue
            wanted = re.sub(r"\W", "", artist.casefold())
            query = f"{artist} {title}"
            try:
                songs = await self.music.search(query, patient)
            except UserError:
                if patient:
                    raise
                songs = await self.music.search(query, patient=True)  # wait for our turn
            songs = [t for t in self.arrange(songs) if self._usable(t)]
            for t in sorted(songs, key=lambda t: mismatch(t, title))[:4]:
                actual = re.sub(r"\W", "", t["artists"].casefold())
                same = bool(actual) and (wanted in actual or actual in wanted)
                if artist_names(t) & stars:
                    break  # not the same artist all the time
                if same and title_key(t["name"]) not in used and self._welcome(t):
                    t = await self.best_version(t, patient) if patient else t
                    used.add(title_key(t["name"]))
                    stars |= artist_names(t)
                    found.append(dict(t) | {"hint": self._hint(idea)})
                    break
        others, kinds = genres or [], await self.brain.classify(found) if found else []
        if self.rules.get("version_original") is not None:
            for i, t in enumerate(found):
                if not self._remake(t, genre) and (original := await self._original(t, patient)):
                    found[i], kinds[i] = original, (await self.brain.classify([original]))[0]
        found = [
            t | {"genre": g if others else genre} for t, g in zip(found, kinds, strict=True)
            if (g in others if others else close(g, genre) or g in DANCED_TO.get(genre, ())) and self._suits(t, genre, era)
        ]  # fmt: skip
        await self.brain.add_tempo(found)
        found = [t for t in found if self._suits(t, genre, era)]  # now that mood and popularity are known
        if era is not None:
            return found
        await self.brain.vet(found)
        return [t for t in found if self._suits(t, genre)]

    async def _original(self, track: dict, patient: bool) -> dict | None:
        """The recording by the original artist if the song is a cover and Apple has the original."""
        artist = self.brain.originals.get(track["uri"])
        if not artist:
            return None
        title, wanted = track["name"], re.sub(r"\W", "", artist.casefold())
        bare = re.split(r" - |\(|\[", title)[0].strip() or title
        for t in sorted(self.arrange(await self.music.search(f"{artist} {bare}", patient)), key=lambda t: mismatch(t, title)):
            actual = re.sub(r"\W", "", t["artists"].casefold())
            same = bool(actual) and (wanted in actual or actual in wanted) and title_key(t["name"]) == title_key(title)
            if same and self._usable(t) and self._welcome(t):
                return dict(await self.best_version(t, patient)) | {"hint": track["hint"]}
        return None

    def _hint(self, idea: dict) -> dict | str:
        group = idea.get("group")
        if type(group) is int and 0 <= group < len(BIRTH_YEARS) and self.brain.shares()[group]:
            return T("suits guests born {years}", years=T(BIRTH_YEARS[group]))
        return ""

    # --- what the pages show

    def genre_facts(self, genre: str, opening: dict | str = "", after: str | None = None) -> list[dict]:
        """Every reason for the genre of a block, by topic."""
        rules, name = self.rules, T(GENRE_NAMES[genre])
        phase, fans = T(PHASES[rules.phase][0]), self.dancers()[genre]
        why = [w for w in (opening, fans and N(fans, "{n} guest surely dances to it", "{n} guests surely dance to it")) if w]
        if not rules.phase:
            suits = T("Automatic, the Auto-DJ judges the mood itself")
        else:
            suits = T("{genre} suits “{phase}”" if rules.suits_phase(genre) else "{genre} does not really belong to “{phase}”", genre=name, phase=phase)
        out = [{"label": T("Genre"), "text": sentences(*(why if opening else [name, *why]))}, {"label": T("Phase"), "text": suits}]
        if after and after != genre and after in GENRE_NAMES:
            crowd = [g for g in self.guests.values() if after in g.get("genres", [])]
            both, before = sum(genre in g["genres"] for g in crowd), T(GENRE_NAMES[after])
            good = rules.suits_crowd(after, genre, native=True)
            out.append({"label": T("Audience"), "text": sentences(
                T("{genre} suits those who danced to {before}" if good else "{genre} is not ideal for those who danced to {before}", genre=name, before=before),
                crowd and T("{n} of {all} guests who dance to {before} also like {genre}", n=both, all=len(crowd), before=before, genre=name),
            )})  # fmt: skip
        return out

    def _why_genre(self, genre: str, opening: dict | str) -> dict | str:
        """In short for the guests: why this genre is on."""
        fans = self.dancers()[genre]
        parts = [
            opening,
            fans and N(fans, "{n} guest surely dances to it", "{n} guests surely dance to it"),
            self.rules.phase and self.rules.suits_phase(genre)
            and T("{genre} suits “{phase}”", genre=T(GENRE_NAMES[genre]), phase=T(PHASES[self.rules.phase][0])),
        ]  # fmt: skip
        return sentences(*parts) if any(parts) else ""

    def facts(self, t: dict, opening: dict | str = "", after: str | None = None) -> list[dict]:
        """Every reason for a song, by topic, for the host."""
        brain, rules, uri, genre = self.brain, self.rules, t["uri"], t["genre"]
        wished = votes(t) > 0
        out = []

        def add(label: str, *parts):
            if any(parts):
                out.append({"label": T(label), "text": sentences(*parts)})

        def source(value: bool, wanted: str, focus: str, names: dict) -> dict:
            """Where the target for decade or language comes from, and whether the song meets it."""
            if not (wanted or focus):
                return T("No requirement, it is set to “Automatic”")
            target = T("Chosen at the DJ desk: {choice}" if wanted else "Focus of the Auto-DJ for this block: {choice}", choice=T(names[wanted or focus]))
            miss = T("but that does not apply to wishes" if wished else "this song differs from it")
            return target if value else join([target, miss])

        add("Selection", *[w for w in t.get("why") or [] if w != opening])
        out += self.genre_facts(genre, opening, after)
        focus = self.focus.get(genre, ("", ""))
        decade, wanted = brain.decade_of(t), self.settings["decade"]
        year = brain.years.get(uri)
        era = decade and T(DECADES[decade])
        shown = T("Released in {year}, {decade}", year=year, decade=era) if year and era else T("Probably {decade}", decade=era) if era else T("Year of release unknown")
        add("Decade", shown, source(decade == (focused := wanted or focus[0]) or bool(focused) and self._near(t, int(focused)), wanted, focus[0], DECADES),
            (first := self._earliest(genre)) and (T("The Auto-DJ plays {genre} from {year} on", genre=T(GENRE_NAMES[genre]), year=first) if first == self._genre_since(genre)
                else T("In this phase the Auto-DJ plays songs from {year} on", year=first)))
        code, wanted = brain.languages.get(uri, ""), self.settings["language"]
        shown = T(LANGUAGE_NAMES[code]) if code in LANGUAGE_NAMES else T("Language “{code}”", code=code) if code else T("Language unknown")
        add("Language", shown, source(brain.speaks(t, wanted or focus[1]), wanted, focus[1], {k: n for k, (n, _) in LANGUAGES.items()}))
        born, first = self._born(), brain.year_of(t)
        if born and first:
            known = self._grew_up(first)
            classic = known * 3 < len(born) and (brain.ranks.get(uri) or 0) >= EVERGREEN
            add(
                "Years of birth",
                T("{n} of {all} guests have known songs from this time since they were young", n=known, all=len(born)),
                classic and T("A timeless hit that is still heard a lot today"),
            )
        mood = brain.moods.get(uri, "")
        add("Mood", T(MOODS.get(mood, "not known yet")), wished and rules.too_sad(mood, genre) and T("It plays anyway because it is a wish"))
        peak, rank = brain.peaks.get(uri), brain.ranks.get(uri)
        moment = brain.hits.moment(rules.phase)
        count, total = brain.hits.count(t, moment)
        what = T({"party": "parties", "honour": "first dances and slow dancing", "quiet": "receptions and dinners", "vibes": "summer and good mood", "kids": "children’s parties"}[moment])
        if total:
            text = T("In {n} of {all} public playlists for {what}" if count else "In none of {all} public playlists for {what}", n=count, all=total, what=what)
        else:
            text = peak and T("Party playlists are still being counted, best chart position about {n}", n=peak)
        add("Popularity", text, rank and T("{n} of 100 at Deezer overall", n=round(rank / 10_000)), not (text or rank) and T("not known"),
            rules.phase == "vibes" and rules.get("save_hits") and not wished and T("The biggest party hits wait for the dance floor"))
        if cover := brain.originals.get(uri):
            add("Original", T("New dance version of an old hit, originally by {artist}" if self._remake(t, genre) else "Cover, originally by {artist}", artist=cover))
        else:
            add("Original", T("not known to be a cover"))
        version = "Radio edit" if radio_edit(t) else "Remix" if foreign_mix(t) else "Live version" if LIVE.search(t["name"]) else "Long version" if LONG.search(t["name"]) else ""
        add("Version", version and T(version))
        add("Order", t.get("pos") and T("Song {n} in the block, {most} at most", n=t["pos"], most=max(rules.most, t.get("of") or 0)), *t.get("place") or [])
        return out

    def _fans(self, track: dict) -> dict:
        """The guest who wished for the song and those who voted for it. The host is not one of them."""
        first = track.get("guest")
        likers = [self.guests[g]["name"] for g in track.get("votes") or [] if g != first and g in self.guests]
        return {"wisher": first and track.get("by") or "", "likers": likers}

    def active(self) -> int:
        """Guests who have the guest page open or had it open a moment ago."""
        since = time.monotonic() - ACTIVE
        return sum(at >= since for guest, at in self.seen.items() if self.guests.get(guest, {}).get("genres"))

    def state(self, guest: str | None = None, facts: bool = False) -> dict:
        plan, needs = self.plan()
        who = self.guests.get(guest, {})
        online = self.player is not None and not self.player.closed
        now = time.time()
        start = now + max(self.duration - self.elapsed(), 0) if self.current else now

        def show(t: dict) -> dict:
            return {k: t.get(k) for k in SHOWN} | {
                "why": [*(t.get("why") or []), *(t.get("place") or [])],
                "decade": self._decade_name(t),
                "votes": votes(t), "downs": len(t.get("downs") or []),
                "down": guest in (t.get("downs") or []), "wished": bool(t.get("votes")),
                "voted": guest in (t.get("votes") or []), "mine": bool(guest) and t.get("guest") == guest,
            }  # fmt: skip

        upcoming = []
        if not plan and online and self.current and (stopgap := self._stopgap()):
            plan = [stopgap]
        opening, after = (self.current or {}).get("opening", ""), (self.current or {}).get("after")
        for t in plan:
            if t["pos"] == 1:
                opening, after = t.get("opening", ""), t.get("after")
            upcoming.append(show(t) | {"starts": start, "song_why": [w for w in t.get("why") or [] if w != opening][:1]})
            if t["pos"] == 1:
                upcoming[-1]["genre_why"] = self._why_genre(t["genre"], opening)
                if facts:
                    upcoming[-1]["genre_facts"] = self.genre_facts(t["genre"], opening, after)
            if facts:
                upcoming[-1]["facts"] = self.facts(t, opening, after)
            start += self._length(t)
        blocks: list[list[dict]] = [[]]  # the first one goes on with the running block
        for t in plan:
            if t["pos"] == 1:
                blocks.append([])
            blocks[-1].append(t)

        def certain(t: dict) -> int | None:
            return int(d) if (d := self.brain.decade_of(t, sure=True)) else None

        blocks[0] = [*(self.history[-self.count :] if self.current and 0 < self.count <= len(self.history) else []), *blocks[0]]
        names = [T(DECADES[str(d)]) if block and (d := main_decade(block, certain)) else "" for block in blocks]
        running, eras, at = names[0], [], 0
        for t in plan:
            at += t["pos"] == 1
            eras.append(names[at])
        for t, era in zip(upcoming, eras, strict=True):
            t["era"] = era
        planned = {t["uri"] for t in plan}
        waiting, resting = [], self.rules.recent([t["genre"] for t in self.history])
        for t in sorted(self.wishes, key=rank):
            if t["uri"] not in planned:
                opens = self.rules.opens(t["genre"])
                current = self.current and self.current["genre"]
                why = T(
                    "The DJ skipped {genre} for the next blocks" if self._left_out(t)
                    else "Rule “{rule}”: {genre} only plays from {time}" if opens
                    else "{genre} waits for a suitable phase, right now it is “{phase}”" if self.rules.off_phase(t["genre"])
                    else "{genre} does not suit those who are dancing now. The Auto-DJ leads over to it first"
                    if current and not self.rules.suits_crowd(current, t["genre"], self._native(self.current))
                    else "{genre} was on a short time ago, other genres come first" if t["genre"] in resting
                    else "Comes in the next block of {genre}, another genre is on before that",
                    genre=T(GENRE_NAMES[t["genre"]]), rule=title("late"), time=opens, phase=T(PHASES[self.rules.phase][0]),
                )  # fmt: skip
                waiting.append(show(t) | {"why": [why], "opens": opens})
                if facts:
                    waiting[-1]["facts"] = self.facts(t | {"why": [why], "place": [], "pos": None})
        current = show(self.current) | {"era": running or self._decade_name(self.current)} if self.current else None
        if current:
            current |= self._fans(self.current)
        if current:  # in short for the guests: why this song, why this genre
            opening = self.current.get("opening") or ""
            current["reasons"] = [w for w in self.current.get("why") or [] if w != opening]
            current["genre_why"] = self._why_genre(self.current["genre"], opening)
        if current and facts:
            current["genre_facts"] = self.genre_facts(self.current["genre"], self.current.get("opening", ""), self.current.get("after"))
            current["facts"] = self.facts(self.current, self.current.get("opening", ""), self.current.get("after"))
        if current and current["pos"]:
            current["of"] = current["pos"]  # grows while the Auto-DJ fills up the block
            for t in plan:
                if t["genre"] != current["genre"] or t["pos"] != current["of"] + 1:
                    break
                current["of"] += 1
        return tell({
            "current": current,
            "position": self.elapsed(),
            "duration": self.duration,
            "playing": online and self.position[2] and not self.paused,
            "paused": self.paused,
            "online": online,
            "preview": not self.music.full,
            "most": self.rules.most,
            "genres": genres.sorted_names(),
            "title": self.settings["title"],
            "occasion": T(self.settings["occasion"]),
            "phase": T(PHASES[self.settings["phase"]][0]) if self.settings["phase"] else "",
            "decade": T(DECADES[self.settings["decade"]]) if self.settings["decade"] else "",
            "searching": bool(needs) and (online and self.settings["autodj"] or bool(self.chosen or self.goal)),
            "missing": max(self.goal - self.count - len(self.rest_of_block()), 0) if self.current else 0,  # songs the host wants in addition
            "upcoming": upcoming,
            "waiting": waiting,
            "guests": len(self.guests),
            "active": self.active(),
            # Without genres the guest is asked again.
            "name": who.get("name") if who.get("genres") else None,
            "profile": {k: who.get(k) for k in ("name", "year", "genres")} if who else None,
        })
