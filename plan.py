"""The order of songs, as a pure calculation, together with the reason for every decision.

Songs play in blocks of one genre. The DJ rules decide which genre comes next, which wishes
get into its block and how they are ordered. Suggestions of the Auto-DJ fill the gaps.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations

from lang import N, T, join, sentences
from music import artist_names
from rules import DECADES, GENRE_ERAS, GENRE_NAMES, QUIET_PHASES, Rules, choose, harsh, related, title

ENOUGH = 10  # so many suggestions that do not go together with the block, then look only for songs that can follow it
HORIZON = 40  # songs planned at most
LAST = float("inf")
FAMOUS = 0.8  # from here on the reason mentions it
CHOICE = 9  # of so many popular songs those are picked that let a block end with its biggest hit
VOTE = 0.2  # what a vote adds to the popularity of a song, which is 1 at most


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
    cramped: bool = False  # there was no other genre for "auto" than one that played just before
    dancers: Counter = field(default_factory=Counter)  # guests who surely dance, by genre
    heard: Counter = field(default_factory=Counter)  # songs played tonight by guest
    artists: set[str] = field(default_factory=set)  # who played in the running block
    current: dict | None = None  # the running song
    heard_block: list[dict] = field(default_factory=list)  # songs of the running block so far
    native: Callable[[dict], bool] = lambda t: False  # sung in the language of the country
    order: list[str] = field(default_factory=list)  # songs the host put in order in the running block
    # Later blocks whose songs stay together in this order, and whether the host arranged them.
    later: list[tuple[list[str], bool]] = field(default_factory=list)
    fame: Callable[[dict], float] = lambda t: 0.0  # how well known a song is, 0 to 1
    decade: Callable[[dict], int | None] = lambda t: None  # of the first release, for example 1990
    near: Callable[[dict, int], bool] = lambda t, decade: False  # whether a song of another decade is only a few years off
    era: int | None = None  # decade of the running block
    wanted: int | None = None  # decade set by the host
    decades: dict[str, int] = field(default_factory=dict)  # decade the Auto-DJ chose for the next block, by genre
    scarce: set = field(default_factory=set)  # genre and decade of which no more songs can be found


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
    decade: int | None = field(default=None, compare=False)  # the block has this decade already, None if the Auto-DJ may choose it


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


def main_decade(block: list[dict], decade: Callable[[dict], int | None]) -> int | None:
    """The decade most songs of the block are from, in a tie the one it was planned for."""
    eras = Counter(d for t in block if (d := decade(t)))
    return max(eras, key=lambda d: (eras[d], d == block[0].get("home")), default=None)


def genre_tests(
    rules: Rules, genre: str | None, wishes: list[dict], played: list[str], dancers: Counter,
    before: int | None = None, decade: Callable[[dict], int | None] = lambda t: None,
) -> list:  # fmt: skip
    """The host's rules for the next genre as functions, the lowest value wins. "before" is the decade of the last block."""

    def mine(g: str) -> list[dict]:
        return [t for t in wishes if t["genre"] == g][: rules.most]

    def newer(g: str) -> float:
        """0 for a later decade, then the same one, and to start over rather the oldest."""
        if not before:
            return 0
        eras = [d for t in wishes if t["genre"] == g and (d := decade(t))]
        if not eras:
            return 0 if any(t["genre"] == g for t in wishes) or GENRE_ERAS.get(g, (0, 9999))[1] > before else 1
        if set(eras) == {before} and rules.get("no_same_decade") is not None:
            return 2
        return 0 if max(eras) > before else 0.5 if before in eras else 1 + min(eras) / 10_000

    tests = {
        "genre_newer": newer,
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
    hits: dict[str, float] = {}

    def popular(t: dict) -> float:
        """From party playlists, charts and votes."""
        if t["uri"] not in hits:
            hits[t["uri"]] = s.fame(t) + VOTE * score(t)
        return hits[t["uri"]]

    orders = {
        "order_banger": popular,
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
    epoch: int | None = s.era or (s.decade(s.current) if s.current else None)  # decade of the latest block
    later = list(s.later)

    def arranged(tracks: list[dict]) -> list[dict]:
        return sorted(tracks, key=lambda t: tuple(orders[k](t) for k in order_rules))

    def within(t: dict, decade: int) -> bool:
        """Whether the song may play in a block of the decade."""
        return s.decade(t) == decade or s.near(t, decade)

    def decade_of_block(fixed, by_host, mine, stock, genre: str, done: int, target: int) -> tuple[int | None, bool]:
        """The decade all songs of the block have to be from, and whether the search for more songs is bound to it."""
        if by_host:
            return s.decade(fixed[-1]), True
        if done and s.era:
            return (s.decade(s.current) if s.goal and s.current else None) or s.era, True
        if s.wanted:
            return s.wanted, False
        again = rules.get("no_same_decade") is not None  # not the decade of the block before
        eras = [d for t in fixed or mine if (d := s.decade(t))]
        if eras:
            later = [d for d in eras if epoch and d > epoch and not fixed and rules.get("genre_newer") is not None]
            other = [d for d in eras if again and d != epoch and not fixed]
            return (later or other or eras)[0], True
        eras = Counter(d for t in stock if (d := s.decade(t)))
        if genre in s.decades and not (again and s.decades[genre] == epoch and any(d != epoch and n >= target for d, n in eras.items())):
            return s.decades[genre], False
        newer = rules.get("genre_newer") is not None and epoch or 0
        decade = max(eras, key=lambda d: (not again or d != epoch, d > newer, eras[d]), default=None)
        return decade, bool(decade) and sum(within(t, decade) for t in stock) >= target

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
        home, firm = decade_of_block(fixed, by_host, mine, stock, genre, done, target) if rules.get("one_decade") is not None else (None, False)
        mark = home
        if home and (genre, home) in s.scarce and not by_host:
            fit = take([], [t for t in mine + stock if s.decade(t) is None or within(t, home)], room)
            if done + len(fixed) + len(fit) < min(rules.least, most):
                home, firm = None, False  # a block of two decades is better than one of a single song
                for years in (10, 20):  # but rather of decades close to each other
                    close = [t for t in stock if abs((s.decade(t) or mark) - mark) <= years]
                    if done + len(fixed + mine + close) >= min(rules.least, most):
                        stock = close
                        break
        away: list[dict] = []  # of other decades, only good for the last song
        if home:
            if not moved:
                away = [t for t in fixed if not within(t, home)]
                fixed = [t for t in fixed if t not in away]
                target += len(away)
                room += len(away)
            away += [t for t in mine if not within(t, home)]
        chosen = take([], [t for t in mine if t not in away], room)
        strangers = [t for t in stock if home and not within(t, home)]
        stock = [t for t in stock if t not in strangers]
        if home and (genre, home) not in s.scarce:  # most songs are really of the decade, else its name would be wrong
            off = [t for t in stock if s.decade(t) not in (None, home)]
            few = (done + len(fixed) + target - 1) // 2 - sum(s.decade(t) not in (None, home) for t in (s.heard_block if done else []) + fixed + chosen)
            stock = [t for t in stock if t not in off[max(few, 0) :]]

        def fill_up(target: int) -> list[dict]:
            # The best song may be too fast or too modern for all others, then another one to begin with fills the block better.
            best: list[dict] = []
            for first in [[], *([t] for t in stock[1:])]:
                some = take(chosen, first + stock, target - len(chosen))
                best = max(best, some, key=len)
                if len(chosen) + len(best) >= target:
                    break
            if "order_banger" not in order_rules or not best or not moved and fixed:
                return best
            # As many songs, but those that let the block build up to its biggest hit.
            return max([best, *map(list, combinations(stock[:CHOICE], len(best)))], key=lambda some: climax(some, best))

        def climax(some: list[dict], best: list[dict]) -> tuple:
            """How well the block with these songs gets more popular from song to song, up to the biggest hit."""
            if some is not best and len(take(chosen, some, len(some))) < len(some):
                return (-1,)
            line = [popular(t) for t in ([s.current] if done and s.current else []) + fixed + arranged(chosen + some)]
            drops = sum(max(a - b, 0) for a, b in zip(line, line[1:], strict=False))
            return line[-1] >= max(line), sum((i + 1) * x for i, x in enumerate(line)) / len(line) - 3 * drops

        def whole() -> list[dict]:
            return fixed + arranged(chosen + fillers) if moved else arranged(fixed + chosen + fillers)

        def bridge(tracks: list[dict], strict: bool = True) -> dict | None:
            """The first song that can end the block although it is of another decade."""
            names = seen.union(*map(artist_names, block))
            tempos = [t["bpm"] for t in block if t.get("bpm")]
            fastest = max([*tempos, floor or 0]) if rules.rising else None
            for t in tracks:
                if rules.get("one_artist") is not None and artist_names(t) & names:
                    continue
                if not strict or fits(t, fastest, max(home, since or 0) if rules.modern else None, s.decade(t)):
                    return t
            return None

        last_one = None
        if away and len(chosen) < room:
            fillers = fill_up(target - 1)
            block = whole()
            if block or done:
                # With a decade set by the host older wishes would never get their turn otherwise.
                last_one = bridge(away) or (bridge(away, strict=False) if s.wanted else None)
        if not last_one:
            fillers = fill_up(target)
            block = whole()
            if not block and not done and away:
                last_one = away[0]  # nothing else of this genre, so the wish plays alone
            elif strangers and home and len(chosen) + len(fillers) == target - 1 and (block or done):
                following = s.decades.get(s.forced or (s.auto or [""])[0]) or s.wanted or home
                nearby = [t for t in strangers if abs((s.decade(t) or home) - home) <= 10]  # 90s after 70s would be a leap, not a bridge
                if last_one := bridge(sorted(nearby, key=lambda t: abs((s.decade(t) or home) - following))):
                    fillers.append(last_one)
        missing = target - len(chosen) - len(fillers) - (last_one is not None and last_one not in fillers)
        if search and missing > 0 and genre != "other":
            if block and len(stock) - len(fillers) >= ENOUGH:
                floor = max((t["bpm"] for t in block if t.get("bpm")), default=floor) if rules.rising else None
                since = max((s.decade(t) or 0 for t in block), default=0) or since if rules.modern else None
            needs.append(Need(genre, songs=missing, floor=floor, since=since, running=bool(done), decade=home if firm else None))
        if last_one:
            block = [*block, last_one]
        scarce = len(mine) > len(chosen) + (last_one in mine)
        last, total = start, done + len(block)
        for i, t in enumerate(block):
            why, place = [opening] if i == 0 and opening else [], []
            if t in fillers or t in fixed and not votes(t):
                famous = "song_known" in song_rules and s.fame(t) >= FAMOUS
                text = T("The Auto-DJ fills up the block with a very popular song" if famous else "The Auto-DJ fills up the block")
                why.append(join([text, t.get("hint")]))
            else:
                text = T("Wish from {name}, {votes}", name=t["by"], votes=count(t)) if t.get("by") else T("Suggestion of the Auto-DJ, {votes}", votes=count(t))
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
            if "order_banger" in order_rules and i == len(block) - 1 and i + done and t not in by_host and popular(t) >= max(map(popular, block + ([s.current] if done and s.current else []))):
                place.append(T("The biggest hit of the block comes last"))
            if t is last_one and s.decade(t) and len(block) + done > 1:
                place.append(T("Last song from the {decade}, as a bridge to the next block", decade=T(DECADES[str(s.decade(t))])))
            last = t.get("bpm") or last
            era = s.decade(t) or era
            out.append(t | {"pos": done + i + 1, "of": total, "why": why, "place": place, "opening": opening, "after": before if opening else None, "home": mark})
        used = {t["uri"] for t in block}
        wishes = [t for t in wishes if t["uri"] not in used]
        ideas = [t for t in ideas if t["uri"] not in used]
        played.extend([genre] * len(block))
        return len(block)

    genre, done, forced, auto = s.genre, s.count, s.forced, s.auto
    now[0] = genre
    # After the bridge, or once the host has set another decade, the block is over.
    now_era = s.decade(s.current) if s.current else None
    ended = rules.get("one_decade") is not None and s.era and (genre, s.era) not in s.scarce and now_era and not s.goal and not s.order and (not within(s.current, s.era) or s.wanted not in (None, s.era))
    if genre and done and not s.over and not ended and not forced and done < max(rules.most, s.goal):
        done += fill(genre, done, s.bpm, "", s.chosen, s.order)

    while len(out) < HORIZON:
        apart = rules.get("no_same_genre") is not None
        change = T("after {songs} of {genre}", songs=N(done, "{n} song", "{n} songs"), genre=T(GENRE_NAMES.get(genre, "")))
        before = change if genre and done else T("to start with")
        others = list(dict.fromkeys(t["genre"] for t in wishes if t["genre"] != genre or not apart))
        asked = bool(forced)
        last = out[-1] if out else s.current
        native = bool(last) and s.native(last)
        recent = rules.recent([*played, genre] if genre else played)
        fitting = [g for g in others if g not in recent and rules.suits_crowd(genre, g, native)]
        if not s.autodj:  # nobody can bridge the gap, and music is better than silence
            fitting = fitting or others
        waiting, others = len(others) - len(fitting), fitting
        if forced:
            new, reason = forced, T("The DJ chose {genre}", genre=T(GENRE_NAMES[forced]))
            forced = None
        elif others:
            tests = [(k, f) for k, f in genre_tests(rules, genre, wishes, played, s.dancers, None if s.wanted else epoch, s.decade) if f]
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
            if not auto or (apart and auto[0] == genre) or auto[0] in recent and not s.cramped:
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
            epoch = main_decade(out[-got:], s.decade) or epoch
            now[0] = genre
    return out, needs
