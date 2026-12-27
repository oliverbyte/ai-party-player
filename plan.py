"""The order of songs, as a pure calculation, together with the reason for every decision.

Songs play in blocks of one genre. The DJ rules decide which genre comes next, which wishes
get into its block and how they are ordered. Suggestions of the Auto-DJ fill the gaps.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from music import artist_names
from rules import DECADES, GENRE_NAMES, QUIET_PHASES, Rules, choose, harsh, related, title

HORIZON = 40  # songs planned at most
LAST = float("inf")
FAMOUS = 0.8  # from here on the reason mentions it


@dataclass
class Situation:
    rules: Rules
    genre: str | None = None  # of the running block
    count: int = 0  # songs of the running block so far, including the current one
    bpm: float | None = None  # of the current song
    wishes: list[dict] = field(default_factory=list)  # only those that may play now
    ideas: list[dict] = field(default_factory=list)  # suggestions of the Auto-DJ
    over: bool = False  # the running block has to end, its time has passed
    forced: str | None = None  # genre chosen by the host
    chosen: bool = False  # the host chose the genre of the running block
    auto: tuple[str, str] | None = None  # genre the Auto-DJ would choose next, and why
    autodj: bool = True
    played: list[str] = field(default_factory=list)  # genres of the evening, latest last
    dancers: Counter = field(default_factory=Counter)  # guests who surely dance, by genre
    heard: Counter = field(default_factory=Counter)  # songs played tonight by guest
    artists: set[str] = field(default_factory=set)  # who played in the running block
    current: dict | None = None  # the running song
    native: Callable[[dict], bool] = lambda t: False  # sung in the language of the country
    order: list[str] = field(default_factory=list)  # songs the host put in order in the running block
    # Later blocks whose songs stay together in this order, and whether the host arranged them.
    later: list[tuple[list[str], bool]] = field(default_factory=list)
    fame: Callable[[dict], float] = lambda t: 0.0  # how well known a song is, 0 to 1
    decade: Callable[[dict], int | None] = lambda t: None  # of the first release, for example 1990


@dataclass
class Need:
    """What the Auto-DJ has to look for. Without a genre it has to choose one first."""

    genre: str | None
    after: str | None = None
    songs: int = 0
    floor: float | None = None  # tempo
    since: int | None = None  # no song of an earlier decade, and the tempo only matters in this one
    native: bool = False  # the song before is sung in the language of the country


def votes(track: dict) -> int:
    """Votes for a song. Only wishes have any."""
    return len(track.get("votes") or [])


def score(track: dict) -> int:
    """Votes for a song minus those against it."""
    return votes(track) - len(track.get("downs") or [])


def count(track: dict) -> str:
    against = len(track.get("downs") or [])
    return amount(votes(track), "Stimme", "Stimmen") + (f" dafür, {against} dagegen" if against else "")


def rank(track: dict):
    return -score(track), track.get("at", 0)


def amount(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def tempo(track: dict) -> str:
    return f"{'ca. ' if track.get('bpm_guess') else ''}{track['bpm']:.0f} BPM"


def fits(track: dict, floor: float | None, since: int | None = None, decade: int | None = None) -> bool:
    """Whether the song keeps the tempo rising and is not older. What is unknown is given a chance."""
    if since and decade and decade != since:
        return decade > since
    return not floor or not track.get("bpm") or track["bpm"] >= floor


def by_tempo(tracks: list[dict]) -> list[dict]:
    return sorted(tracks, key=lambda t: t.get("bpm") or LAST)


def genre_tests(
    rules: Rules, genre: str | None, wishes: list[dict], played: list[str], dancers: Counter
) -> list:
    """The host's rules for the next genre as functions, the lowest value wins."""

    def mine(g: str) -> list[dict]:
        return [t for t in wishes if t["genre"] == g][: rules.most]

    tests = {
        "genre_related": lambda g: related(g, genre),
        "genre_smooth": lambda g: harsh(g, genre),
        "genre_votes": lambda g: -sum(map(score, mine(g))),
        "genre_dance": lambda g: 0 if rules.phase in QUIET_PHASES else -dancers[g],
        "genre_oldest": lambda g: min((t.get("at", 0) for t in mine(g)), default=LAST),
        "genre_rest": lambda g: max((i for i, p in enumerate(played) if p == g), default=-1),
    }
    return [(kind, tests.get(kind)) for kind in rules.order("genre")]


