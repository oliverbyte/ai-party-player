"""The order of songs, as a pure calculation, together with the reason for every decision.

Songs play in blocks of one genre. The DJ rules decide which genre comes next, which wishes
get into its block and how they are ordered. Suggestions of the Auto-DJ fill the gaps.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from lang import N, T, join, sentences
from music import artist_names
from rules import DECADES, GENRE_NAMES, QUIET_PHASES, Rules, choose, harsh, related, title

ENOUGH = 10  # so many suggestions that do not go together with the block, then look only for songs that can follow it
HORIZON = 40  # songs planned at most
LAST = float("inf")
FAMOUS = 0.8  # from here on the reason mentions it


@dataclass
class Situation:
    rules: Rules
    genre: str | None = None  # of the running block
    count: int = 0  # songs of the running block so far, including the current one
    goal: int = 0  # songs the running block should get because the host wants more than the rules, 0 if not
    bpm: float | None = None  # of the current song
    wishes: list[dict] = field(default_factory=list)  # only those that may play now
    ideas: list[dict] = field(default_factory=list)  # suggestions of the Auto-DJ
    over: bool = False  # the running block has to end, its time has passed
    forced: str | None = None  # genre chosen by the host
    chosen: bool = False  # the host chose the genre of the running block
    auto: tuple[str, dict | str] | None = None  # genre the Auto-DJ would choose next, and why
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
    since: int | None = None  # no song of an earlier decade
    native: bool = False  # the song before is sung in the language of the country
    running: bool = field(default=False, compare=False, repr=False)  # for the running block


def votes(track: dict) -> int:
    """Votes for a song. Only wishes have any."""
    return len(track.get("votes") or [])


def score(track: dict) -> int:
    """Votes for a song minus those against it."""
    return votes(track) - len(track.get("downs") or [])


def count(track: dict) -> dict:
    n, against = votes(track), len(track.get("downs") or [])
    return T("{n} for it, {downs} against", n=n, downs=against) if against else N(n, "{n} vote", "{n} votes")


def rank(track: dict):
    return -score(track), track.get("at", 0)


def tempo(track: dict) -> dict:
    return T("approx. {n} BPM" if track.get("bpm_guess") else "{n} BPM", n=round(track["bpm"]))


def fits(track: dict, floor: float | None, since: int | None = None, decade: int | None = None) -> bool:
    """Whether the song keeps the tempo rising and is not older. What is unknown is given a chance."""
    if since and decade and decade < since:
        return False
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
    """All songs to come, each with "pos" and "of", the reasons in "why", those for its place in "place", and what is missing."""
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

    def fill(genre: str, done: int, floor: float | None, opening: dict | str, asked: bool = False, order=None) -> int:
        """Add the (rest of the) block, return how many songs it got.

        A genre the host asked for is filled up completely, even with the Auto-DJ switched off.
        Songs in "order" come first, exactly like that: the host outranks tempo and votes.
        Without it this is a new block, which may have been arranged ahead."""
        nonlocal wishes, ideas
        before = now[0]
        goal = s.goal if done else 0
        most = max(rules.most, goal)
        floor = floor if rules.rising else None
        here = {t["uri"]: t for t in wishes + ideas if t["genre"] == genre}
        moved = True
        if order is None:
            group = next((g for g in later if any(uri in here for uri in g[0])), ([], False))
            order, moved = group
            if order:
                later.remove(group)
        reserved = {uri for uris, _ in later for uri in uris}  # they belong to another block
        fixed = [here[uri] for uri in order if uri in here][: most - done]
        by_host = fixed if moved else []
        room = most - done - len(fixed)
        seen = set(s.artists) if done else set()
        for t in fixed:
            seen |= artist_names(t)

        start = floor
        since = era = s.decade(s.current) if rules.modern and done and s.current else None
        if fixed and rules.modern and not moved:
            floor = None  # nothing of this block has played yet, so older songs can still go in front
        elif fixed:
            floor = (fixed[-1].get("bpm") or floor) if rules.rising else None
            since = s.decade(fixed[-1]) or since if rules.modern else None

        def follows(t: dict) -> bool:
            return fits(t, floor, since, s.decade(t))

        def steady(tracks: list[dict]) -> bool:
            """Whether no song is older or slower than the one before when these play in the order of the rules."""
            bpm, era = floor, since
            for t in arranged(tracks if moved else fixed + tracks):
                if not fits(t, bpm, era, s.decade(t)):
                    return False
                bpm = (t.get("bpm") or bpm) if rules.rising else None
                era = (s.decade(t) or era) if rules.modern else None
            return True

        def take(taken: list[dict], tracks: list[dict], n: int) -> list[dict]:
            """The first n songs that go together with those taken already, no artist twice if the rules say so."""
            out, names = [], seen.union(*map(artist_names, taken))
            for t in tracks:
                if len(out) >= n:
                    break
                if t in out or rules.get("one_artist") is not None and artist_names(t) & names or not steady([*taken, *out, t]):
                    continue
                names |= artist_names(t)
                out.append(t)
            return out

        mine = [t for t in wishes if t["genre"] == genre and t not in fixed and t["uri"] not in reserved]
        chosen = take([], mine, room)
        rivals = any(t["genre"] != genre for t in wishes)
        # Without an upper limit there still has to be an end to filling up.
        full = min(rules.most, max(rules.least, 4))
        target = max(rules.least if rivals and not asked else full, goal) - done - len(fixed)
        fillers, stock = [], []
        search = s.autodj or asked or goal
        if search:
            stock = [t for t in ideas if t["genre"] == genre and follows(t)]
            stock = [t for t in stock if t not in fixed and t["uri"] not in reserved]
            known = "song_known" in song_rules
            stock.sort(key=lambda t: (-score(t), -s.fame(t) if known else 0))
            # The best song may be too fast or too modern for all others, then another one to begin with fills the block better.
            for first in [[], *([t] for t in stock[1:])]:
                some = take(chosen, first + stock, target - len(chosen))
                fillers = max(fillers, some, key=len)
                if len(chosen) + len(fillers) >= target:
                    break
        missing = target - len(chosen) - len(fillers)
        block = fixed + arranged(chosen + fillers) if moved else arranged(fixed + chosen + fillers)
        if search and missing > 0 and genre != "other":
            if block and len(stock) - len(fillers) >= ENOUGH:
                floor = max((t["bpm"] for t in block if t.get("bpm")), default=floor) if rules.rising else None
                since = max((s.decade(t) or 0 for t in block), default=0) or since if rules.modern else None
            needs.append(Need(genre, songs=missing, floor=floor, since=since, running=bool(done)))
        scarce = len(mine) > len(chosen)
        last, total = start, done + len(block)
        for i, t in enumerate(block):
            why, place = [opening] if i == 0 and opening else [], []
            if t in fillers or t in fixed and not votes(t):
                famous = "song_known" in song_rules and s.fame(t) >= FAMOUS
                text = T("The Auto-DJ fills up the block with a very popular song" if famous else "The Auto-DJ fills up the block")
                why.append(join([text, t.get("hint")]))
            else:
                text = T("Wish from {name}, {votes}", name=t["by"], votes=count(t)) if t.get("by") else T("Suggestion of the Auto-DJ, {votes}", votes=count(t))
                if t.get("asked"):
                    text = T("Picked by the Auto-DJ because {reason}", reason=t["asked"])
                if scarce and song_rules:
                    text = join([text, T("in this block by the rule “{rule}”", rule=title(song_rules[0]))])
                why.append(text)
            if t in by_host:
                place.append(T("Moved here by the DJ"))
                if t.get("bpm"):
                    place.append(tempo(t))
            elif rules.modern and era and (s.decade(t) or 0) > era:
                step = T("The block gets more modern: from the {old} to the {new}", old=T(DECADES[str(era)]), new=T(DECADES[str(s.decade(t))]))
                place.append(join([step, t.get("bpm") and tempo(t)]))
            elif not t.get("bpm"):
                if rules.modern:
                    place.append(T("Tempo not known yet"))
                elif rules.rising:
                    place.append(T("Tempo not known yet, so at the end of the block"))
            elif not rules.rising:
                by = order_rules and len(block) > 1 and T("order by the rule “{rule}”", rule=title(order_rules[0]))
                place.append(join([tempo(t), by]))
            elif last is None:
                first = T("sets the tempo" if len(block) < 2 else "oldest song to start with" if rules.modern else "slowest song to start with")
                place.append(join([tempo(t), first]))
            elif t["bpm"] > last:
                place.append(T("Tempo rises from {old} to {new}", old=round(last), new=tempo(t)))
            elif t["bpm"] == last:
                place.append(T("Tempo stays at {tempo}", tempo=tempo(t)))
            else:
                place.append(join([tempo(t), T("a little slower because there is nothing faster")]))
            last = t.get("bpm") or last
            era = s.decade(t) or era
            out.append(t | {"pos": done + i + 1, "of": total, "why": why, "place": place, "opening": opening, "after": before if opening else None})
        used = {t["uri"] for t in block}
        wishes = [t for t in wishes if t["uri"] not in used]
        ideas = [t for t in ideas if t["uri"] not in used]
        played.extend([genre] * len(block))
        return len(block)

    genre, done, forced, auto = s.genre, s.count, s.forced, s.auto
    now[0] = genre
    if genre and done and not s.over and not forced and done < max(rules.most, s.goal):
        done += fill(genre, done, s.bpm, "", s.chosen, s.order)

    while len(out) < HORIZON:
        apart = rules.get("no_same_genre") is not None
        change = T("after {songs} of {genre}", songs=N(done, "{n} song", "{n} songs"), genre=T(GENRE_NAMES.get(genre, "")))
        before = change if genre and done else T("to start with")
        others = list(dict.fromkeys(t["genre"] for t in wishes if t["genre"] != genre or not apart))
        asked = bool(forced)
        last = out[-1] if out else s.current
        native = bool(last) and s.native(last)
        fitting = [g for g in others if rules.suits_crowd(genre, g, native)]
        if not s.autodj:  # nobody can bridge the gap, and music is better than silence
            fitting = fitting or others
        waiting, others = len(others) - len(fitting), fitting
        if forced:
            new, reason = forced, T("The DJ chose {genre}", genre=T(GENRE_NAMES[forced]))
            forced = None
        elif others:
            tests = [(k, f) for k, f in genre_tests(rules, genre, wishes, played, s.dancers) if f]
            best, rule = choose(others, tests)
            new = best[0]
            if rule == "genre_votes":
                total = sum(score(t) for t in [t for t in wishes if t["genre"] == new][: rules.most])
                detail = T("Decided by the rule “{rule}” with {votes}", rule=title(rule), votes=N(total, "{n} vote", "{n} votes"))
            elif rule == "genre_dance":
                detail = T("Decided by the rule “{rule}”: {guests}", rule=title(rule), guests=N(s.dancers[new], "{n} guest", "{n} guests"))
            elif rule:
                detail = T("Decided by the rule “{rule}”", rule=title(rule))
            elif len(others) > 1:
                detail = T("In a tie")
            else:
                detail = T("The other genres wished for do not fit directly after it" if waiting else "There are open wishes only for this genre")
            reason = sentences(T("It is time for {genre}, {reason}", genre=T(GENRE_NAMES[new]), reason=before), detail)
        elif s.autodj:
            if s.auto and not auto:
                break  # planned already, choosing another one now would replace it
            if not auto or (apart and auto[0] == genre):
                needs.append(Need(None, after=genre, native=native))
                break
            if not any(t["genre"] == auto[0] for t in ideas + wishes):
                needs.append(Need(auto[0], songs=min(rules.most, max(rules.least, 4))))
                break
            new, reason = auto[0], sentences(T("It is time for {genre}, {reason}", genre=T(GENRE_NAMES[auto[0]]), reason=before), auto[1])
            auto = None
        elif wishes:
            new, reason = genre, T("{genre} goes on because nothing else is wished for", genre=T(GENRE_NAMES[genre]))
        else:
            break
        if got := fill(new, 0, None, reason, asked):
            genre, done = new, got
            now[0] = genre
    return out, needs