def make_plan(s: Situation) -> tuple[list[dict], list[Need]]:
    """All songs to come, each with "pos", "of" and "why", and what is missing."""
    rules = s.rules
    songs = {
        "song_votes": lambda t: -score(t),
        "song_fair": lambda t: s.heard[t.get("guest")],
        "song_known": lambda t: -s.fame(t),
        "song_oldest": lambda t: t.get("at", 0),
    }
    orders = {
        "order_modern": lambda t: s.decade(t) or LAST,
        "order_tempo": lambda t: t.get("bpm") or LAST,
        "order_votes": lambda t: -score(t),
        "order_oldest": lambda t: t["at"] if votes(t) and "at" in t else LAST,
    }
    song_rules, order_rules = rules.order("song"), rules.order("order")
    wishes = sorted(s.wishes, key=lambda t: (*(songs[k](t) for k in song_rules), t.get("at", 0)))
    ideas, played = list(s.ideas), list(s.played)
    out: list[dict] = []
    now: list[str | None] = [None]  # genre of the latest block
    needs: list[Need] = []
    later = list(s.later)

    def arranged(tracks: list[dict]) -> list[dict]:
        return sorted(tracks, key=lambda t: tuple(orders[k](t) for k in order_rules))

    def fill(genre: str, done: int, floor: float | None, opening: str, asked: bool = False, order=None) -> int:
        """Add the (rest of the) block, return how many songs it got.

        A genre the host asked for is filled up completely, even with the Auto-DJ switched off.
        Songs in "order" come first, exactly like that: the host outranks tempo and votes.
        Without it this is a new block, which may have been arranged ahead."""
        nonlocal wishes, ideas
        before = now[0]
        floor = floor if rules.rising else None
        here = {t["uri"]: t for t in wishes + ideas if t["genre"] == genre}
        moved = True
        if order is None:
            group = next((g for g in later if any(uri in here for uri in g[0])), ([], False))
            order, moved = group
            if order:
                later.remove(group)
        reserved = {uri for uris, _ in later for uri in uris}  # they belong to another block
        fixed = [here[uri] for uri in order if uri in here][: rules.most - done]
        by_host = fixed if moved else []
        room = rules.most - done - len(fixed)
        seen = set(s.artists) if done else set()
        for t in fixed:
            seen |= artist_names(t)

        def apart(tracks: list[dict], n: int) -> list[dict]:
            """The first n songs, no artist twice if the rules say so."""
            out = []
            for t in tracks:
                if len(out) >= n:
                    break
                names = artist_names(t)
                if rules.get("one_artist") is None or not names & seen:
                    seen.update(names)
                    out.append(t)
            return out

        start = floor
        since = era = s.decade(s.current) if rules.modern and done and s.current else None
        if fixed and rules.modern and not moved:
            floor = None  # nothing of this block has played yet, so older songs can still go in front
        elif fixed:
            floor = (fixed[-1].get("bpm") or floor) if rules.rising else None
            since = s.decade(fixed[-1]) or since if rules.modern else None

        def follows(t: dict) -> bool:
            return fits(t, floor, since, s.decade(t))

        mine = [t for t in wishes if t["genre"] == genre and t not in fixed and t["uri"] not in reserved]
        chosen = apart([t for t in mine if follows(t)], room)
        rivals = any(t["genre"] != genre for t in wishes)
        # Without an upper limit there still has to be an end to filling up.
        full = min(rules.most, max(rules.least, 4))
        target = (rules.least if rivals and not asked else full) - done - len(fixed)
        fillers = []
        if s.autodj or asked:
            stock = [t for t in ideas if t["genre"] == genre and follows(t)]
            stock = [t for t in stock if t not in fixed and t["uri"] not in reserved]
            known = "song_known" in song_rules
            stock.sort(key=lambda t: (-score(t), -s.fame(t) if known else 0))
            fillers = apart(stock, target - len(chosen))
        missing = target - len(chosen) - len(fillers)
        slow = apart([t for t in mine if not follows(t) and (s.decade(t) or LAST) >= (since or 0)], missing)
        if rules.modern:
            block = arranged(fixed + chosen + fillers + slow) if not moved else fixed + arranged(chosen + fillers + slow)
        else:
            block = fixed + arranged(chosen + fillers) + arranged(slow)
        if (s.autodj or asked) and missing > 0 and genre != "other":
            needs.append(Need(genre, songs=missing, floor=floor, since=since))
        scarce = len(mine) > len(chosen) + len(slow)
        last, total = start, done + len(block)
        for i, t in enumerate(block):
            why = [opening] if i == 0 and opening else []
            if t in fillers or t in fixed and not votes(t):
                text = "Auto-DJ füllt den Block auf"
                if "song_known" in song_rules and s.fame(t) >= FAMOUS:
                    text += " mit einem sehr beliebten Song"
                why.append(f"{text}, {t['hint']}" if t.get("hint") else text)
            else:
                text = f"{'Wunsch von ' + t['by'] if t.get('by') else 'Vorschlag des Auto-DJ'}, {count(t)}"
                if t.get("asked"):
                    text = f"Auto-DJ hat ihn ausgesucht, denn {t['asked']}"
                if scarce and song_rules:
                    text += f", im Block nach Regel „{title(song_rules[0])}“"
                why.append(text)
            if t in by_host:
                why.append("Vom DJ an diese Stelle gezogen")
                if t.get("bpm"):
                    why.append(tempo(t))
            elif rules.modern and era and (s.decade(t) or 0) > era:
                why.append(f"Block wird moderner: von den {DECADES[str(era)]}n zu den {DECADES[str(s.decade(t))]}n" + (f", {tempo(t)}" if t.get("bpm") else ""))
            elif not t.get("bpm"):
                if rules.modern:
                    why.append("Tempo noch unbekannt")
                elif rules.rising:
                    why.append("Tempo noch unbekannt, deshalb am Ende des Blocks")
            elif not rules.rising:
                why.append(tempo(t))
                if order_rules and len(block) > 1:
                    why[-1] += f", Reihenfolge nach Regel „{title(order_rules[0])}“"
            elif last is None:
                first = ("ältester Song zum Einstieg" if rules.modern else "langsamster Song zum Einstieg") if len(block) > 1 else "gibt das Tempo vor"
                why.append(f"{tempo(t)}, {first}")
            elif t["bpm"] > last:
                why.append(f"Tempo steigt von {last:.0f} auf {tempo(t)}")
            elif t["bpm"] == last:
                why.append(f"Tempo bleibt bei {tempo(t)}")
            else:
                why.append(f"{tempo(t)}, etwas langsamer, weil nichts Schnelleres da ist")
            last = t.get("bpm") or last
            era = s.decade(t) or era
            out.append(t | {"pos": done + i + 1, "of": total, "why": why, "opening": opening, "after": before if opening else None})
        used = {t["uri"] for t in block}
        wishes = [t for t in wishes if t["uri"] not in used]
        ideas = [t for t in ideas if t["uri"] not in used]
        played.extend([genre] * len(block))
        return len(block)

    genre, done, forced, auto = s.genre, s.count, s.forced, s.auto
    now[0] = genre
    if genre and done and not s.over and not forced and done < rules.most:
        done += fill(genre, done, s.bpm, "", s.chosen, s.order)

    while len(out) < HORIZON:
        apart = rules.get("no_same_genre") is not None
        name = GENRE_NAMES.get(genre, "")
        before = f"nach {amount(done, 'Song', 'Songs')} {name} wird gewechselt" if genre and done else "zum Start"
        others = list(dict.fromkeys(t["genre"] for t in wishes if t["genre"] != genre or not apart))
        asked = bool(forced)
        last = out[-1] if out else s.current
        native = bool(last) and s.native(last)
        fitting = [g for g in others if rules.suits_crowd(genre, g, native)]
        if not s.autodj:  # nobody can bridge the gap, and music is better than silence
            fitting = fitting or others
        waiting, others = len(others) - len(fitting), fitting
        if forced:
            new, reason = forced, f"Der DJ hat {GENRE_NAMES[forced]} gewählt"
            forced = None
        elif others:
            tests = [(k, f) for k, f in genre_tests(rules, genre, wishes, played, s.dancers) if f]
            best, rule = choose(others, tests)
            new = best[0]
            reason = f"{GENRE_NAMES[new]} ist dran, {before}. "
            if rule == "genre_votes":
                total = sum(score(t) for t in [t for t in wishes if t["genre"] == new][: rules.most])
                reason += f"Entschieden hat die Regel „{title(rule)}“ mit {amount(total, 'Stimme', 'Stimmen')}"
            elif rule == "genre_dance":
                reason += f"Entschieden hat die Regel „{title(rule)}“: {amount(s.dancers[new], 'Gast', 'Gäste')}"
            elif rule:
                reason += f"Entschieden hat die Regel „{title(rule)}“"
            else:
                only = "Die anderen gewünschten Genres passen nicht direkt danach" if waiting else "Nur dafür gibt es offene Wünsche"
                reason += only if len(others) == 1 else "Bei Gleichstand"
        elif s.autodj:
            if s.auto and not auto:
                break  # planned already, choosing another one now would replace it
            if not auto or (apart and auto[0] == genre):
                needs.append(Need(None, after=genre, native=native))
                break
            if not any(t["genre"] == auto[0] for t in ideas + wishes):
                needs.append(Need(auto[0], songs=min(rules.most, max(rules.least, 4))))
                break
            new, reason = auto[0], f"{GENRE_NAMES[auto[0]]} ist dran, {before}. {auto[1]}".strip()
            auto = None
        elif wishes:
            new, reason = genre, f"{name} geht weiter, weil nichts anderes gewünscht ist"
        else:
            break
        if got := fill(new, 0, None, reason, asked):
            genre, done = new, got
            now[0] = genre
    return out, needs
