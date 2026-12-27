"""Tests for the planner, the rules and the party logic. No network, no model."""

import ast
import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import brain as brain_module
import genres as genres_module
import hits as hits_module
import lang
import music as music_module
import journal
import party as party_module
import push as push_module
import rules as rules_module
import tempo as tempo_module
from brain import Brain
from hits import PartyHits
from music import UserError, title_key
from party import Party
from plan import Need, Situation, make_plan
from rules import DEFAULT, Rules, set_country

lang.current.set("de")  # so the German texts are tested as well, LanguageTest looks at the others

DEFAULTS = [{"kind": r["kind"]} for r in DEFAULT if r["kind"] not in ("text", "late")]


def song(n, genre, bpm=None, votes=1, at=0, **more):
    wish = {"votes": [f"v{i}" for i in range(votes)], "at": at, "by": "Lea", "guest": "lea"} if votes else {}
    return {"uri": f"apple:{n}", "name": f"Song {n}", "artists": f"Artist {n}", "genre": genre, "bpm": bpm,
            "duration_ms": 200_000, "cover": None, "preview": None} | wish | more  # fmt: skip


def rules(*extra, without=()):
    return Rules([r for r in DEFAULTS if r["kind"] not in without] + list(extra))


def told(tracks):
    """The songs with all their reasons in words."""
    return [t | {"why": lang.tell(t["why"] + t["place"])} for t in tracks]


def plan(r=None, **kw):
    out, needs = make_plan(Situation(rules=r or rules(), **kw))
    return told(out), needs


def ids(tracks):
    return [int(t["uri"][6:]) for t in tracks]


class PlanTest(unittest.TestCase):
    def test_blocks_of_four_with_rising_tempo(self):
        wishes = [song(i, "rock", 150 - i) for i in range(6)] + [song(10 + i, "house", 120 + i) for i in range(4)]
        out, _ = plan(wishes=wishes, autodj=False)
        genres = [t["genre"] for t in out]
        self.assertEqual(genres[:4], ["rock"] * 4)
        self.assertEqual(genres[4:8], ["house"] * 4)
        self.assertEqual(genres[8:], ["rock"] * 2)
        tempos = [t["bpm"] for t in out]
        for i in (0, 4, 8):
            self.assertEqual(tempos[i : i + 4], sorted(tempos[i : i + 4]))
        self.assertEqual([(t["pos"], t["of"]) for t in out[:4]], [(1, 4), (2, 4), (3, 4), (4, 4)])

    def test_blocks_go_from_older_to_more_modern(self):
        def decade(t):
            return t.get("era")

        free = rules(without=("one_decade",))

        def songs(*eras, votes=1, first=1):
            return [song(first + i, "pop", bpm, votes=votes, era=era) for i, (era, bpm) in enumerate(eras)]

        out, _ = plan(free, wishes=songs((2010, 140), (1980, 120), (1980, 110), (1990, 130)), decade=decade)
        self.assertEqual(ids(out)[:4], [3, 2, 4, 1])
        self.assertIn("von den 80ern zu den 90ern", out[2]["why"][-1])
        # A song that is slower than an older one waits for the next block, others fill the gap.
        mark_oh, cascada, italo = songs((1990, 140), (2000, 127), (2000, 150))
        out, _ = plan(free, wishes=[mark_oh], ideas=songs((2000, 127), (2000, 150), votes=0, first=2), decade=decade)
        self.assertEqual(ids(out), [1, 3])
        out, _ = plan(free, genre="pop", count=1, bpm=140, current=mark_oh, wishes=[cascada, italo], decade=decade, autodj=False)
        self.assertEqual([(t["name"], t["pos"]) for t in out], [("Song 3", 2), ("Song 2", 1)])
        # A favourite that nothing can follow does not make the block short.
        ideas = [song(1, "pop", 170, 0, era=2020, fame=1), *songs((1990, 100), (1990, 180), (2000, 120), (2010, 180), votes=0, first=2)]
        out, _ = plan(free, forced="pop", ideas=ideas, decade=decade, fame=lambda t: t.get("fame", 0))
        self.assertEqual(len(out), 3)
        self.assertEqual([t["bpm"] for t in out], sorted(t["bpm"] for t in out))
        # With enough others at hand only songs that can follow the block are looked for.
        some = songs(*[(1970, 120 - i) for i in range(12)], votes=0, first=20)
        _, needs = plan(free, wishes=[song(1, "pop", 110, era=2000)], ideas=[{**t, "bpm": 150 - i} for i, t in enumerate(some)], decade=decade)
        self.assertEqual((needs[0].floor, needs[0].since), (110, 2000))
        # An older wish waits for the next block as well.
        now = song(9, "pop", 120, era=1990)
        out, needs = plan(free, genre="pop", count=1, bpm=120, current=now, wishes=songs((1980, 130), (2000, 125)), decade=decade)
        self.assertEqual(ids(out), [2])
        self.assertEqual((needs[0].since, needs[0].songs), (1990, 2))
        # The host outranks the rule, and songs added to a block planned ahead still go in the right place.
        some = songs((2010, 100), (1980, 100))
        out, _ = plan(free, genre="pop", count=1, current=now, wishes=some, order=["apple:1", "apple:2"], decade=decade)
        self.assertEqual(ids(out), [1, 2])
        some += [song(3, "pop", 90, era=1970)]
        out, _ = plan(free, wishes=some, later=[(["apple:2", "apple:1"], False)], decade=decade)
        self.assertEqual(ids(out), [3, 2, 1])
        out, _ = plan(rules(without=("order_modern", "one_decade")), wishes=some, decade=decade)
        self.assertEqual(ids(out)[0], 3)

    def test_biggest_hit_comes_last(self):
        def songs(*data, votes=0):
            return [song(i, "pop", bpm, votes, fame=fame) for i, (bpm, fame) in enumerate(data, 1)]

        fame = {"fame": lambda t: t.get("fame", 0)}
        # The four most popular songs would end with the weakest of them, others build up to the biggest hit.
        ideas = songs((100, 1.0), (110, 0.9), (120, 0.8), (130, 0.7), (90, 0.5), (92, 0.6), (95, 0.7))
        out, _ = plan(forced="pop", ideas=ideas, **fame)
        self.assertEqual(ids(out)[:4], [5, 6, 7, 1])
        self.assertIn("Der größte Hit des Blocks", out[3]["why"][-1])
        self.assertNotIn("größte Hit", " ".join(out[2]["why"]))
        self.assertEqual(ids(plan(rules(without=("order_banger",)), forced="pop", ideas=ideas, **fame)[0])[:4], [1, 2, 3, 4])
        # The rest of a running block, and it never costs a song.
        out, _ = plan(genre="pop", count=1, bpm=90, current=ideas[4], ideas=ideas[:4] + ideas[5:], **fame)
        self.assertEqual(ids(out)[:3], [6, 7, 1])
        self.assertEqual(ids(plan(forced="pop", ideas=ideas[:4], **fame)[0]), [1, 2, 3, 4])
        # With the same tempo popularity decides, and votes count as well.
        wishes = songs((100, 0.9), (100, 0.5), (100, 0.6), votes=1)
        wishes[1]["votes"] = ["a", "b", "c", "d"]
        self.assertEqual(ids(plan(wishes=wishes, autodj=False, **fame)[0]), [3, 1, 2])

    def test_one_decade_per_block(self):
        def songs(*eras, votes=1, first=1, genre="pop"):
            return [song(first + i, genre, 100 + i, votes=votes, era=era) for i, era in enumerate(eras)]

        def eras(**kw):
            out, needs = plan(decade=lambda t: t.get("era"), **kw)
            return [(t["era"], t["pos"]) for t in out], needs, out

        # Only the last song may be of another decade, here a wish. The others wait for the next block.
        got, _, out = eras(wishes=songs(1980, 1990, 2000) , ideas=songs(1980, 1980, 1980, 1990, votes=0, first=10), forced="pop")
        self.assertEqual(got[:4], [(1980, 1), (1980, 2), (1980, 3), (1990, 4)])
        self.assertIn("Brücke zum nächsten Block", out[3]["why"][-1])
        # Enough songs of the decade: no bridge needed. The Auto-DJ's decade goes before the most frequent one.
        ideas = songs(1980, 1980, 1980, 1980, 1980, 1990, 1990, 1990, 1990, votes=0)
        self.assertEqual({e for e, _ in eras(ideas=ideas, forced="pop")[0]}, {1980})
        self.assertEqual({e for e, _ in eras(ideas=ideas, forced="pop", decades={"pop": 1990})[0]}, {1990})
        self.assertEqual({e for e, _ in eras(ideas=ideas, forced="pop", decades={"pop": 1980}, wanted=1990)[0]}, {1990})
        # One song short: a later one ends the block, two short: more of the decade are looked for.
        self.assertEqual(eras(ideas=songs(1980, 1980, 1980, 2010, 1990, votes=0), forced="pop")[0], [(1980, 1), (1980, 2), (1980, 3), (1990, 4)])
        got, needs, _ = eras(ideas=songs(1970, 1970, 1970, 1990, votes=0), forced="pop")  # no leap over a decade
        self.assertEqual((got, needs[0].songs), ([(1970, 1), (1970, 2), (1970, 3)], 1))
        got, *_ = eras(ideas=songs(1970, 1980, 1980, 1980, 2010, 2010, votes=0), forced="pop", decades={"pop": 1970}, scarce={("pop", 1970)})
        self.assertEqual([e for e, _ in got], [1970, 1980, 1980, 1980])
        got, needs, _ = eras(ideas=songs(1980, 1980, 1990, 1990, votes=0), forced="pop", decades={"pop": 1980})
        self.assertEqual((got, needs[0].songs), ([(1980, 1), (1980, 2)], 2))
        # The running block goes on in its decade, and is over after the bridge.
        now = song(90, "pop", 90, era=1980)
        got, needs, _ = eras(genre="pop", count=1, current=now, era=1980, bpm=90, ideas=songs(1990, 1980, 1990, votes=0))
        self.assertEqual((got[0], needs[0].decade), ((1980, 2), 1980))
        got, *_ = eras(genre="pop", count=3, current=now | {"era": 1990}, era=1980, bpm=90, ideas=ideas, wishes=songs(1980, first=50, genre="latin"))
        self.assertEqual(got[0][1], 1)
        # With a decade of the host an older wish comes last, and it is not lost if there is nothing else.
        self.assertEqual(eras(wishes=songs(1970, first=50), ideas=ideas[:5], wanted=1980)[0][:4], [(1980, 1), (1980, 2), (1980, 3), (1970, 4)])
        self.assertEqual(eras(wishes=songs(1970), wanted=1980, autodj=False)[0], [(1970, 1)])

    def test_blocks_get_more_modern(self):
        def block(genre, era, first, votes=1):
            return [song(first + i, genre, 100 + i, votes=votes, era=era) for i in range(4)]

        def order(*blocks, r=None, **kw):
            now = song(90, "rock", era=1990)
            out, _ = plan(r or r_, genre="rock", count=4, current=now, era=1990, wishes=sum(blocks, []), decade=lambda t: t.get("era"), autodj=False, **kw)
            return [t["era"] for t in out if t["pos"] == 1]

        r_ = rules(without=("same_crowd", "genre_related", "genre_smooth"))
        old, new, latest = block("latin", 1970, 1, votes=3), block("pop", 2000, 11), block("disco", 2010, 21, votes=2)
        self.assertEqual(order(old, new), [2000, 1970])  # although it has fewer votes
        self.assertEqual(order(old, new, latest), [2010, 1970, 2000])  # after the latest one back in time, then newer again
        free = rules(without=("same_crowd", "genre_related", "genre_smooth", "genre_newer"))
        self.assertEqual(order(old, new, r=free), [1970, 2000])
        self.assertEqual(order(old, new, wanted=1990)[0], 1970)  # the host's decade makes it pointless
        self.assertEqual(order(block("pop", 1980, 1, votes=3)[:2] + block("pop", 2000, 11)), [2000, 1980])

    def test_votes_choose_genre_and_songs(self):
        wishes = [song(1, "rock", votes=1), song(2, "latin", votes=3, at=5)]
        wishes += [song(10 + i, "latin", votes=1, at=9) for i in range(4)]
        out, _ = plan(wishes=wishes, autodj=False)
        self.assertEqual(out[0]["genre"], "latin")
        self.assertIn(2, ids(out[:4]))
        self.assertIn("Meiste Stimmen", out[0]["why"][0])

    def test_rule_order_decides(self):
        wishes = [song(1, "rock", votes=1, at=1), song(2, "latin", votes=5, at=2)]
        r = rules(without=("genre_votes", "genre_oldest"))
        votes_first = Rules(r.items + [{"kind": "genre_votes"}, {"kind": "genre_oldest"}])
        age_first = Rules(r.items + [{"kind": "genre_oldest"}, {"kind": "genre_votes"}])
        self.assertEqual(plan(votes_first, wishes=wishes, autodj=False)[0][0]["genre"], "latin")
        self.assertEqual(plan(age_first, wishes=wishes, autodj=False)[0][0]["genre"], "rock")

    def test_order_by_votes(self):
        r = rules({"kind": "order_votes"}, without=("order_tempo", "order_banger", "order_votes"))
        out, _ = plan(r, wishes=[song(1, "rock", 100, 1), song(2, "rock", 140, 5)], autodj=False)
        self.assertEqual(ids(out), [2, 1])

    def test_related_genre_is_avoided(self):
        wishes = [song(1, "metal", votes=9), song(2, "house", votes=1)]
        out, _ = plan(rules(without=("same_crowd",)), genre="rock", count=4, wishes=wishes, autodj=False)
        self.assertEqual(out[0]["genre"], "house")
        self.assertIn("passen nicht direkt danach", out[0]["why"][0])

    def test_two_other_genres_in_between(self):
        r = rules(without=("same_crowd", "genre_related", "phase_waits"))
        kw = dict(genre="pop", count=4, played=["rock"] * 4 + ["pop"] * 4)
        ideas = [song(20 + i, "latin", 100 + i, votes=0) for i in range(4)]
        wishes = [song(i, "rock", votes=9) for i in range(4)]
        out, needs = plan(r, wishes=wishes, **kw)
        self.assertEqual((out, needs), ([], [Need(None, after="pop")]))  # rock was on just before pop
        out, _ = plan(r, wishes=wishes, ideas=ideas, auto=("latin", ""), **kw)
        self.assertEqual([t["genre"] for t in out], ["latin"] * 4 + ["rock"] * 4)
        out, _ = plan(r, wishes=wishes, autodj=False, **kw)  # nobody can bridge the gap
        self.assertEqual(out[0]["genre"], "rock")
        out, _ = plan(r, wishes=wishes, forced="rock", **kw)
        self.assertEqual(out[0]["genre"], "rock")
        ideas = [t | {"genre": "rock"} for t in ideas]
        self.assertEqual(plan(r, ideas=ideas, auto=("rock", ""), **kw), ([], [Need(None, after="pop")]))
        self.assertEqual(len(plan(r, ideas=ideas, auto=("rock", ""), cramped=True, **kw)[0]), 4)
        self.assertFalse({"rock", "pop"} & set(r.auto_genres("pop", kw["played"])[0]))
        r.phase = "couples"  # there two genres take turns
        self.assertIn("schlager", r.auto_genres("discofox", ["schlager"] * 4 + ["discofox"] * 4)[0])

    def test_never_the_same_genre_twice(self):
        wishes = [song(i, "rock") for i in range(5)]
        ideas = [song(20 + i, "latin", 100 + i, votes=0) for i in range(4)]
        out, _ = plan(rules(without=("same_crowd",)), genre="rock", count=4, wishes=wishes, ideas=ideas, auto=("latin", "Sommer."))
        self.assertEqual([t["genre"] for t in out], ["latin"] * 4 + ["rock"] * 4)
        ideas = ideas[:4]
        out, needs = plan(rules(without=("same_crowd",)), genre="rock", count=4, ideas=ideas, auto=("latin", ""))
        self.assertEqual((ids(out), needs), ([20, 21, 22, 23], []))  # nothing to choose until it plays
        out, needs = plan(rules(without=("same_crowd",)), genre="rock", count=4, wishes=wishes)
        self.assertEqual((out, needs), ([], [Need(None, after="rock")]))

    def test_fills_and_asks_for_more(self):
        out, needs = plan(genre="rock", count=1, bpm=120, wishes=[song(1, "rock", 130)], ideas=[song(2, "rock", 125, 0), song(3, "rock", 90, 0)])
        self.assertEqual(ids(out), [2, 1])
        self.assertEqual(needs[0], Need("rock", songs=1, floor=120))
        self.assertIn("Tempo steigt von 120 auf 125 BPM", out[0]["why"])

    def test_slow_wish_waits_for_next_block(self):
        wishes = [song(1, "rock", 90), song(2, "latin", 100), *(song(5 + i, "rock", 130 + i) for i in range(3))]
        out, _ = plan(genre="rock", count=1, bpm=120, wishes=wishes, autodj=False)
        self.assertEqual(ids(out), [5, 6, 7, 2, 1])

    def test_well_known_songs_first(self):
        ideas = [song(i, "rock", 100 + i, 0, fame=i / 10) for i in range(1, 9)]
        kw = {"ideas": ideas, "forced": "rock", "fame": lambda t: t.get("fame", 0)}
        out, _ = plan(**kw)
        self.assertEqual(ids(out), [5, 6, 7, 8])  # the best known, but still with rising tempo
        self.assertIn("sehr beliebten Song", out[-1]["why"][0])
        self.assertEqual(ids(plan(rules(without=("song_known", "order_banger")), **kw)[0]), [1, 2, 3, 4])
        wishes = [song(i, "rock", 100, at=i, fame=i / 10) for i in range(1, 7)] + [song(9, "rock", 100, votes=2)]
        out, _ = plan(wishes=wishes, autodj=False, fame=kw["fame"])
        self.assertEqual(set(ids(out[:4])), {9, 6, 5, 4})  # votes still count more

    def test_no_artist_twice_in_a_block(self):
        ideas = [
            song(1, "disco", 100, 0, artists="ABBA"), song(2, "disco", 101, 0, artists="ABBA"),
            song(3, "disco", 102, 0, artists="Mark Ronson", name="Uptown Funk (feat. Bruno Mars)"),
            song(4, "disco", 103, 0, artists="Silk Sonic, Bruno Mars & Anderson .Paak"), song(5, "disco", 104, 0),
        ]  # fmt: skip
        out, needs = plan(ideas=ideas, forced="disco")
        self.assertEqual((ids(out), needs[0].songs), ([1, 3, 5], 1))
        self.assertEqual(len(plan(rules(without=("one_artist",)), ideas=ideas, forced="disco")[0]), 4)
        out, _ = plan(genre="disco", count=1, ideas=ideas, artists={"abba"}, auto=("pop", ""))
        self.assertEqual(ids(out), [3, 5])
        out, _ = plan(genre="disco", count=1, ideas=ideas, artists={"abba"}, order=["apple:2"])
        self.assertEqual(ids(out)[0], 2)  # the host may
        wishes = [song(i, "disco", 100 + i, at=i, artists="ABBA") for i in (1, 2)] + [song(3, "rock", votes=1, at=3)]
        out, _ = plan(wishes=wishes, autodj=False)
        self.assertEqual([t["genre"] for t in out], ["disco", "rock", "disco"])  # the second one waits

    def test_next_genre_suits_the_dancers(self):
        r = rules()
        for before, genre, native, good in (
            ("rock", "schlager", True, False), ("schlager", "metal", True, False), ("metal", "schlager", False, False),
            ("pop", "schlager", True, True), ("pop", "schlager", False, False), ("schlager", "pop", False, True),
            ("disco", "schlager", False, True), ("rock", "pop", False, True), ("rock", "ballad", False, True), (None, "metal", False, True),
        ):  # fmt: skip
            self.assertEqual(r.suits_crowd(before, genre, native), good, (before, genre))
        for genre in set(rules_module.GENRE_NAMES) - rules_module.CALM - {"other"}:  # no dead ends
            self.assertTrue([g for g in rules_module.GENRE_NAMES if g != genre and r.suits_crowd(genre, g)], genre)
        wishes = [song(1, "schlager", votes=9), song(2, "pop", votes=1)]
        # Pop comes first despite fewer votes. If it is German, Schlager may follow.
        kw = {"genre": "rock", "count": 4, "wishes": wishes, "ideas": [song(i, "pop", votes=0) for i in (3, 4, 5)]}
        self.assertEqual([t["genre"] for t in plan(native=lambda t: True, **kw)[0]], ["pop"] * 4 + ["schlager"])
        out, needs = plan(**kw)
        self.assertEqual(([t["genre"] for t in out], needs), (["pop"] * 4, [Need(None, after="pop")]))
        self.assertEqual(out[0]["after"], "rock")
        # Without the Auto-DJ nobody can lead over.
        self.assertEqual(plan(genre="rock", count=4, wishes=wishes[:1], autodj=False)[0][0]["genre"], "schlager")

    def test_host_choice(self):
        ideas = [song(20 + i, "disco", votes=0) for i in range(4)]
        out, _ = plan(rules(without=("same_crowd",)), genre="rock", count=1, wishes=[song(1, "rock", votes=9)], ideas=ideas, forced="disco")
        self.assertEqual([t["genre"] for t in out], ["disco"] * 4 + ["rock"])
        _, needs = plan(rules(without=("same_crowd",)), genre="rock", count=1, forced="disco")
        self.assertEqual(needs[0].genre, "disco")


class DeezerTest(unittest.IsolatedAsyncioTestCase):
    async def test_free_search_when_the_exact_one_finds_nothing(self):
        def hit(artist, title, rank):
            return {"id": rank, "artist": {"name": artist}, "title": title, "rank": rank}

        brain = brain_module.Brain(None, rules())
        found = [hit("Tribute Band", "Levels", 900), hit("Avicii", "Levels (Radio Edit)", 700), hit("Avicii", "Wake Me Up", 800)]
        with mock.patch.object(brain, "_deezer_find", side_effect=lambda q: [] if "artist:" in q else found):
            self.assertEqual([f["id"] for f in await brain._deezer_search({"artists": "Avicii", "name": "Levels - Remastered"})], [700])

    async def test_drum_and_bass_keeps_its_fast_tempo(self):
        brain = brain_module.Brain(None, rules())
        tracks = [song(1, "dnb"), song(2, "dnb"), song(3, "hiphop"), song(4, "dnb")]
        brain.guessed = {tracks[3]["uri"]}
        brain.genres = {t["uri"]: t["genre"] for t in tracks}
        brain.bpm = {t["uri"]: bpm for t, bpm in zip(tracks, (87, 174, 172, 126), strict=True)}
        with mock.patch.object(brain, "_feel", mock.AsyncMock()):
            await brain.add_tempo(tracks)
        self.assertEqual([t["bpm"] for t in tracks], [174, 174, 86, 174])


class RulesTest(unittest.TestCase):
    def test_checks(self):
        for bad in ({"kind": "x"}, {"kind": "late", "params": {"from": "25:00"}},
                    {"kind": "text", "params": {"text": " "}}, {"kind": "block_max", "params": {"n": "4"}}, 5):  # fmt: skip
            with self.assertRaises(UserError):
                Rules([bad])
        with self.assertRaises(UserError):
            Rules([{"kind": "block_max"}, {"kind": "block_max"}])

    def test_lists_fit_together(self):
        names = set(rules_module.GENRE_NAMES)
        self.assertEqual(names, set(rules_module.GENRES))
        self.assertTrue(all(rules_module.GENRES.values()))
        for key, (_, about, genres) in rules_module.PHASES.items():
            self.assertLessEqual(set(genres), names, key)
            self.assertTrue(about or not key)
        pairs = rules_module.RELATED + rules_module.HARSH
        used = set().union(*pairs, rules_module.NICHE, rules_module.NOT_DANCED, rules_module.LEGACY.values())
        used |= {*brain_module.DEEZER_GENRES.values(), *brain_module.APPLE_GENRES.values()}
        self.assertLessEqual(used, names)
        self.assertTrue(all(len(p) == 2 for p in pairs))
        self.assertGreaterEqual(set(rules_module.SEARCHES), rules_module.NICHE)
        self.assertTrue(rules_module.close("swing", "ballroom") and not rules_module.close("rock", "ballroom"))
        self.assertFalse(rules_module.close("indie", "rock"))
        self.assertLessEqual(rules_module.QUIET_PHASES, set(rules_module.PHASES))

    def test_own_genres_behave_like_the_related_one(self):
        self.addCleanup(set_country, "DE")
        self.addCleanup(lambda: (genres_module.own.clear(), genres_module.edits.clear(), genres_module.apply("DE")))
        before = {t: json.dumps(getattr(rules_module, t), default=sorted) for t in genres_module.TABLES if t not in genres_module.SETS}
        for like in [g for g in genres_module.BUILT_IN["GENRE_NAMES"] if g != "other"]:
            genres_module.own["mine"] = genres_module.check({"name": "Meins", "like": like, "from": 1990, "to": 1980, "songs": ["A B", 3]}, "mine")
            genres_module.apply("DE")
            self.assertTrue(rules_module.related("mine", like))
            self.assertEqual(list(rules_module.GENRE_NAMES)[-2:], ["mine", "other"])
            self.assertEqual(rules_module.GENRE_ERAS["mine"], (1980, 1990))
            self.test_lists_fit_together()
            for key, (_, _, some) in rules_module.PHASES.items():
                self.assertEqual("mine" in some, like in some, key)
        self.assertEqual(rules_module.SEARCHES["mine"], ["A B"])
        self.assertTrue(rules_module.harsh("metal", "mine") == rules_module.harsh("metal", like))
        genres_module.own.clear()
        genres_module.apply("DE")
        self.assertEqual(before, {t: json.dumps(getattr(rules_module, t), default=sorted) for t in before})

    def test_discofox_is_for_couples(self):
        r = Rules([])
        r.phase = "couples"
        self.assertEqual([g for g in rules_module.GENRE_NAMES if r.suits_phase(g)], ["schlager", "discofox"])
        self.assertTrue(r.suits_crowd("discofox", "schlager"))  # they take turns, else there would be nothing left
        r.phase = "party"
        self.assertFalse(Rules([{"kind": "genre_related"}]).suits_crowd("discofox", "schlager"))
        self.addCleanup(genres_module.apply, "DE")
        genres_module.apply("US")
        self.assertIn("swing", rules_module.PHASES["couples"][2])
        genres_module.apply("DE")
        self.assertTrue(rules_module.close("schlager", "discofox"))
        self.assertFalse(rules_module.close("pop", "discofox"))  # only if the model names the song for it

    def test_new_wave_is_only_automatic_where_german_is_spoken(self):
        self.addCleanup(genres_module.apply, "DE")
        self.assertIn("ndw", Rules([]).auto_genres(None)[0])
        genres_module.apply("US")
        self.assertNotIn("ndw", Rules([]).auto_genres(None)[0])

    def test_niche_genres_need_a_reason(self):
        r = Rules([])
        self.assertFalse(rules_module.NICHE & set(r.auto_genres(None)[0]))
        self.assertIn("country", r.auto_genres(None, liked={"country"})[0])
        self.assertTrue(r.allowed("country"))  # wishes always work
        r.phase = "slow"
        self.assertIn("ballad", r.auto_genres(None)[0])

    def test_harder_only_late_and_only_sometimes(self):
        r = Rules([{"kind": "late"}])
        with mock.patch("rules.clock_now", return_value=22 * 60 + 30):
            self.assertEqual((r.allowed("metal"), r.opens("metal"), r.allowed("techno")), (False, "00:00", False))
        with mock.patch("rules.clock_now", return_value=60):
            self.assertTrue(r.allowed("metal"))
            options, late = r.auto_genres("pop", ["metal"] * 4 + ["pop"] * 4)
            self.assertFalse(late or {"metal", "techno", "ballermann"} & set(options))
            options, late = r.auto_genres("disco", ["metal"] * 4 + ["pop"] * 4 + ["disco"] * 4)
            self.assertEqual((set(options), late), ({"metal", "techno", "ballermann"}, True))

    def test_saved_in_order_and_safe_from_overwriting(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "rules.json"
            r = Rules(DEFAULTS, file)
            r.replace([{"kind": "genre_oldest"}, {"kind": "genre_votes", "on": False}], 1)
            again = Rules(file=file)
            self.assertEqual(again.items, r.items)
            self.assertEqual(again.order("genre"), ["genre_oldest"])
            with self.assertRaises(UserError):
                r.replace([], 1)


class MusicTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_key_is_tried_again(self):
        def answer(status):
            r = mock.AsyncMock(status=status)
            r.json.return_value = {"ok": 1}
            r.__aenter__.return_value = r
            return r

        http = mock.Mock()
        with mock.patch.object(music_module, "REJECTED_PAUSES", (0, 0)):
            http.get.side_effect = [answer(401), answer(200)]
            self.assertEqual(await music_module.Music(http)._get("https://x"), {"ok": 1})
            http.get.side_effect = [answer(401)] * 3
            with self.assertRaises(UserError):
                await music_module.Music(http)._get("https://x")


class BrainTest(unittest.TestCase):
    def test_decade_of_the_first_release(self):
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(None, rules())
        track = song(1, "pop") | {"year": "2003"}  # a compilation
        self.assertEqual((b.decade_of(track), b.decade_of(track, sure=True)), ("2000", ""))
        b.years["apple:1"] = 1983
        self.assertEqual(b.decade_of(track, sure=True), "1980")
        b.peaks, b.ranks = {"apple:1": 3, "apple:3": 0}, {"apple:1": 700_000, "apple:3": 0, "apple:4": 400_000}
        self.assertEqual([round(b.fame(song(i, "pop")), 2) for i in range(1, 5)], [0.8, 0.0, 0.0, 0.4])
        self.assertEqual([brain_module.hit_value(p) for p in (1, 7, 90, 400, 0, None, "1")], [10, 8, 2, 0, 0, 0, 0])
        b.languages = {"apple:1": "de", "apple:2": "es", "apple:3": "none"}
        fits = {k: [n for n in range(1, 5) if b.speaks(song(n, "pop"), k)] for k in ("de", "en", "int")}
        self.assertEqual(fits, {"de": [1, 3], "en": [3], "int": [2, 3]})
        b.years["apple:1"] = 2015  # the model is wrong, it was out by 2003
        self.assertEqual(b.decade_of(track), "2000")
        self.assertEqual(b.decade_of(song(2, "pop")), "")


class HitsTest(unittest.IsolatedAsyncioTestCase):
    async def test_party_playlists_count_more_than_charts(self):
        h = PartyHits(mock.Mock())
        lists = {str(i): [("Africa", "Toto")] + [("Wannabe", "Spice Girls")] * (i % 2) + [(f"Filler {i}", "X")] for i in range(70)}
        lists["copy"] = lists["1"]

        async def get(path, **_):
            if path == "search/playlist":
                return [{"id": i, "nb_tracks": 20} for i in lists]
            return [{"title": t, "artist": {"name": a}} for t, a in lists[path.split("/")[1]]]

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(hits_module, "HITS_FILE", Path(folder) / "h.json"):
            h._get = get
            await h.refresh("DE")
            again = PartyHits(None)
            await again.refresh("DE")  # from the file
            data = json.loads((Path(folder) / "h.json").read_text())
            del data["DE"]["lists"]["vibes"]  # saved before this phase existed
            (Path(folder) / "h.json").write_text(json.dumps(data))
            late = PartyHits(None)
            late._get = mock.AsyncMock(side_effect=get)
            await late.refresh("DE")
            self.assertEqual((set(late.lists), late.at), (set(h.lists), h.at))
            self.assertEqual({c.kwargs["q"] for c in late._get.await_args_list if "q" in c.kwargs}, set(hits_module.MOMENTS["vibes"][1]))
        for x in (h, again):
            self.assertEqual(x.count({"name": "Africa (Remastered)", "artists": "Toto"}, "party"), (70, 70))
            self.assertEqual(x.count({"name": "Wannabe", "artists": "The Spice Girls & Guest"}, "party")[0], 35)
            self.assertEqual(x.count({"name": "Africa", "artists": "Weezer"}, "party")[0], 0)
        self.assertEqual([h.moment(p) for p in ("", "party", "honour", "dinner", "kids")], ["party", "party", "honour", "quiet", "kids"])
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(None, rules())
        radio, party = song(1, "pop", name="Flowers", artists="Miley"), song(2, "pop", name="Africa", artists="Toto")
        b.peaks = {"apple:1": 1, "apple:2": 50}
        self.assertGreater(b.fame(radio), b.fame(party))
        b.hits = h
        self.assertGreater(b.fame(party), b.fame(radio))


class MoodTest(unittest.IsolatedAsyncioTestCase):
    async def test_slow_songs_at_double_tempo(self):
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(None, rules())
            b.bpm = {f"apple:{n}": bpm for n, bpm in enumerate((140, 140, 96, 190, 140, 170, 170))}
            b.genres = {"apple:5": "pop", "apple:6": "hiphop"}
            b._save = mock.Mock()
            b.moods = {"apple:0": "sad", "apple:1": "happy", "apple:2": "calm", "apple:3": "happy", "apple:5": "happy", "apple:6": "happy"}
            b._lyrics, b.ask = mock.AsyncMock(return_value=None), mock.AsyncMock(return_value={"songs": [{"i": 0, "mood": "calm"}]})
            tracks = [song(n, "pop") for n in range(7)] + [song(1, "ballad")]
            await b.add_tempo(tracks)
        self.assertEqual([t["bpm"] for t in tracks], [70, 140, 96, 95, 70, 170, 85, 70])
        self.assertEqual(b.vague, {"apple:4"})  # judged again after a restart, with lyrics

    async def test_asks_again_after_an_unusable_answer(self):
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(mock.MagicMock(), rules())
        said = b.http.post.return_value.__aenter__ = mock.AsyncMock()
        with mock.patch.multiple(brain_module, LLM_BASE_URL="http://model", LLM_MODEL="qwen"):
            for contents, answer, calls in (
                (["Let me think", 'Here: {"a": 1} Done.'], {"a": 1}, 2), ([None, ""], {}, 2), (['{"a": 2}'], {"a": 2}, 1), ([TimeoutError()], {}, 1),
            ):  # fmt: skip
                said.reset_mock()
                said.side_effect = [c if isinstance(c, Exception) else mock.Mock(json=mock.AsyncMock(return_value={"choices": [{"message": {"content": c}}]})) for c in contents]
                self.assertEqual((await b.ask("?"), said.await_count), (answer, calls))
            self.assertEqual(b.http.post.call_args_list[1].kwargs["json"]["chat_template_kwargs"], {"enable_thinking": False})

    async def test_tempo_from_deezer_then_preview_then_model(self):
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(None, rules())
        b._feel, b._save = mock.AsyncMock(), mock.Mock()
        b._deezer_tempo = mock.AsyncMock(side_effect=lambda t: 124 if t["uri"] == "apple:0" else None)
        b.http = mock.Mock()
        answer = mock.Mock(read=mock.AsyncMock(return_value=b"audio"))
        b.http.get.return_value.__aenter__ = mock.AsyncMock(return_value=answer)
        b.http.get.return_value.__aexit__ = mock.AsyncMock(return_value=False)
        b.ask = mock.AsyncMock(return_value={"songs": [{"i": 0, "bpm": 99}]})
        tracks = [song(0, "pop", preview="x"), song(1, "pop", preview="x"), song(2, "pop")]
        with mock.patch.object(tempo_module, "measure", mock.AsyncMock(return_value=101.5)) as measure:
            await b.add_tempo(tracks)
        self.assertEqual([(t["bpm"], t["bpm_guess"]) for t in tracks], [(124, False), (101.5, False), (99, True)])
        measure.assert_awaited_once()  # only what the database does not know

    async def test_deezer_knows_the_tempo_of_another_release(self):
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(mock.Mock(), rules())
        b._deezer_find = mock.AsyncMock(return_value=[
            {"id": 1, "title": "Song (Club Remix)", "duration": 200, "rank": 5}, {"id": 2, "title": "Song", "duration": 230, "rank": 9},
            {"id": 3, "title": "Song", "duration": 201, "rank": 1},
        ])  # fmt: skip
        listed = {"isrc:X": 0, 1: 150, 2: 120, 3: 119}
        b.http.get.side_effect = lambda url: mock.Mock(
            __aenter__=mock.AsyncMock(return_value=mock.Mock(json=mock.AsyncMock(return_value={"bpm": listed[int(k) if (k := url.split("/")[-1]).isdigit() else k]}))),
            __aexit__=mock.AsyncMock(return_value=False),
        )
        self.assertEqual(await b._deezer_tempo(song(1, "pop", isrc="X")), 119)
        self.assertEqual(b.ranks["apple:1"], 9)

    def test_measures_the_beat(self):
        rng = tempo_module.np.random.default_rng(1)
        for bpm in (92, 124, 150):
            sound = rng.normal(0, 0.01, tempo_module.RATE * 30)
            for at in tempo_module.np.arange(0, 29, 60 / bpm):
                n = int(at * tempo_module.RATE)
                sound[n : n + 2000] += rng.normal(0, 0.5, 2000) * tempo_module.np.linspace(1, 0, 2000)
            self.assertAlmostEqual(tempo_module.tempo(sound), bpm, delta=1.5)
        self.assertIsNone(tempo_module.tempo(tempo_module.np.zeros(tempo_module.RATE * 30)))

    async def test_new_guests_change_what_suits(self):
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(None, rules())
        b.rules.phase = "honour"
        waltz, ballad = song(1, "pop"), song(2, "pop")

        def verdict(*fits):
            b.ask = mock.AsyncMock(return_value={"songs": [{"i": i, "fits": f} for i, f in enumerate(fits)]})

        b.set_guests([1982, 1984])
        verdict(False, True)
        self.assertTrue(await b.regard_guests([waltz, ballad]))
        self.assertEqual(b.unfit, {("honour", "apple:1")})
        b.set_guests([1982, 1984, 1986])  # the same generation
        self.assertFalse(await b.regard_guests([waltz, ballad]))
        b.set_guests([1982, 1984, 1950, 1952, 1955])
        verdict(True, True)
        self.assertTrue(await b.regard_guests([waltz, ballad]))
        self.assertIn("60% until 1959", b.ask.await_args.args[0])
        self.assertEqual(b.unfit, set())

    async def test_lyrics_service_is_not_flooded(self):
        http = mock.Mock()
        http.get.return_value.__aenter__ = mock.AsyncMock(return_value=mock.Mock(status=429, headers={"Retry-After": "20"}))
        http.get.return_value.__aexit__ = mock.AsyncMock(return_value=False)
        with mock.patch.object(brain_module, "GENRES_FILE", Path("/nonexistent")):
            b = Brain(http, rules())
        self.assertEqual([await b._lyrics(song(n, "pop")) for n in range(3)], [None] * 3)
        self.assertEqual(http.get.call_count, 1)


class FakeMusic:
    full, known, http = True, {}, None

    def hits(self):
        return []

    async def search(self, query, patient=False):
        return []

    async def charts(self, country):
        return []

    async def playlists(self, queries, genre="", decade=""):
        return []


class FakeBrain:
    occasion, genres, originals = "", {}, {}
    years, languages, peaks, ranks, moods, unfit, vetted, guests = {}, {}, {}, {}, {}, set(), set(), []
    set_guests = Brain.set_guests
    hits = PartyHits(None)

    def set_country(self, country):
        self.country = country

    def decade_of(self, track, sure=False):
        return track.get("decade", "")

    def shares(self):
        return [0] * 6

    async def classify(self, tracks):
        return [t.get("genre", "other") for t in tracks]

    def speaks(self, track, language):
        return track.get("language") == language

    def fame(self, track):
        return track.get("fame", 0)

    async def objection(self, track, genre):
        return None

    async def add_tempo(self, tracks):
        pass

    async def vet(self, tracks):
        pass

    def party_hit(self, track):
        return track.get("fame", 0) > 0.9

    def unheard(self, track):
        return self.ranks.get(track["uri"], 10**6) < brain_module.OBSCURE

    def year_of(self, track, sure=False):
        return self.years.get(track["uri"])

    async def suggest(self, *_):
        return []

    async def next_genre(self, options, *_):
        self.options = options
        return options[0], "passt", "", ""


class FakePlayer:
    closed = False

    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)

    async def close(self):
        self.closed = True


class PartyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name in ("PARTY_FILE", "SETTINGS_FILE"):
            patch = mock.patch.object(party_module, name, Path(folder.name) / name)
            patch.start()
            self.addCleanup(patch.stop)
        self.make()
        self.party.join("lea", " Lea ", 1985, ["rock"])
        self.party.join("tom", "Tom", 2001, ["rock"])

    def make(self, *extra):
        self.party = Party(FakeMusic(), FakeBrain(), rules(*extra))
        return self.party

    async def online(self):
        self.player = FakePlayer()
        await self.party.connect(self.player)

    async def test_wish_vote_play(self):
        p = self.party
        await p.wish(song(1, "rock"), "lea")
        await p.wish(song(2, "latin"), "lea")
        self.assertEqual(await p.wish(song(2, "latin"), "tom"), {"voted": True, "uri": "apple:2"})
        with self.assertRaises(UserError):
            await p.wish(song(2, "latin"), "tom")
        await self.online()
        await p.tick()
        self.assertEqual(p.current["uri"], "apple:2")
        self.assertEqual(self.player.sent[-1]["cmd"], "play")
        await p.report({"type": "ended", "serial": p.serial - 1})  # late report, ignored
        self.assertEqual(p.current["uri"], "apple:2")
        await p.report({"type": "ended", "serial": p.serial})
        self.assertEqual(p.current["uri"], "apple:1")
        with self.assertRaises(UserError):
            await p.wish(song(2, "latin"), "tom")  # no title twice

    async def test_guests_are_counted_by_year(self):
        self.assertEqual(self.party.brain.guests, [0, 0, 0, 1, 0, 1])
        for year in (None, 85, 3000, "1985"):
            with self.assertRaises(UserError):
                self.party.join("x", "X", year, ["rock"])
        self.assertEqual(Party(FakeMusic(), FakeBrain(), rules()).brain.guests, [0, 0, 0, 1, 0, 1])

    async def test_no_silence_after_rules_changed(self):
        await self.online()
        self.party.ideas = [song(1, "rock", votes=0), song(2, "rock", votes=0)]
        self.party.auto = ("rock", "")
        await self.party.tick()
        self.party.forget_ideas()
        await self.party.report({"type": "ended", "serial": self.party.serial})
        self.assertEqual(self.party.current["uri"], "apple:2")

    async def test_phase_guides_genres_and_wishes(self):
        await self.party.configure({"phase": "dinner", "occasion": "Hochzeit", "title": "wird 40"})
        self.assertEqual(self.party.brain.occasion, "Wedding, wird 40")  # stored in English, whoever chose it
        self.assertEqual(set(self.party.rules.auto_genres(None)[0]), {"dinner", "easy", "soul", "classic"})
        await self.party.wish(song(1, "rock"), "lea")
        self.assertEqual(self.party.state()["waiting"][0]["why"], ["Rock wartet auf eine passende Phase, gerade ist „Essen“"])
        await self.party.configure({"phase": "party"})
        self.assertEqual(ids(self.party.state()["upcoming"]), [1])
        with self.assertRaises(UserError):
            await self.party.configure({"phase": "nonsense"})
        self.assertEqual(Party(FakeMusic(), FakeBrain(), rules()).rules.phase, "party")
        file = party_module.SETTINGS_FILE  # a phase of an earlier version must not cost the other settings
        file.write_text(json.dumps(json.loads(file.read_text()) | {"phase": "coffee"}))
        self.assertEqual({k: Party(FakeMusic(), FakeBrain(), rules()).settings[k] for k in ("phase", "occasion")}, {"phase": "", "occasion": "Wedding"})
        self.assertTrue(all(any(g in genres for _, _, genres in rules_module.PHASES.values()) for g in ("classic", "dinner", "easy", "film")))

    async def test_decade_guides_the_auto_dj_only(self):
        p = self.party
        await p.configure({"decade": "1980", "phase": "party"})
        p.ideas = [song(1, "rock", votes=0, decade="1990"), song(2, "rock", votes=0, decade="1980")]
        p.auto = ("rock", "")
        self.assertEqual(ids(p.plan()[0]), [2])
        await p.wish(song(3, "rock", decade="2010"), "lea")  # guests may wish for any decade
        self.assertEqual(set(ids(p.plan()[0])), {2, 3})
        with mock.patch.object(FakeBrain, "suggest", mock.AsyncMock(return_value=[])) as suggest:
            await p._find(Need("rock", songs=1))
        self.assertEqual(suggest.await_args.args[-5:], ("1980", "", {}, None, []))
        await p._choose_genre("rock")
        with self.assertRaises(UserError):
            await p.configure({"decade": "1985"})
        self.assertEqual(Party(FakeMusic(), FakeBrain(), rules()).settings["decade"], "1980")
        await p.configure({"decade": ""})
        p.rules = rules(without=("guest_taste", "genre_newer"))  # else pop would be the only genre left
        p.rules.phase = "party"
        with mock.patch.object(FakeBrain, "next_genre", mock.AsyncMock(return_value=("pop", "Alle singen mit.", "1990", "de"))):
            await p._choose_genre("rock")
        self.assertEqual((p.focus, lang.tell(p.auto[1])), ({"pop": ("1990", "de")}, "Auto-DJ: Alle singen mit. Schwerpunkt 90er, Deutsch"))

    async def test_no_oldies_while_warming_up(self):
        p = self.party
        await p.configure({"phase": "warmup"})
        self.assertFalse({"disco", "ndw", "swing"} & set(p.rules.auto_genres(None)[0]))
        await p.configure({"phase": "arrival"})
        self.assertNotIn("disco", p.rules.auto_genres(None)[0])
        self.assertEqual((p._earliest(), p._earliest("disco")), (1990, 0))
        await p.configure({"phase": "warmup"})
        old, new, unknown = (song(i, "pop", votes=0) for i in (1, 2, 3))
        with mock.patch.object(FakeBrain, "years", {"apple:1": 1983, "apple:2": 1997}):
            self.assertEqual([p._suits(t, "pop") for t in (old, new, unknown)], [False, True, True])
            self.assertEqual(min(p._eras()), "1990")
            self.assertTrue(p._suits(old | {"votes": ["lea"]}, "pop"))  # guests may wish for it
            with mock.patch.object(FakeBrain, "suggest", mock.AsyncMock(return_value=[])) as suggest:
                await p._find(Need("pop", songs=1))
            self.assertEqual(suggest.await_args.args[-2], 1990)
            self.assertTrue(p._suits(old | {"genre": "disco"}, "disco"))  # only if the host insists on it
            await p.configure({"phase": "party"})
            self.assertTrue(p._suits(old, "pop"))
            await p.configure({"phase": "warmup"})
            p.rules = rules(without=("warmup_modern",))
            p.rules.phase = "warmup"
            self.assertTrue(p._suits(old, "pop"))

    async def test_nothing_hard_before_the_dancing(self):
        p = self.party
        p.rules = rules(without=("phase_waits",))
        hard, filed_as_pop, soft = song(1, "metal"), song(2, "pop", votes=0, apple_genre="Rock"), song(3, "pop", votes=0, apple_genre="Pop")
        for phase in ("arrival", "dinner", "vibes"):
            await p.configure({"phase": phase})
            self.assertFalse({"rock", "metal", "indie"} & set(p.rules.auto_genres(None)[0]), phase)
            self.assertTrue(p.rules.off_phase("metal"))
            self.assertEqual([p._suits(t) for t in (filed_as_pop, soft)], [False, True])
            p.wishes, p.ideas, p.spare = [hard], [], []
            p.history = [song(9, "pop", at=1)]
            self.assertNotIn(1, ids(p.plan()[0]))  # not even to fill a gap
            p.history = []
        await p.configure({"phase": "party"})
        self.assertTrue(p._suits(filed_as_pop) and not p.rules.off_phase("metal"))
        self.assertIn(1, ids(p.plan()[0]))

    async def test_no_oldies_for_couples(self):
        p = self.party
        p.rules = rules(without=("genre_since",))
        await p.configure({"phase": "couples"})
        p.guests = {}
        self.assertEqual(p._earliest("schlager"), 1990)
        p.guests = {str(y): {"name": "x", "year": y} for y in (1960, 1984, 1986)}
        self.assertEqual((p._earliest("schlager"), p._earliest("rock"), p._earliest("swing")), (1994, 0, 0))
        old, new = (song(i, "schlager", votes=0) for i in (1, 2))
        with mock.patch.object(FakeBrain, "years", {"apple:1": 1978, "apple:2": 1996}), mock.patch.object(FakeBrain, "ranks", {"apple:1": 10**6}):
            self.assertEqual([p._suits(t, "schlager") for t in (old, new)], [False, True])  # not even if it is timeless
            self.assertTrue(p._suits(old | {"votes": ["lea"]}, "schlager"))
        self.assertEqual(min(p._eras()), "1990")
        p.guests = {"a": {"name": "x", "year": 2012}}
        self.assertEqual(p._earliest("discofox"), 2010)
        await p.configure({"decade": "1970"})
        self.assertEqual(p._earliest("schlager"), 0)

    async def test_schlager_only_from_2000_on(self):
        p = self.party
        p.guests = {}
        p.rules = rules(*(r for r in DEFAULT if r["kind"] == "genre_since"), without=("genre_since",))
        old, new = (song(i, "schlager", votes=0) for i in (1, 2))
        with mock.patch.object(FakeBrain, "years", {"apple:1": 1999, "apple:2": 2001}), mock.patch.object(FakeBrain, "ranks", {"apple:1": 10**6}):
            for phase in ("party", "couples", ""):
                await p.configure({"phase": phase})
                self.assertGreaterEqual(p._earliest("schlager"), 2000)
                self.assertEqual([p._suits(t, "schlager") for t in (old, new)], [False, True], phase)
                self.assertGreaterEqual(p._pick_decade("schlager"), "2000")
            self.assertTrue(p._suits(old | {"votes": ["lea"]}, "schlager"))  # guests may wish for it
            self.assertTrue(p._suits(old | {"genre": "pop"}, "pop"))
            self.assertIn("Schlager spielt der Auto-DJ erst ab 2000", json.dumps(lang.speak("de", p.facts(new, "", None)), ensure_ascii=False))
        await p.configure({"phase": "party"})
        self.assertEqual([p._earliest(g) for g in ("discofox", "ballermann", "pop")], [1990, 1990, 0])
        await p.configure({"decade": "1970"})
        self.assertEqual(p._earliest("schlager"), 0)

    async def test_good_vibes_save_the_biggest_hits(self):
        p = self.party
        h = PartyHits(None)
        lists = {
            "party": (100, {"macarena": {"losdelrio": 80}, "waves": {"mrprobz": 5}, "getbusy": {"seanpaul": 14}}),
            "vibes": (50, {"macarena": {"losdelrio": 20}, "waves": {"mrprobz": 30}, "getbusy": {"seanpaul": 2}}),
        }
        h._use({"country": "DE", "at": 1, "lists": lists})
        big, light = song(1, "pop", votes=0, name="Macarena", artists="Los Del Rio"), song(2, "pop", votes=0, name="Waves", artists="Mr. Probz")
        with mock.patch.object(FakeBrain, "hits", h):
            await p.configure({"phase": "vibes"})
            p.rules.get("save_hits")["n"] = 1
            self.assertEqual([p._suits(t, "pop") for t in (big, light)], [False, True])
            peak, unknown = song(3, "pop", votes=0, name="Get Busy", artists="Sean Paul"), song(4, "pop", votes=0, name="B-Side", artists="Nobody")
            self.assertEqual([p._suits(t, "pop") for t in (peak, unknown)], [False, False])  # one for peak time, one in no summer playlist
            self.assertEqual(p._choices("pop", set()), ["mrprobz: waves"])
            self.assertTrue(p._suits(big | {"votes": ["lea"]}, "pop"))  # guests may wish for it
            await p.configure({"phase": "party"})
            self.assertTrue(p._suits(big, "pop"))
            p.rules = rules(without=("save_hits",))
            p.rules.phase = "vibes"
            self.assertTrue(p._suits(big, "pop"))

    async def test_language_guides_the_auto_dj_only(self):
        p = self.party
        p.rules = rules(without=("same_crowd", "no_same_genre"))
        await p.configure({"language": "de"})
        p.ideas = [song(1, "rock", votes=0, language="en"), song(2, "rock", votes=0, language="de")]
        p.auto = ("rock", "")
        self.assertEqual(ids(p.plan()[0]), [2])
        await p.wish(song(3, "rock", language="en"), "lea")
        self.assertEqual(set(ids(p.plan()[0])), {2, 3})
        await p._choose_genre("disco")
        await p.configure({"language": "en"})
        await p._choose_genre("disco")
        self.assertEqual(p.auto[0], "rock")  # the only one left that guests dance to
        with self.assertRaises(UserError):
            await p.configure({"language": "xx"})
        await p.configure({"language": ""})
        self.assertTrue(p._suits(song(5, "rock", votes=0)))

    async def test_everything_can_be_automatic(self):
        p = self.party
        p.change_genre("disco")
        p.change_genre("")
        self.assertEqual((p.forced, p.chosen), (None, None))
        await p.configure({"phase": "", "decade": "", "occasion": "", "country": ""})
        self.assertEqual(p.brain.country, party_module.HOME)

    async def test_former_genres_are_converted(self):
        p = self.party
        p.guests["lea"]["genres"] = ["pop80s", "pop", "oldies", "german"]
        p.wishes, p.history = [song(1, "pop90s")], [song(2, "oldies") | {"at": time.time()}]
        p.save()
        again = Party(FakeMusic(), FakeBrain(), rules())
        self.assertEqual(again.guests["lea"]["genres"], ["pop", "swing"])
        self.assertEqual((again.wishes[0]["genre"], again.history[0]["genre"]), ("pop", "swing"))
        r = Rules([{"kind": "block_genres", "params": {"genres": ["pop80s", "oldies"]}}])
        self.assertEqual(r.items[0]["params"]["genres"], ["pop", "swing"])

    async def test_country_changes_genres(self):
        self.addCleanup(set_country, "DE")
        await self.party.configure({"country": "IT"})
        self.assertEqual((self.party.brain.country, self.party.state()["genres"]["schlager"]), ("IT", "Volkstümliche Tanzhits"))
        with self.assertRaises(UserError):
            await self.party.configure({"country": "XX"})
        await self.party.configure({"country": "DE"})
        self.assertEqual(self.party.state()["genres"]["schlager"], "Schlager")

    async def test_versions(self):
        album = song(1, "rock", artists="Queen", name="Radio Ga Ga", duration_ms=343_000)
        radio = song(2, "rock", artists="Queen", name="Radio Ga Ga (Single Version)", duration_ms=240_000)
        live = song(3, "rock", artists="Queen", name="Radio Ga Ga (Live at Wembley)")
        opus = song(4, "pop", artists="Opus", name="Live Is Life")
        self.assertEqual(ids(self.party.arrange([live, album, opus])), [1, 4, 3])
        self.assertTrue(self.party._usable(opus))
        self.assertFalse(self.party._usable(live))
        with mock.patch.object(FakeMusic, "search", mock.AsyncMock(return_value=[live, radio])) as search:
            self.assertEqual((await self.party.wish(album, "lea"))["name"], "Radio Ga Ga (Single Version)")
            self.assertEqual(await self.party.best_version(opus), opus)  # short enough, no search
        self.assertEqual(search.await_count, 1)
        self.party.rules = rules(without=("version_radio",))
        self.assertEqual(await self.party.best_version(album), album)

    async def test_no_excerpts_from_dj_mixes(self):
        p = self.party
        mixed = song(1, "house", artists="Daft Punk", name="Get Lucky (feat. Pharrell Williams) [Mixed]")
        whole = song(2, "house", artists="Daft Punk", name="Get Lucky (feat. Pharrell Williams)")
        stones = song(3, "rock", artists="The Rolling Stones", name="Mixed Emotions (Remastered 2009)")
        self.assertEqual([p._usable(t) for t in (mixed, whole, stones)], [False, True, True])
        self.assertEqual(ids(p.arrange([mixed, stones, whole])), [3, 2, 1])
        with mock.patch.object(FakeMusic, "search", mock.AsyncMock(return_value=[mixed, whole])):
            self.assertEqual((await p.best_version(mixed))["uri"], "apple:2")
        with mock.patch.object(FakeMusic, "search", mock.AsyncMock(return_value=[mixed])):
            self.assertEqual(await p.best_version(mixed), mixed)  # there is no other
        p.rules = rules(without=("version_mixed",))
        self.assertTrue(p._usable(mixed))

    async def test_limits(self):
        for i in range(3):
            await self.party.wish(song(i, "rock"), "lea")
        with self.assertRaises(UserError):
            await self.party.wish(song(9, "rock"), "lea")
        with self.assertRaises(UserError):
            await self.party.wish(song(9, "rock"), "stranger")
        self.party.remove("apple:0", "tom")
        self.assertEqual(len(self.party.wishes), 3)
        self.party.remove("apple:0", "lea")
        self.assertEqual(len(self.party.wishes), 2)

    async def test_blocklist_and_explicit(self):
        self.make({"kind": "block_words", "params": {"words": ["Artist 1"]}}, {"kind": "explicit"}).join("lea", "Lea", 1985, ["rock"])
        for bad in (song(1, "rock"), song(2, "rock", explicit=True)):
            with self.assertRaises(UserError):
                await self.party.wish(bad, "lea")
        await self.party.wish(song(11, "rock"), "lea")  # "Artist 11" is someone else

    async def test_discofox_needs_the_right_tempo(self):
        p = self.make()
        self.assertEqual([p._suits(song(n, "discofox", bpm, votes=0)) for n, bpm in enumerate((None, 90, 120, 160))], [True, False, True, False])
        slow = song(5, "schlager", 75, votes=0)
        self.assertTrue(p._suits(slow))
        p.rules.phase = "couples"
        self.assertFalse(p._suits(slow))

    async def test_only_songs_from_party_playlists(self):
        p, hits = self.make(), PartyHits(None)
        known, unknown = song(1, "pop", votes=0), song(2, "pop", votes=0)
        with mock.patch.object(FakeBrain, "hits", hits):
            self.assertTrue(p._suits(unknown))  # nothing is counted yet
            hits._use({"country": "DE", "at": 0, "lists": {"party": (300, {title_key("Song 1"): {"artist1": 1}})}})
            self.assertTrue(p._suits(known))
            self.assertFalse(p._suits(unknown))
            self.assertTrue(p._suits(unknown | {"votes": ["lea"]}))  # guests may wish for anything
            self.assertTrue(p._suits(unknown, "country"))
            for phase, fine in (("party", False), ("dinner", True)):
                p.rules.phase = phase
                self.assertEqual(p._suits(unknown), fine)

    def test_playlists_name_artists_in_other_ways(self):
        hits = PartyHits(None)
        hits._use({"country": "DE", "at": 0, "lists": {"party": (300, {title_key("Prayer in C"): {"robinschulz": 4, "abc": 2}})}})
        self.assertEqual(hits.count({"artists": "Lilly Wood & The Prick and Robin Schulz", "name": "Prayer in C"}, "party")[0], 4)

    async def test_far_right_artists_never_play(self):
        self.make().join("lea", "Lea", 1985, ["rock"])
        for bad in (song(1, "pop", artists="LANDSER"), song(2, "pop", artists="A, Stahlgewitter"), song(3, "pop", name="Lied (feat. Sturmwehr)")):
            self.assertIsNotNone(self.party.forbidden(bad))
            self.assertFalse(self.party._welcome(bad))  # neither does the Auto-DJ suggest it
            with self.assertRaises(UserError):
                await self.party.wish(bad, "lea")
        self.assertIsNone(self.party.forbidden(song(4, "rock", name="Endstufe")))

    def test_genres_are_sorted_by_name(self):
        names = list(genres_module.sorted_names().values())
        self.assertEqual(names[-1], "Sonstiges")
        self.assertEqual(names[:-1], sorted(names[:-1], key=str.casefold))

    async def test_count_follows_blocks_and_survives_restart(self):
        await self.online()
        for i in range(3):
            await self.party.wish(song(i, "rock"))
        await self.party.tick()
        await self.party.skip()
        self.assertEqual(self.party.count, 2)
        again = Party(FakeMusic(), FakeBrain(), rules())
        self.assertEqual((again.count, again.current["uri"], len(again.wishes)), (2, self.party.current["uri"], 1))

    async def test_unplayable_songs_are_retried_slowly(self):
        await self.online()
        for i in range(6):
            await self.party.wish(song(i, "rock"))
        await self.party.tick()
        for _ in range(3):
            await self.party.report({"type": "failed", "serial": self.party.serial, "error": "x"})
        await self.party.tick()
        self.assertEqual((self.party.paused, len(self.party.history)), (False, 3))
        self.party.retry_at = time.monotonic() - 1
        await self.party.tick()
        self.assertEqual(len(self.party.history), 4)

    async def test_next_song_is_loaded_beforehand(self):
        await self.online()
        for i in range(2):
            await self.party.wish(song(i, "rock", bpm=100 + i))
        await self.party.tick()

        def prepared():
            return [m["song"]["uri"] for m in self.player.sent if m["cmd"] == "prepare"]

        async def at(position):
            await self.party.report({"type": "state", "serial": self.party.serial, "position": position, "duration": 200, "playing": True})

        await at(100)
        self.assertEqual(prepared(), [])
        await at(190)
        await at(191)
        self.assertEqual(prepared(), ["apple:1"])  # once
        self.assertEqual(self.party.current["uri"], "apple:0")
        await self.party.report({"type": "ended", "serial": self.party.serial})
        self.assertEqual(self.party.current["uri"], "apple:1")

    async def test_host_leaves_out_a_genre(self):
        p = self.party
        p.rules = rules(without=("same_crowd", "genre_related", "genre_smooth", "guest_max", "guest_wait"))
        p.settings["autodj"] = False
        await self.online()
        for i, g in enumerate(("rock", "rock", "disco", "disco", "latin", "pop", "hiphop")):
            await p.wish(song(i, g, bpm=100 + i))
        await p.tick()
        genres = [t["genre"] for t in p.plan()[0]]
        running, left_out = p.current["genre"], next(g for g in genres if g != p.current["genre"])
        rest = [t["uri"] for t in p.rest_of_block()]
        name = p.skip_block(next(t["uri"] for t in p.plan()[0] if t["genre"] == left_out))
        self.assertEqual(name, rules_module.GENRE_NAMES[left_out])
        self.assertNotIn(left_out, [t["genre"] for t in p.plan()[0]])
        self.assertEqual([t["uri"] for t in p.rest_of_block()], rest)  # the running block stays as it is
        waiting = [t for t in p.state()["waiting"] if t["genre"] == left_out]
        self.assertIn("übersprungen", waiting[0]["why"][0])  # wishes are not lost
        with self.assertRaises(UserError):
            p.skip_block("apple:999")
        played = [running]
        for _ in range(7):
            await p.next()
            if p.current and p.current["genre"] != played[-1]:
                played.append(p.current["genre"])
        self.assertEqual(played.index(left_out), 3)  # two other blocks first
        p.skipped = {"disco": {"left": 2, "keep": set()}}
        p.change_genre("disco") if p.current["genre"] != "disco" else p.skipped.clear()
        self.assertFalse(p.skipped)  # the host changed their mind

    async def test_host_leaves_out_the_song_that_bridges_a_gap(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "rock"))
        await p.tick()
        p.settings["autodj"], p.ideas, p.spare = False, [], [song(2, "pop", votes=0), song(3, "country", votes=0)]
        first = p.state()["upcoming"][0]
        p.skip_block(first["uri"])
        self.assertNotEqual(p.state()["upcoming"][0]["genre"], first["genre"])

    async def test_goes_on_when_player_stalls(self):
        await self.online()
        for i in range(2):
            await self.party.wish(song(i, "rock"))
        await self.party.tick()
        self.party.sound_at -= 20
        await self.party.tick()
        self.assertEqual(len(self.party.history), 2)
        for _ in range(3):  # still silent, so it is the player: no more songs are used up
            self.party.sound_at -= 20
            await self.party.tick()
        self.assertEqual(len(self.party.history), 2)
        self.assertIn("kein Ton", lang.tell(self.party.error))
        await self.party.report({"type": "state", "serial": self.party.serial, "position": 6, "duration": 200, "playing": True})
        self.assertEqual((self.party.stalls, self.party.error), (0, ""))
        self.party.paused = True  # the host wants silence
        self.party.sound_at -= 20
        await self.party.tick()
        self.assertEqual(len(self.party.history), 2)

    async def test_next_genre_stays(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "rock"))
        await p.tick()

        async def find(need):
            found = [song(hash((need.genre, i)) % 10**6, need.genre, 200 + i, 0) for i in range(need.songs)]
            p.ideas += found
            return found

        seen = set()
        with mock.patch.object(p, "_find", find):
            for i in range(12):
                await p.tick()
                if p.thinking:
                    await p.thinking
                if i > 4:
                    seen.add(tuple(ids(p.plan()[0])))
        self.assertEqual(len(seen), 1)

    async def test_original_instead_of_cover(self):
        cover = song(1, "rock", votes=0, name="Hurt", artists="Leona Lewis")
        first = song(2, "rock", votes=0, name="Hurt", artists="Nine Inch Nails")
        songs = {"Leona Lewis Hurt": [cover], "Nine Inch Nails Hurt": [cover, first]}
        idea = [{"artist": "Leona Lewis", "title": "Hurt"}]

        async def search(_, query, patient=False):
            return songs[query]

        with mock.patch.object(FakeBrain, "originals", {"apple:1": "Nine Inch Nails"}), mock.patch.object(FakeMusic, "search", search):
            self.assertEqual(ids(await self.party._check(idea, "rock", set(), False)), [2])
            self.assertFalse(self.party._suits(cover))
            songs["Nine Inch Nails Hurt"] = []
            self.assertEqual(await self.party._check(idea, "rock", set(), False), [])
            await self.party.wish(cover, "lea")  # guests get what they wish for
            self.assertEqual(ids(self.party.plan()[0]), [1])
            self.party.rules = rules(without=("version_original",))
            self.party.wishes = []
            self.assertEqual(ids(await self.party._check(idea, "rock", set(), False)), [1])

    async def test_picks_the_original(self):
        found = [song(1, "rock", name="No Limit (Big Dawg Mix)"), song(2, "rock", name="Other"), song(3, "rock", name="No Limit")]
        best = min(found, key=lambda t: party_module.mismatch(t, "No Limit"))
        self.assertEqual(best["uri"], "apple:3")

    async def test_no_title_twice_even_by_other_artists(self):
        p = self.party
        names = ["Basket Case", 'Basket Case (From "The Tick" TV Series)', "Basket Case - Live", "Longview"]
        p.ideas = [song(i, "rock", 100 + i, 0, name=n) for i, n in enumerate(names)]
        p.auto = ("rock", "")
        self.assertEqual(ids(p.plan()[0]), [0, 3])
        await self.online()
        await p.tick()
        self.assertEqual((p.current["uri"], ids(p.plan()[0])), ("apple:0", [3]))
        with self.assertRaises(UserError):
            await p.wish(song(9, "rock", name="Basket Case"), "lea")
        await p.wish(song(10, "pop", name="Angels", artists="Robbie Williams"), "lea")
        with self.assertRaisesRegex(UserError, "Robbie Williams ist schon gewünscht"):
            await p.wish(song(11, "pop", name="Angels", artists="The xx"), "tom")
        key = music_module.title_key
        self.assertEqual(key("(I’ve Had) The Time of My Life"), key("The Time of My Life [Remix]"))
        self.assertNotEqual(key("(Everything I Do) I Do It for You"), key("(I Can’t Get No) Satisfaction"))
        self.assertNotEqual(key("(Hey)"), key("(Ho)"))

    async def test_host_arranges_the_block(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "rock", bpm=100))
        await p.tick()
        p.ideas = [song(i, "rock", 100 + i, 0) for i in (2, 3, 4)] + [song(9, "latin", 90, 0)]
        p.auto = ("latin", "")
        self.assertEqual(ids(p.rest_of_block()), [2, 3, 4])
        p.reorder(["apple:4", "apple:2", "apple:3"])
        self.assertEqual(ids(p.plan()[0]), [4, 2, 3, 9])
        self.assertIn("Vom DJ an diese Stelle gezogen", told(p.plan()[0])[0]["why"])
        await p.wish(song(5, "rock", bpm=200), "lea")  # does not push a song of the host out
        self.assertEqual(ids(p.rest_of_block()), [4, 2, 3])
        for bad in ([], ["apple:77"], ["apple:4", "apple:2", "apple:9"], None, [1, {}, 2]):
            with self.assertRaises(UserError):
                p.reorder(bad)
        # The plan changed while dragging: a song is gone, others are new.
        p.reorder(["apple:2", "apple:77", "apple:4"])
        self.assertEqual(ids(p.rest_of_block()), [2, 4, 3])
        p.reorder(["apple:4", "apple:2"])
        await p.report({"type": "ended", "serial": p.serial})
        self.assertEqual((p.current["uri"], ids(p.rest_of_block())), ("apple:4", [2, 3]))
        p.remove("apple:2")
        self.assertEqual(ids(p.rest_of_block())[0], 3)
        p.change_genre("latin")
        await p.skip()
        self.assertEqual((p.current["genre"], p.order), ("latin", []))

    async def test_host_arranges_later_blocks(self):
        p = self.party
        p.rules = rules(without=("same_crowd",))
        p.rules.get("no_same_genre")["between"] = 1
        await self.online()
        await p.wish(song(1, "rock", bpm=100))
        await p.tick()
        p.ideas = [song(i, "rock", 100 + i, 0) for i in (2, 3, 4)]
        p.wishes = [song(i, "latin", 90 + i, 3) for i in (11, 12, 13, 14)] + [song(i, "rock", 90 + i, 2) for i in (21, 22, 23, 24)]
        p.wishes += [song(i, "latin", 90 + i, 1) for i in (31, 32)]
        before = ids(p.plan()[0])
        blocks = [before[i : i + 4] for i in range(3, len(before), 4)]
        self.assertEqual([p.plan()[0][i]["pos"] for i in (3, 7, 11)], [1, 1, 1])
        last = [f"apple:{i}" for i in blocks[2]][::-1]
        p.reorder(last)  # the second block of latin, the first one stays as it is
        self.assertEqual(ids(p.plan()[0]), before[:11] + blocks[2][::-1])
        self.assertNotIn("Vom DJ an diese Stelle gezogen", told(p.plan()[0])[3]["why"])
        self.assertIn("Vom DJ an diese Stelle gezogen", told(p.plan()[0])[11]["why"])
        first = [f"apple:{i}" for i in blocks[0]][::-1]
        p.reorder(first)
        expected = before[:3] + blocks[0][::-1] + blocks[1] + blocks[2][::-1]
        self.assertEqual(ids(p.plan()[0]), expected)
        with self.assertRaises(UserError):  # not across blocks
            p.reorder([*first[:3], f"apple:{blocks[1][0]}"])
        played = []
        for _ in expected:  # it stays like that while the blocks play
            await p.report({"type": "ended", "serial": p.serial})
            played.append(int(p.current["uri"].split(":")[1]))
        self.assertEqual((played, p.later, p.order), (expected, [], []))

    async def test_guests_see_why_the_song_plays(self):
        p = self.party
        await self.online()
        for n in (1, 2):
            await p.wish(song(n, "rock", bpm=100 + n))
        await p.tick()
        for _ in range(2):  # the reason for the genre stays for the whole block
            now = p.state("lea", facts=True)["current"]
            self.assertEqual(len(now["reasons"]), 1)
            self.assertTrue(now["reasons"][0].startswith("Wunsch von"), now)
            self.assertIn("Rock ist dran", now["genre_why"])
            self.assertIn("Rock ist dran", now["genre_facts"][0]["text"])
            await p.report({"type": "ended", "serial": p.serial})

    async def test_playlists_of_the_right_decade(self):
        def lists(*names):
            return {"results": {"playlists": {"data": [{"id": n, "attributes": {"name": n, "playlistType": "editorial"}} for n in names]}}}

        async def get(url, **params):
            asked.append(url.split("/")[-2] if url.endswith("/tracks") else params["term"])
            return {} if url.endswith("/tracks") else lists("80er Schlager", "70er Country", "Schlager Essentials", "70er Schlager")

        asked = []
        music = music_module.Music(None)
        with mock.patch.object(music_module.Music, "full", True), mock.patch.object(music, "_get", get):
            self.assertEqual(await music.playlists(["70er Schlager"], "Schlager", "70"), [])
        self.assertEqual(asked, ["70er Schlager", "70er Schlager", "Schlager Essentials", "70er Country"])

    async def test_guest_without_a_song_in_mind(self):
        p = self.party
        p.join("lea", "Lea", 1985, ["disco", "pop"])
        songs = [song(1, "disco", votes=0, decade="1970", fame=0.9), song(2, "disco", votes=0, decade="1980", fame=0.8),
                 song(3, "pop", votes=0, decade="1970", fame=0.7), song(4, "rock", votes=0, decade="1970", fame=1)]  # fmt: skip
        with mock.patch.object(p.music, "hits", lambda: songs):
            for bad in (("", "", ""), ("nonsense", "", "")):
                with self.assertRaises(UserError):
                    await p.propose("lea", *bad)
            self.assertEqual(ids(await p.propose("lea", "disco", "1970", "")), [1])
            self.assertEqual(ids(await p.propose("lea", "disco", "", "")), [1, 2])
            self.assertEqual(ids(await p.propose("lea", "", "1970", "")), [1, 3, 4])  # what lea dances to comes first
            self.assertEqual(p.wishes, [])  # nothing is wished for yet
            await p.wish(song(1, "disco"), "lea")
            self.assertEqual(ids(await p.propose("lea", "disco", "", "")), [2])
            self.assertEqual(ids(await p.propose("tom", "disco", "", "")), [1, 2])  # may vote for it
        same = [song(i, "disco", votes=0, fame=1 - i / 10) | {"artists": who} for i, who in enumerate(("A", "A", "B"), 1)]
        with mock.patch.object(p.music, "hits", lambda: same):
            p.shown.clear()
            self.assertEqual(ids(await p.propose("tom", "disco", "", "")), [1, 3, 2])  # every artist once first
        many = [song(i, "disco", votes=0, fame=0.9 - i / 100) for i in range(1, 60)]
        p.shown.clear()
        with mock.patch.object(p.music, "hits", lambda: many):
            got = [ids(await p.propose("tom", "disco", "", "")) for _ in range(7)]
            other = ids(await p.propose("lea", "disco", "", ""))
        self.assertEqual([len(g) for g in got], [10] * 7)
        self.assertEqual(sorted(sum(got[:5], [])), sorted(set(sum(got[:5], []))))  # always others until all were shown
        self.assertEqual(set(sum(got[:6], [])), set(range(1, 60)))
        self.assertLessEqual(max(other), 21)  # another guest gets the best ones as well

    async def test_radio_mix_of_somebody_else_is_no_radio_edit(self):
        names = {
            "Baby One More Time (Boy Wunder Radio Mix)": (False, True), "Sugar (Klaas Radio Mix)": (False, True),
            "Song (Radio Edit)": (True, False), "Song - Single Version": (True, False), "Song (Original Radio Edit)": (True, False),
            "Song (Radio Mix) [Remastered 2009]": (True, False), "Song (Club Remix)": (False, True), "Song": (False, False),
            "Song (Remix)": (False, False), "Song (feat. DJ Edit)": (False, False), "Song (Mixed Feelings)": (False, False),
            "Prayer in C (Robin Schulz Radio Edit)": (False, True), "Song (Alternative Single Version)": (False, True),
        }  # fmt: skip
        found = {n: (party_module.radio_edit(t), party_module.foreign_mix(t)) for n in names for t in [song(1, "pop", name=n)]}
        self.assertEqual(found, names)
        hit = song(1, "house", name="Prayer in C (Robin Schulz Radio Edit)", artists="Lilly Wood & Robin Schulz")
        self.assertTrue(party_module.radio_edit(hit))
        plain = song(1, "pop", name="Baby One More Time", artists="Britney")
        mix = song(2, "pop", name="Baby One More Time (Boy Wunder Radio Mix)", artists="Britney")
        with mock.patch.object(self.party.music, "known", {"a": plain, "b": mix}):
            self.assertEqual((await self.party.best_version(plain))["uri"], "apple:1")
        self.assertEqual((self.party._usable(plain), self.party._usable(mix)), (True, False))

    async def test_similar_genres_never_follow_each_other(self):
        r = rules()
        r.phase = "party"
        for before, genre in (("rock", "indie"), ("rock", "metal"), ("indie", "metal"), ("house", "techno"), ("techno", "trance"), ("house", "edm"), ("edm", "dnb"), ("schlager", "ballermann")):
            self.assertFalse(r.suits_crowd(before, genre), (before, genre))
            self.assertNotIn(genre, r.auto_genres(before)[0])
        loud = [g for g in rules_module.GENRE_NAMES if g != "other" and g not in rules_module.CALM]
        for g in loud:  # no dead ends, and every genre can be reached
            self.assertTrue([x for x in loud if x != g and r.suits_crowd(g, x)], g)
            self.assertTrue([x for x in loud if x != g and r.suits_crowd(x, g, native=True)], g)
        r.phase = "dinner"
        self.assertTrue(r.suits_crowd("dinner", "easy"))

    async def test_playlists_come_before_the_model(self):
        p = self.party
        songs = [song(i, "schlager", votes=0, decade="1970") | {"year": "1975"} for i in range(1, 8)]
        songs += [song(8, "schlager", votes=0, decade="1960") | {"year": "1965"}, song(9, "rock", votes=0, decade="1970") | {"year": "1975"}]
        with (
            mock.patch.object(p.music, "playlists", mock.AsyncMock(return_value=songs)) as lists,
            mock.patch.object(FakeBrain, "suggest", mock.AsyncMock(return_value=[])) as ask,
        ):
            for _ in range(2):
                self.assertEqual(sorted(ids(await p.propose("lea", "schlager", "1970", ""))), [1, 2, 3, 4, 5, 6, 7])
                await p.proposed["schlager", "1970", ""].asking
        self.assertEqual((lists.await_count, lists.await_args.args[1:], ask.await_count), (1, ("Schlager", "70"), 1))  # asked for the next time, then a pause
        self.assertEqual(p.spare, [])  # the Auto-DJ goes on with its own choice

    async def test_model_helps_with_songs_to_choose_from(self):
        p = self.party
        p.join("lea", "Lea", 1985, ["pop"])
        found = song(7, "schlager", votes=0, decade="1990", language="de")
        with (
            mock.patch.object(FakeBrain, "suggest", mock.AsyncMock(return_value=[{"artist": "Artist 7", "title": "Song 7"}])) as ask,
            mock.patch.object(p.music, "search", mock.AsyncMock(return_value=[found])),
        ):
            for _ in range(3):  # there is no other one
                self.assertEqual([(t["uri"], t["genre"]) for t in await p.propose("lea", "", "1990", "de")], [("apple:7", "schlager")])
                await p.proposed["", "1990", "de"].asking
        self.assertEqual(ask.await_count, 2)  # then a pause, it knows no more

    async def test_host_makes_the_block_longer(self):
        p = self.party
        with self.assertRaises(UserError):
            p.extend()
        await self.online()
        await p.wish(song(1, "rock", bpm=100))
        await p.tick()
        p.wishes = [song(i, "pop", 90 + i, 3) for i in (31, 32, 33, 34)]
        p.ideas = [song(i, "rock", 100 + i, 0) for i in range(2, 9)]
        size = len(p.rest_of_block()) + 1
        self.assertEqual(size, p.rules.most)
        for n in (1, 2):  # one more each time, although others wait
            p.extend()
            self.assertEqual(len(p.rest_of_block()) + 1, size + n)
        self.assertEqual(p.state()["missing"], 0)
        p.remove(p.rest_of_block()[-1]["uri"])  # does not come back as another song
        self.assertEqual(len(p.rest_of_block()) + 1, size + 1)
        p.ideas = []
        self.assertEqual(p.state()["missing"], size)
        self.assertEqual((p.plan()[1][0].genre, p.plan()[1][0].songs), ("rock", size))
        p.ideas = [song(i, "rock", 100 + i, 0) for i in range(2, 9)]
        genres = []
        for _ in range(size + 1):
            await p.report({"type": "ended", "serial": p.serial})
            genres.append(p.current["genre"])
        self.assertEqual((genres, p.goal), (["rock"] * size + ["pop"], 0))  # only this block

    async def test_host_jumps_to_a_later_genre(self):
        p = self.party
        p.rules = rules(without=("same_crowd",))
        await self.online()
        await p.wish(song(1, "rock", bpm=100))
        await p.tick()
        p.ideas = [song(i, "rock", 100 + i, 0) for i in (2, 3)]
        p.wishes = [song(i, "latin", 90 + i, 3) for i in (11, 12, 13, 14)] + [song(i, "disco", 90 + i, 2) for i in (21, 22, 23, 24)]
        self.assertEqual([t["genre"] for t in p.plan()[0] if t["pos"] == 1], ["latin", "disco"])
        later = p.state("lea")["upcoming"]
        self.assertEqual([t["pos"] for t in later if t.get("genre_why")], [1, 1])  # once per block
        self.assertFalse(any(t["genre_why"] in t["song_why"] for t in later if t["pos"] == 1))
        with self.assertRaises(UserError):
            await p.jump("apple:99")
        await p.jump("apple:22")  # any song of the block will do
        self.assertEqual((p.current["uri"], p.count, ids(p.rest_of_block())), ("apple:21", 1, [22, 23, 24]))
        self.assertIn("direkt zu Disco gesprungen", p.state()["current"]["genre_why"])
        self.assertEqual({t["uri"] for t in p.wishes if t["genre"] == "latin"}, {f"apple:{i}" for i in (11, 12, 13, 14)})
        serial = p.serial
        await p.jump("apple:21")  # pressed twice
        self.assertEqual(p.serial, serial)

    async def test_jump_keeps_the_block_of_an_unusual_genre_the_host_chose(self):
        p = self.party
        await self.online()
        await p.configure({"phase": "slow"})
        p.rules.phase = "slow"
        await p.wish(song(1, "soul", bpm=80))
        await p.tick()
        self.assertFalse(p.rules.allowed("metal"))
        p.change_genre("metal")
        p.ideas = [song(i, "metal", 100 + i, 0) for i in (2, 3, 4, 5)]
        p.reorder(["apple:4", "apple:2", "apple:5", "apple:3"])
        await p.jump("apple:4")
        self.assertEqual((p.current["uri"], ids(p.rest_of_block()), p.forced), ("apple:4", [2, 5, 3], None))

    async def test_notifications_for_guests_who_do_not_look(self):
        p = self.party
        p.join("lea", "Lea", 1985, ["rock"])
        p.join("tom", "Tom", 1980, ["rock"])
        await self.online()

        def device(n, lang="de"):
            return {"endpoint": f"https://web.push.apple.com/{n}", "lang": lang, "page": "/party/x"}

        with self.assertRaises(UserError):
            p.allow_push("nobody", device(0))
        p.allow_push("lea", device(1))
        p.allow_push("tom", device(2, "en"))
        with mock.patch.object(push_module, "send", mock.AsyncMock(return_value=True)) as send:

            async def sent():
                p.news()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                out = [(c.args[1]["endpoint"][-1], c.args[2]["title"], c.args[2]["body"].split("\n")[-1]) for c in send.await_args_list]
                send.reset_mock()
                return sorted(out)

            await p.wish(song(1, "rock", bpm=100), "lea")
            await p.wish(song(2, "rock", bpm=110), "tom")
            p.vote("apple:2", "lea")
            await p.next()
            self.assertEqual(await sent(), [("1", "Jetzt läuft dein Song!", "Ab auf die Tanzfläche!")])
            self.assertEqual(await sent(), [])  # only once
            p.duration, p.position = 200, (100, time.monotonic(), True)
            p.see("lea")  # has the page on screen, which shows it
            self.assertEqual(await sent(), [("2", "Your song is next!", "It starts in about 2 minutes.")])
            p.see("lea", looking=False)
            await p.next()
            send.return_value = False  # the browser wants no more
            self.assertEqual([s[:2] for s in await sent()], [("1", "Jetzt läuft ein Song, den du magst!"), ("2", "Your song is playing now!")])
            self.assertEqual({k: v for k, v in p.pushes.items() if v}, {})
        # The device belongs to whoever signed up last on it, and goes with the guest.
        p.allow_push("lea", device(3))
        p.allow_push("tom", device(3))
        self.assertEqual(list(p.pushes), ["tom"])
        self.assertEqual(list(Party(FakeMusic(), FakeBrain(), rules()).pushes), ["tom"])
        self.assertNotIn("push.apple", str(p.state("tom", facts=True)) + str(p.crowd()))  # nobody else learns the address
        p.allow_push("tom", device(3), on=False)
        self.assertEqual(p.pushes, {})
        p.allow_push("tom", device(4))
        p.new_event()
        self.assertEqual(p.pushes, {})

    async def test_diary(self):
        from aiohttp.test_utils import TestClient, TestServer

        import app as app_module

        p, music = self.party, self.party.music
        with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(app_module, EVENT_FILE=Path(folder) / "e", ADMIN_FILE=Path(folder) / "a"), \
                mock.patch.multiple(journal, FOLDER=Path(folder), _on=True), mock.patch.object(music, "known", {f"apple:{i}": song(i, "rock") for i in (1, 2)}), \
                mock.patch.object(FakeMusic, "track", mock.AsyncMock(side_effect=lambda uri: song(int(uri[6:]), "rock")), create=True):  # fmt: skip

            def lines():
                return [json.loads(x) for f in Path(folder).glob("*.jsonl") for x in f.read_text().splitlines()]

            app = app_module.web.Application(middlewares=[app_module.language, app_module.guard])
            app.add_routes(app_module.routes)
            app[app_module.PARTY], app[app_module.MUSIC] = p, music
            german = {"Accept-Language": "de"}
            async with TestClient(TestServer(app)) as client:
                await self.online()
                await client.post("/api/join", json={"name": "Mia", "year": 1984, "genres": ["rock"]}, headers=german)
                mia = next(k for k, g in p.guests.items() if g["name"] == "Mia")
                client.session.cookie_jar.update_cookies({app_module.GUEST_COOKIE: mia})
                for _ in range(2):  # the second time is refused
                    await client.post("/api/wish", json={"uri": "apple:1"}, headers=german)
                await client.post("/api/vote", json={"uri": "apple:1", "vote": 1}, headers=german)
                await client.post("/api/push", json={"endpoint": "https://web.push.apple.com/secret", "keys": PushTest.keys, "off": True})
                await client.post("/api/host/pause", json={"paused": False})
                await client.post("/api/host/skip", json={})
                shown = await (await client.get("/api/host/diary", headers=german)).json()
                songs = await (await client.get("/api/host/diary?kind=songs&limit=1", headers={"Accept-Language": "en"})).json()
                outside = {"Cf-Connecting-Ip": "1.2.3.4", "Cf-Ray": "x"}
                self.assertGreaterEqual((await client.get("/api/host/diary", headers=outside)).status, 400)  # never through Cloudflare
                self.assertEqual((await (await client.get("/api/host/diary?day=../../x")).json())["entries"], [])
            self.assertEqual([e["title"] for e in shown["entries"] if e.get("who") == "Mia"][-2:], ["Hat sich einen Song gewünscht", "Hat sich angemeldet oder das Profil geändert"])
            self.assertIn("Abgelehnt: Dafür hast du schon gestimmt", [e.get("refused") for e in shown["entries"]])
            self.assertTrue(any("Wunsch von Mia" in w for e in shown["entries"] for w in e.get("why") or []))
            self.assertEqual([e["title"] for e in songs["entries"]], ["Artist 1 – Song 1"])
            self.assertIn("Wish from Mia", " ".join(songs["entries"][0]["why"]))
            tag, got = p.tag(mia), lines()
            self.assertEqual([(x["who"], x["did"]) for x in got if x["event"] == "guest"], [(tag, "join"), (tag, "wish"), (tag, "wish"), (tag, "vote"), (tag, "push")])
            self.assertEqual([x["refused"] for x in got if x.get("did") == "wish"], [None, "You have already voted for it"])  # English in every line
            self.assertEqual([x["what"]["song"]["name"] for x in got if x.get("did") == "wish"], ["Song 1"] * 2)
            self.assertEqual([x["did"] for x in got if x["event"] == "dj"], ["pause", "skip"])
            text = json.dumps(got)
            self.assertNotIn("secret", text)  # neither the address of a phone nor the key of a guest
            self.assertNotIn(mia, text)
            played = next(x for x in got if x["event"] == "song")
            self.assertEqual((played["song"]["name"], played["wished_by"], played["votes"]), ("Song 1", tag, [tag]))
            self.assertIn("Wish from Mia", played["why"][1])
            p.duration, p.position = 200, (50, time.monotonic(), False)
            await p.play_now(song(2, "rock"))
            over = next(x for x in lines() if x["event"] == "song over")
            self.assertEqual((over["song"]["name"], over["seconds"], over["how"]), ("Song 1", 50, "cut short"))
            self.assertTrue(all((f.stat().st_mode & 0o777) == 0o600 for f in Path(folder).glob("*.jsonl")))

    async def test_only_the_secret_address_opens_the_party(self):
        from aiohttp import DummyCookieJar
        from aiohttp.test_utils import TestClient, TestServer

        import app as app_module

        with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(
            app_module, EVENT_FILE=Path(folder) / "event", ADMIN_FILE=Path(folder) / "admin"
        ):
            app = app_module.web.Application(middlewares=[app_module.guard])
            app.add_routes(app_module.routes)
            app[app_module.PARTY] = self.party
            outside = {"X-Forwarded-For": "1.2.3.4"}
            key = app_module.event_key()
            self.assertRegex(key, r"^[A-Za-z0-9]{22}$")

            async with TestClient(TestServer(app), cookie_jar=DummyCookieJar()) as client:

                async def status(*paths, headers=outside):
                    out = []
                    for path in paths:
                        async with client.get(path, headers=headers, allow_redirects=False) as r:
                            out.append(r.status)
                    return out

                admin, local = f"/admin?key={app_module.admin_key()}", {"Host": "127.0.0.1"}
                closed = ["/", "/screen", "/party/guess", "/party/guess/screen", "/web/host.html", "/web/screen.html"]
                self.assertEqual(await status(*closed, "/api/state", "/api/invite", "/admin", admin), [404] * 10)
                self.assertEqual(await status(*closed, headers=local), [404] * 6)  # not even here without the code
                async with client.get(f"/party/{key}", headers=outside) as r:
                    self.assertEqual((r.status, r.cookies[app_module.EVENT_COOKIE].value), (200, key))
                self.assertEqual(await status(f"/party/{key}/", f"/party/{key}/screen"), [200, 404])  # no screen outside
                self.assertEqual(await status(f"/party/{key}/manifest.json", "/party/guess/manifest.json", "/sw.js", "/api/push"), [200, 404, 200, 404])
                self.assertEqual(await status(f"/party/{key}/screen", headers=local), [200])

                # The host page: with the key in the same network, never through the tunnel.
                network, cookie = {"Host": "192.168.1.2"}, {"Cookie": f"{app_module.ADMIN_COOKIE}={app_module.admin_key()}"}
                self.assertEqual(await status("/admin", headers=local), [200])
                self.assertEqual(await status("/admin", "/admin?key=wrong", admin, headers=network), [403, 403, 302])
                self.assertEqual(await status("/admin", "/api/host/code", headers=network | cookie), [200, 200])
                self.assertEqual(await status("/admin", f"/party/{key}/admin", "/api/host/code", headers=outside | cookie), [404] * 3)
                # The keys of the music stay on this computer.
                self.assertEqual(await status("/api/host/player", headers=outside | cookie), [404])
                self.assertEqual(await status("/api/host/player/ws", headers=outside | cookie), [404])

                invited = outside | {"Cookie": f"{app_module.EVENT_COOKIE}={key}"}
                self.assertEqual(await status("/api/state", headers=invited), [200])
                self.assertEqual(await status("/api/host/code", headers=invited), [400])
                self.party.new_event()
                app_module.event_key(new=True)
                self.assertEqual(await status("/api/state", f"/party/{key}", headers=invited), [404, 404])

    def test_qr_codes_only_show_the_tunnel(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(app_module, EVENT_FILE=Path(folder) / "event", TUNNEL=True):
            path = f"/party/{app_module.event_key()}"
            with mock.patch.object(app_module.tunnel, "address", return_value=""):
                with mock.patch.object(app_module.tunnel, "setup", return_value=("party", "https://party.example.com")):
                    self.assertEqual(app_module.guest_url(), "https://party.example.com" + path)
                with mock.patch.object(app_module.tunnel, "setup", return_value=("", "")):
                    self.assertEqual(app_module.guest_url(), "")  # rather no code than one for this network

    async def test_links_for_the_tunnel_and_the_network(self):
        import app as app_module

        with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(
            app_module, EVENT_FILE=Path(folder) / "event", ADMIN_FILE=Path(folder) / "admin", TUNNEL=True
        ), mock.patch.object(app_module.tunnel, "setup", return_value=("party", "https://party.example.com")):
            links = json.loads((await app_module.host_code(None)).body)
            self.assertTrue(all(x["url"].startswith("http://") and x["svg"] for x in links["local"]))
            guests, screen, host = links["public"]
            self.assertTrue(all(x["url"].startswith("https://party.example.com/party/") and x["svg"] for x in [guests]))
            self.assertEqual([x["url"] + x["svg"] for x in (screen, host)], ["", ""])
            self.assertNotIn(app_module.admin_key(), json.dumps(links["public"]))

    async def test_crowd_counts_what_each_guest_did(self):
        p = self.party
        p.join("tom", "Tom", 1990, ["rock"])
        await p.wish(song(1, "rock"), "lea")
        await p.wish(song(2, "rock"), "tom")

        def did(name):
            g = next(g for g in p.crowd() if g["name"] == name)
            return [g[k] for k in ("wishes", "ups", "downs", "played")]

        lea = p.guests["lea"]["name"]
        self.assertEqual((did(lea), did("Tom")), ([1, 0, 0, 0], [1, 0, 0, 0]))
        p.vote("apple:1", "tom", 1)
        self.assertEqual(did("Tom"), [1, 1, 0, 0])
        p.vote("apple:1", "tom", 1)  # twice counts once
        p.vote("apple:1", "tom", -1)
        self.assertEqual(did("Tom"), [1, 0, 1, 0])
        p.vote("apple:1", "tom", 0)
        p.remove("apple:2", "tom")
        self.assertEqual(did("Tom"), [0, 0, 0, 0])
        p.remove("apple:1")  # by the host, the guest did wish for it
        self.assertEqual(did(lea), [1, 0, 0, 0])
        p.join("lea", "Lea B", 1985, ["pop"])  # new details, same person
        self.assertEqual(did("Lea B"), [1, 0, 0, 0])

        self.assertFalse(any(g["active"] for g in p.crowd()))
        p.see("tom")
        tom = next(g for g in p.crowd() if g["name"] == "Tom")
        self.assertEqual((tom["active"], tom["away"], tom["year"], tom["genres"]), (True, 0, 1990, ["rock"]))

    async def test_guests_of_an_older_version_keep_their_count(self):
        p = self.party
        await p.wish(song(1, "rock"), "lea")
        p.guests["lea"].pop("did")
        p.see("lea")
        p.save()
        again = Party(FakeMusic(), FakeBrain(), rules())
        self.assertTrue(again.crowd()[0]["active"])  # a restart does not send anybody away
        self.assertEqual(again.guests["lea"]["did"], {"wishes": 1, "ups": 0, "downs": 0})

    async def test_music_of_all_decades(self):
        p = self.party
        p.guests = {str(y): {"last": 0, "name": "x", "year": y, "genres": ["pop"]} for y in (1981, 1982, 1984)}
        eras = p._eras()
        self.assertAlmostEqual(sum(eras.values()), 1)
        self.assertTrue(all(eras.values()))  # every decade gets a share
        self.assertGreater(eras["1980"] + eras["1970"] + eras["1960"], 0.2)
        self.assertGreater(eras["2010"] + eras["2020"], 0.2)

        # Hits of today get their share at every age, the latest decade as well.
        for years in ((1950, 1955), (1962, 1968), (1981, 1984), (2001, 2005)):
            p.guests = {str(y): {"last": 0, "name": "x", "year": y, "genres": ["pop"]} for y in years}
            eras = p._eras()
            self.assertAlmostEqual(sum(eras.values()), 1)
            self.assertGreaterEqual(round(eras["2010"] + eras["2020"], 6), 0.4, years)
            self.assertGreaterEqual(round(eras["2020"], 6), 0.2, years)
            self.assertGreater(min(eras.values()), 0)
        p.guests = {str(y): {"last": 0, "name": "x", "year": y, "genres": ["pop"]} for y in (1981, 1982, 1984)}

        # Only songs of the 2010s so far: they pause and the others catch up.
        p.history = [song(i, "pop") | {"decade": "2010", "at": time.time()} for i in range(20)]
        mix = p._mix("pop", 10)
        self.assertEqual((sum(mix.values()), mix.get("2010", 0)), (10, 0))
        self.assertGreaterEqual(len(mix), 4)
        self.assertLess(p._lean(2015), 1)
        self.assertGreater(p._lean(1985), 1)
        self.assertLessEqual(set(p._mix("eurodance", 10)), {"1990", "2000"})  # no such music at other times

        # A famous old song is fine now, also for guests who were not born yet.
        old = song(50, "pop", votes=0)
        p.brain.years = {old["uri"]: 1965}
        p.brain.ranks = {old["uri"]: 400_000}
        self.assertTrue(p._suits(old, "pop"))
        p.rules = rules(without=("era_mix",))
        self.assertFalse(p._suits(old, "pop"))
        self.assertEqual((p._eras(), p._mix("pop", 10), p._lean(1985)), ({}, {}, 1.0))
        p.rules = rules()
        p.settings["decade"] = "1980"  # the host outranks the rule
        self.assertEqual(p._mix("pop", 10), {})

    async def test_old_hits_as_new_dance_tracks(self):
        p = self.party
        remake, old, pop = song(1, "house", votes=0), song(2, "house", votes=0), song(3, "pop", votes=0)
        covers = {t["uri"]: "Eiffel 65" for t in (remake, old, pop)}
        p.brain.years = {remake["uri"]: 2022, old["uri"]: 1998, pop["uri"]: 2022}
        with mock.patch.object(p.brain, "originals", covers, create=True):
            self.assertEqual([p._suits(t, t["genre"]) for t in (remake, old, pop)], [True, False, False])
            p.rules = rules(without=("version_remake",))
            self.assertFalse(p._suits(remake, "house"))

    async def test_asks_for_remakes_in_electronic_genres_only(self):
        brain = brain_module.Brain(None, rules())
        with mock.patch.object(brain, "ask", mock.AsyncMock(return_value={})) as ask:
            brain.set_guests([1982, 1984])
            for genre, wanted in (("edm", True), ("techno", True), ("pop", False)):
                await brain.suggest(genre, [])
                self.assertEqual("remakes" in ask.await_args.args[0], wanted, genre)

    async def test_new_event_forgets_the_last_one(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "rock", bpm=100), "lea")
        await p.tick()
        p.new_event()
        self.assertEqual((p.guests, p.wishes, p.history), ({}, [], []))
        self.assertEqual((p.current["uri"], p.current["by"]), ("apple:1", ""))
        self.assertEqual(Party(FakeMusic(), FakeBrain(), rules()).guests, {})

    async def test_big_screen_names_who_wished_for_the_song(self):
        p = self.party
        await self.online()
        lea, tom = (p.guests[g]["name"] for g in ("lea", "tom"))
        plain = {"by": "", "guest": None}
        for track, wisher, likers in (
            (song(1, "rock") | {"by": lea, "guest": "lea", "votes": ["lea", "tom", "host"]}, lea, [tom]),
            (song(2, "rock") | {"by": lea, "guest": "lea", "votes": ["tom"]}, lea, [tom]),  # took back the own vote
            (song(3, "rock") | plain | {"votes": ["tom", "gone"]}, "", [tom]),  # a suggestion of the Auto-DJ
            (song(4, "rock") | {"by": "DJ", "guest": None, "votes": ["host"]}, "", []),
            (song(6, "rock", votes=0), "", []),
        ):
            await p._start(track | {"pos": 1})
            now = p.state()["current"]
            self.assertEqual((now["wisher"], now["likers"]), (wisher, likers), track["name"])

    async def test_party_has_a_name(self):
        p = self.party
        p.ideas = [song(1, "rock", votes=0)]
        await p.configure({"title": "  Ollis   Party " + "x" * 99})
        self.assertEqual((p.state()["title"][:13], len(p.state()["title"]), len(p.ideas)), ("Ollis Party x", 60, 0))
        self.assertIn("Ollis Party", p.brain.occasion)  # for the Auto-DJ, that is why its ideas are new
        self.assertEqual(Party(FakeMusic(), FakeBrain(), rules()).settings["title"][:11], "Ollis Party")

    async def test_same_name_and_year_is_the_same_guest(self):
        p, before = self.party, len(self.party.guests)
        year = p.guests["lea"]["year"]
        await p.wish(song(1, "rock"), "lea")
        p.join("phone", " LEA ", year, ["pop"])
        self.assertEqual((len(p.guests), p.known_as("phone"), p.guests["lea"]["genres"]), (before, "lea", ["pop"]))
        p.join("other", "Lea", year + 1, ["pop"])
        self.assertEqual(p.known_as("other"), "other")  # another Lea
        await p.wish(song(2, "rock"), "other")
        p.vote("apple:1", "other", 1)
        p.join("other", "Lea", year, ["rock"])  # had mistyped the year
        self.assertEqual((len(p.guests), p.known_as("other")), (before, "lea"))
        self.assertEqual([(t["guest"], t["votes"]) for t in p.wishes], [("lea", ["lea"])] * 2)
        self.assertEqual(p.guests["lea"]["did"]["wishes"], 2)
        again = Party(FakeMusic(), FakeBrain(), rules())
        self.assertEqual((again.known_as("phone"), len(again.guests)), ("lea", before))
        p.guests["twin"] = {"name": "lea", "year": year, "genres": ["soul"], "last": 0, "joined": time.time() + 9}  # stored by an older version
        p.save()
        again = Party(FakeMusic(), FakeBrain(), rules())
        self.assertEqual((len(again.guests), again.known_as("twin"), again.known_as("phone")), (before, "lea", "lea"))
        self.assertEqual(again.guests["lea"]["genres"], ["soul"])  # the newest ones

    async def test_host_removes_a_guest(self):
        p = self.party
        await self.online()
        p.join("phone", "Lea", p.guests["lea"]["year"], ["rock"])
        await p.wish(song(9, "rock"), "lea")
        await p.tick()
        for i, guest in ((1, "lea"), (2, "lea"), (3, "tom")):
            p.rules = rules(without=("guest_wait", "guest_max"))
            await p.wish(song(i, "rock"), guest)
        p.vote("apple:2", "tom", 1)
        p.vote("apple:3", "lea", -1)
        p.ideas = [song(4, "rock", votes=0)]
        p.vote("apple:4", "lea", 1)
        tag = next(g["id"] for g in p.crowd() if g["name"] == "Lea")
        self.assertNotIn("lea", tag)
        p.remove_guest(tag)
        self.assertEqual((set(p.guests), p.aliases), ({"tom"}, {}))
        self.assertEqual([(t["uri"], t["guest"], t["votes"], t.get("downs", [])) for t in p.wishes], [("apple:2", None, ["tom"], []), ("apple:3", "tom", ["tom"], [])])
        self.assertEqual((ids(p.ideas), p.state()["current"]["wisher"]), ([4], ""))
        self.assertIsNone(p.state("lea")["profile"])  # the guest page asks for the name again
        with self.assertRaises(UserError):
            p.remove_guest(tag)
        p.join("phone", "Lea", 1985, ["rock"])
        self.assertEqual(len(p.guests), 2)

    async def test_active_guests(self):
        p = self.party
        for guest in ("lea", "tom", "kim"):
            p.join(guest, guest, 1990, ["rock"])
        now = party_module.time.monotonic()
        p.seen = {"lea": now, "tom": now - party_module.ACTIVE - 1, "stranger": now}
        self.assertEqual((p.state()["active"], p.state()["guests"]), (1, 3))

    async def test_songs_suit_the_age_of_the_guests(self):
        p = self.party
        for guest, year in (("lea", 1982), ("tom", 1984)):
            p.join(guest, guest, year, ["pop"])
        p.ideas = [song(i, "pop", 100 + i, 0) for i in range(1, 6)]
        p.auto = ("pop", "")
        years = {"apple:1": 1962, "apple:2": 1976, "apple:3": 1965, "apple:4": 1999, "apple:5": 2005}
        ranks = {"apple:3": 800_000, "apple:4": 5_000, "apple:5": 500_000}
        with mock.patch.multiple(p.brain, years=years, ranks=ranks, unfit={("honour", "apple:5")}, create=True):
            self.assertEqual(ids(p.plan()[0]), [2, 3, 5])  # 1 is too old, 3 an evergreen, 4 unknown
            p.rules.phase = "honour"
            self.assertEqual(ids(p.plan()[0]), [2, 3])
            p.join("opa", "Opa", 1945, ["pop"])
            self.assertEqual(ids(p.plan()[0]), [1, 2, 3])  # opa knows 1, the verdict on 5 still counts
        r = rules()
        r.phase = "honour"
        self.assertNotIn("ballroom", r.auto_genres("pop", born=[1982, 1984])[0])
        self.assertIn("ballroom", r.auto_genres("pop", born=[1982, 1950])[0])
        self.assertIn("ballroom", r.auto_genres("pop", liked={"ballroom"}, born=[1982, 1984])[0])

    async def test_no_sad_songs(self):
        p = self.party
        p.ideas = [song(i, "pop", 100 + i, 0) for i in (1, 2)] + [song(3, "ballad", 60, 0)]
        p.auto = ("pop", "")
        with mock.patch.object(p.brain, "moods", {"apple:1": "sad", "apple:2": "happy", "apple:3": "sad"}):
            self.assertEqual(ids(p.plan()[0]), [2])
            self.assertTrue(p._suits(p.ideas[2], "ballad"))
            p.rules.phase = "honour"
            self.assertEqual(ids(p.plan()[0]), [1, 2])
            p.rules.phase = ""
            p.vote("apple:1", "lea", 1)  # what guests want is fine
            self.assertEqual(ids(p.plan()[0]), [1, 2])

    async def test_votes_for_and_against(self):
        p = self.party
        p.ideas = [song(i, "rock", votes=0) for i in (1, 2, 3)]
        p.auto = ("rock", "")
        p.vote("apple:2", "lea", 1)  # a suggestion becomes a wish
        self.assertEqual((ids(p.wishes), ids(p.ideas)), ([2], [1, 3]))
        self.assertIn("Vorschlag des Auto-DJ, 1 Stimme", " ".join(told(p.plan()[0])[0]["why"] + told(p.plan()[0])[-1]["why"]))
        shown = next(t for t in p.state("lea")["upcoming"] if t["uri"] == "apple:2")
        self.assertEqual((shown["votes"], shown["voted"], shown["downs"], shown["mine"]), (1, True, 0, False))
        p.vote("apple:2", "lea", -1)  # a guest has one vote only
        self.assertEqual((p.wishes, p.ideas[0]["downs"]), ([], ["lea"]))
        self.assertEqual([t["uri"] for t in p.plan()[0]].count("apple:2"), 1)
        p.vote("apple:2", "tom", -1)  # voted out
        self.assertNotIn(2, ids(p.plan()[0]))
        self.assertEqual(p.disliked, {"song2"})
        self.assertEqual(Party(FakeMusic(), FakeBrain(), rules()).disliked, {"song2"})
        await p.wish(song(5, "rock"), "lea")
        with self.assertRaises(UserError):
            p.vote("apple:5", "lea", -1)  # the guest's own wish
        p.join("mia", "Mia", 1990, ["rock"])
        p.vote("apple:5", "tom", -1)
        p.vote("apple:5", "mia", -1)
        self.assertEqual(ids(p.wishes), [5])  # wishes stay, but move back
        await p.wish(song(6, "rock"), "tom")
        self.assertEqual(ids(sorted(p.wishes, key=party_module.rank)), [6, 5])
        await p.wish(song(5, "rock"), "mia")
        self.assertEqual((len(p.wishes[0]["votes"]), p.wishes[0]["downs"]), (2, ["tom"]))
        with self.assertRaises(UserError):
            p.vote("apple:1", "stranger", -1)

    async def test_never_the_same_decade_twice(self):
        p = self.party
        p.rules = rules()
        await self.online()
        await p._start(song(1, "rock", decade="1980") | {"pos": 1})
        self.assertTrue(p._repeats("ndw", 1980))  # it only has songs of the 80s
        with mock.patch.object(p.rules, "auto_genres", lambda *_: (["ndw", "latin"], False)):
            await p._choose_genre("rock")
        self.assertEqual(p.auto[0], "latin")
        # Nothing but the decade before is left of the genre: another genre.
        p.auto, p.focus["disco"], p.ideas = ("disco", ""), ("1970", "de"), [song(2, "rock", votes=0, decade="1980")]
        with mock.patch.object(p, "_find", mock.AsyncMock(return_value=[])):
            await p._think(Need("disco", songs=4))
            self.assertEqual((p.auto[0], p.focus["disco"]), ("disco", ("1970", "")))  # first without the language
            await p._think(Need("disco", songs=4))
        self.assertEqual((p.auto, p.given_up), (None, {"disco"}))
        p.rules = rules(without=("no_same_decade",))
        self.assertFalse(p._repeats("ndw", 1980))

    async def test_auto_dj_moves_on_in_time(self):
        p = self.party
        p.rules = rules()
        await self.online()
        for era, later in (("1980", {"1990", "2000"}), ("2010", {"2020"}), ("2020", {"1950", "1960", "1970"})):
            await p._start(song(1, "rock", decade=era) | {"pos": 1})
            self.assertIn(p._pick_decade("pop"), later)
            with mock.patch.object(FakeBrain, "next_genre", mock.AsyncMock(return_value=("pop", "", "1980", ""))):
                await p._choose_genre("rock")  # the model does not stick to it
            self.assertIn(p.focus[p.auto[0]][0], later)
        p.rules.phase = "warmup"  # nothing older than 1990 then
        self.assertIn(p._pick_decade("pop"), {"1990", "2000"})

    async def test_another_decade_if_one_has_too_few_songs(self):
        p = self.party
        p.rules = rules()
        p.focus["pop"] = ("1960", "")
        p.ideas = [song(1, "pop", votes=0, decade="1960")]
        with mock.patch.object(p, "_find", mock.AsyncMock(return_value=[])):
            await p._think(Need("pop", songs=3, decade=1960))  # the block is running already
            self.assertEqual(p.scarce, {("pop", 1960)})  # so the block may go beyond its decade
            self.assertNotIn("pop", p.focus)
            self.assertFalse(p.resting)
            await p._think(Need("pop", songs=3, decade=1960))
            self.assertTrue(p.resting)  # not the same search over and over again
            p.focus["pop"], p.empty_eras = ("1960", ""), set()
            await p._think(Need("pop", songs=3))
        self.assertNotIn("pop", p.focus)
        self.assertNotIn(p._pick_decade("pop"), ("", "1960"))
        p.rules = rules(without=("one_decade",))
        self.assertEqual(p._pick_decade("pop"), "")

    def test_running_block_goes_beyond_its_decade(self):
        now = song(9, "pop", 100, 0, decade="1970", artists="ABBA")
        ideas = [song(1, "pop", 110, 0, decade="1970", artists="ABBA"), *(song(i, "pop", 100 + i, 0, decade="1980") for i in (2, 3, 4))]
        given = dict(ideas=ideas, genre="pop", count=1, current=now, era=1970, bpm=100, artists={"abba"}, decade=lambda t: int(t["decade"]))
        self.assertEqual(plan(**given)[1][0].decade, 1970)
        out, _ = plan(**given, scarce={("pop", 1970)})  # the other song by ABBA is no help
        self.assertEqual(ids(out)[:3], [2, 3, 4])

    async def test_playlists_fill_the_block(self):
        p = self.party
        p.rules = rules()
        p.focus["pop"] = ("1990", "")
        songs = [song(i, "pop", votes=0, decade="1990") for i in range(2, 8)]
        for suggest in (mock.AsyncMock(return_value=[]), mock.AsyncMock(side_effect=TimeoutError)):  # it knows nothing or is down
            p.ideas = [song(1, "pop", votes=0, decade="1990")]
            with (
                mock.patch.object(FakeBrain, "suggest", suggest),
                mock.patch.object(p, "_from_playlists", mock.AsyncMock(return_value=songs)),
                mock.patch.object(FakeBrain, "genres", {t["uri"]: "pop" for t in songs}),
            ):
                self.assertEqual(len(await p._find(Need("pop", songs=3, decade=1990))), 3)
            self.assertEqual(len(p.ideas), 4)

    def test_no_short_block_for_the_sake_of_one_decade(self):
        ideas = [song(1, "pop", 100, 0, decade="1990"), *(song(i, "pop", 100 + i, 0, decade="2000") for i in (2, 3, 4))]
        given = dict(ideas=ideas, auto=("pop", ""), decades={"pop": 1990}, decade=lambda t: int(t["decade"]))
        short, _ = plan(**given)
        self.assertEqual(ids(short), [1])  # more of the decade may still be found
        out, _ = plan(**given, scarce={("pop", 1990)})
        self.assertEqual(ids(out), [1, 2, 3, 4])

    def test_songs_a_few_years_off_the_decade(self):
        def near(t, decade):
            return decade - 5 <= t["year"] <= decade + 14

        def some(*years):
            return [song(i, "pop", 100 + i, 0, year=y) for i, y in enumerate(years)]

        given = dict(auto=("pop", ""), decades={"pop": 1990}, decade=lambda t: t["year"] // 10 * 10, near=near)
        out, needs = plan(ideas=some(1984, 1987, 1994, 1995, 1999, 2003, 2005), **given)
        self.assertEqual(([t["year"] for t in out], needs), ([1987, 1994, 1995, 1999], []))
        out, needs = plan(ideas=some(1986, 1987, 1995, 2003, 2004), **given)  # only one of them, or it would be no block of the 90s
        self.assertEqual((sum(not 1990 <= t["year"] <= 1999 for t in out), bool(needs)), (1, True))
        self.assertEqual(party_module.main_decade([{"d": 1980, "home": 1990}, {"d": 1990}], lambda t: t["d"]), 1990)
        self.assertEqual(party_module.main_decade([{"d": 1980, "home": 1990}, {"d": 1980}], lambda t: t["d"]), 1980)
        self.assertEqual({t["home"] for t in out}, {1990})
        # The first song was one of the 80s, still the block goes on with the 90s.
        out, _ = plan(ideas=some(1981, 1994, 1996, 2004), genre="pop", count=1, bpm=90, current=song(9, "pop", 90, year=1987), era=1990, **given)
        self.assertEqual([t["year"] for t in out], [1994, 1996, 2004])
        played = song(9, "pop", 90, year=1987)
        out, _ = plan(ideas=some(1994, 1996, 2004), genre="pop", count=1, bpm=90, current=played, heard_block=[played], era=1990, **given)
        self.assertEqual([t["year"] for t in out], [1994, 1996])  # one a few years off is enough

    async def test_leeway_of_the_decade(self):
        p = self.party
        p.rules = rules()
        with mock.patch.object(p.brain, "year_of", lambda t, sure=False: t["year"], create=True):
            self.assertEqual([p._near({"year": y}, 1990) for y in (1984, 1985, 2004, 2005)], [False, True, True, False])
            p.rules = rules(without=("one_decade",))
            self.assertFalse(p._near({"year": 1989}, 1990))

    async def test_search_brings_other_artists(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "disco", artists="ABBA"))
        await p.tick()
        self.assertEqual(p._on_stage(), {"abba"})
        p.rules = rules(without=("one_decade",))
        songs = [song(2, "disco", votes=0, artists="ABBA"), *(song(i, "disco", votes=0, artists="Chic & Sister Sledge") for i in (3, 4)), song(5, "disco", votes=0)]
        with mock.patch.object(FakeMusic, "hits", lambda _: songs), mock.patch.object(FakeBrain, "genres", {t["uri"]: "disco" for t in songs}):
            await p._find(Need("disco", songs=3))
        self.assertEqual(sorted(ids(p.ideas)), [3, 5])

    async def test_every_reason_is_explained(self):
        p = self.party
        await self.online()
        await p.configure({"phase": "party", "decade": "1990"})
        p.ideas = [song(1, "rock", 100, 0, decade="1990", name="Basket Case (Radio Edit)"), song(2, "rock", 110, 0, decade="1990")]
        p.auto = ("rock", "Auto-DJ: Alle springen.")
        known = {"years": {"apple:1": 1994}, "languages": {"apple:1": "en"}, "peaks": {"apple:1": 3, "apple:2": 0},
                 "ranks": {"apple:1": 883_330}, "originals": {"apple:2": "Green Day"}}  # fmt: skip
        self.assertNotIn("facts", p.state()["upcoming"][0])  # only for the host
        with mock.patch.multiple(FakeBrain, **known):
            p.rules = rules(without=("version_original",))
            p.rules.phase = "party"
            await p.tick()
            state = p.state(facts=True)
        facts = {f["label"]: f["text"] for f in state["current"]["facts"]}
        self.assertEqual(list(facts), ["Auswahl", "Genre", "Phase", "Jahrzehnt", "Sprache", "Jahrgänge", "Stimmung", "Beliebtheit", "Original", "Version", "Reihenfolge"])
        self.assertEqual(facts["Phase"], "Rock passt zu „Party 100 %“")
        self.assertIn("Alle springen", facts["Genre"])
        self.assertIn("2 Gäste tanzen garantiert dazu", facts["Genre"])
        self.assertEqual(facts["Jahrzehnt"], "1994 erschienen, 90er. Im DJ-Pult gewählt: 90er")
        self.assertIn("Englisch. Keine Vorgabe", facts["Sprache"])
        self.assertIn("Platz 3", facts["Beliebtheit"])
        self.assertIn("88 von 100", facts["Beliebtheit"])
        self.assertIn("100 BPM", facts["Reihenfolge"])
        after = {f["label"]: f["text"] for f in state["upcoming"][0]["facts"]}
        self.assertIn("Alle springen", after["Genre"])  # also for the other songs of the block
        self.assertEqual(after["Original"], "Cover, im Original von Green Day")
        self.assertIn("Tempo steigt", after["Reihenfolge"])

    async def test_host_manages_genres(self):
        p = self.party
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(genres_module, "FILE", Path(folder) / "genres.json"):
            self.addCleanup(lambda: (genres_module.own.clear(), genres_module.edits.clear(), genres_module.apply("DE")))
            idea = {"about": "Disco aus Italien", "like": "disco", "from": 1980, "to": 1980, "songs": ["Ryan Paris Dolce Vita"]}
            p.brain.describe_genre = mock.AsyncMock(return_value=idea)
            p.brain.resort, p.brain.rename_genre = mock.Mock(), mock.Mock()
            await p.wish(song(1, "disco"))
            p.brain.classify = mock.AsyncMock(return_value=["italo_disco"])
            await p.save_genre({"name": " Italo  Disco "})
            self.assertEqual(p.wishes[0]["genre"], "italo_disco")
            self.assertEqual(rules_module.GENRE_NAMES["italo_disco"], "Italo Disco")
            with self.assertRaisesRegex(UserError, "gibt es schon"):
                await p.save_genre({"name": "italo disco"})
            with self.assertRaises(UserError):
                await p.save_genre({"name": ""})
            await p.save_genre({"key": "pop", "name": "Hits"})
            p.block_genre("italo_disco", True)
            p.block_genre("rock", True)
            self.assertTrue(p.rules.blocked("italo_disco"))
            genres_module.load()  # as after a restart
            genres_module.apply("DE")
            listed = {g["key"]: g for g in p.genres()}
            self.assertEqual((listed["pop"]["name"], listed["pop"]["edited"]), ("Hits", True))
            self.assertEqual((listed["italo_disco"]["like"], listed["italo_disco"]["blocked"]), ("disco", True))
            p.join("lea", "Lea", 1980, ["italo_disco", "disco"])
            p.forced = "italo_disco"
            p.delete_genre("italo_disco")
            p.delete_genre("pop")
            self.assertEqual((p.wishes[0]["genre"], p.guests["lea"]["genres"], p.forced), ("disco", ["disco"], None))
            self.assertEqual([i["params"]["genres"] for i in p.rules.items if i["kind"] == "block_genres"], [["rock"]])
            self.assertEqual(rules_module.GENRE_NAMES["pop"], "Pop")
            self.assertNotIn("italo_disco", rules_module.GENRE_NAMES)
            p.block_genre("rock", False)
            self.assertFalse(p.rules.blocked("rock"))
            with self.assertRaises(UserError):
                p.delete_genre("italo_disco")

    async def test_leads_over_to_a_wish(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "rock"))
        await p.tick()
        await p.wish(song(2, "schlager"), "lea")
        p.spare = [song(9, "pop", votes=0)]
        self.assertEqual(ids(p.state()["upcoming"]), [9])  # not the wish at once
        self.assertIn("leitet erst dorthin über", p.state()["waiting"][0]["why"][0])
        with mock.patch.object(FakeBrain, "next_genre", mock.AsyncMock(return_value=("pop", "Alle singen.", "", ""))) as ask:
            p.guests.clear()  # nobody named genres
            await p._choose_genre("rock")
        self.assertLessEqual(set(ask.await_args.args[0]), {"pop", "ndw", "swing", "discofox"})
        self.assertEqual((p.auto[0], p.focus["pop"][1]), ("pop", "de"))
        self.assertIn("Überleitung zum gewünschten Genre Schlager", lang.tell(p.auto[1]))
        p.auto = ("metal", "")
        await p._start(song(3, "latin", votes=0) | {"pos": 1})
        self.assertIsNone(p.auto)  # chosen for another crowd

    async def test_never_silent(self):
        p = self.party
        p.rules = rules(without=("same_crowd",))
        await self.online()
        await p.wish(song(1, "rock"))
        await p.tick()
        p.spare = [song(2, "metal", 90, 0), *(song(i, "latin", 100 + i, 0) for i in range(3, 8)), song(8, "rock", votes=0)]
        await p.report({"type": "ended", "serial": p.serial})
        self.assertEqual((p.current["uri"], p.current["genre"]), ("apple:3", "latin"))  # not related metal
        self.assertEqual([t["genre"] for t in p.plan()[0]][:3], ["latin"] * 3)  # the block goes on
        p.settings["autodj"], p.spare, p.ideas = False, [], []
        await p.report({"type": "ended", "serial": p.serial})
        self.assertIn("Wiederholung", lang.tell(p.current["why"][0]))

    async def test_skip_waits_for_the_chosen_genre(self):
        p = self.party
        await self.online()
        await p.wish(song(1, "rock"))
        await p.tick()
        p.spare = [song(2, "latin", votes=0)]
        p.change_genre("disco")

        async def find():
            await asyncio.sleep(0.4)
            p.ideas.append(song(5, "disco", votes=0))

        await asyncio.gather(p.skip(), find())
        self.assertEqual(p.current["genre"], "disco")
        self.assertFalse(p._welcome(song(6, "swing", name="Sleigh Ride")))

    async def test_chosen_genre_gets_a_full_block(self):
        p = self.party  # Auto-DJ off, other wishes waiting: the host decides
        await p.configure({"autodj": False, "phase": "party"})
        await p.wish(song(1, "pop"))
        await p.wish(song(2, "soul"))
        await self.online()
        await p.tick()
        p.change_genre("techno")

        async def find(need):
            self.assertEqual(need.genre, "techno")
            found = [song(10 + len(p.history) * 10 + i, "techno", 130 + len(p.history), 0) for i in range(need.songs)]
            p.ideas += found
            return found

        with mock.patch.object(p, "_find", find):
            await p.tick()
            await p.thinking
            self.assertEqual([t["genre"] for t in p.plan()[0]], ["techno"] * 4 + ["soul"])
            played = []
            for _ in range(5):
                await p.report({"type": "ended", "serial": p.serial})
                played.append(p.current["genre"])
        self.assertEqual(played, ["techno"] * 4 + ["soul"])
        self.assertIsNone(p.chosen)

    async def test_host_learns_that_a_chosen_genre_has_no_songs(self):
        p = self.party
        await p.configure({"autodj": False, "phase": "night"})
        await self.online()
        p.rules = rules()
        p.change_genre("techno")
        least = []

        async def find(need):
            least.append(p._party_only("techno"))
            return []

        with mock.patch.object(p, "_find", find):
            await p._think(Need("techno", songs=4))
            self.assertEqual((p.chosen, p.message()), ("techno", ""))  # once more without the party playlists
            await p._think(Need("techno", songs=4))
        self.assertEqual((least, p.chosen), ([1, 0], None))
        p.error = ""  # as when the running song plays on
        self.assertIn("Techno", lang.tell(p.message()))
        p.change_genre("trance")
        self.assertEqual(p.message(), "")

    async def test_genre_has_to_suit_the_phase(self):
        p = self.party
        await p.configure({"phase": "party"})
        p.change_genre("ballad")  # the host may choose any genre
        await p.configure({"volume": 40})
        self.assertEqual(p.forced, "ballad")
        p.ideas = [song(9, "ballad", votes=0)]
        self.assertEqual(ids(p.plan()[0])[:1], [9])
        p.ideas = []
        p.change_genre("")
        await p.wish(song(1, "ballad"), "lea")
        self.assertEqual((p.plan()[0], len(p.state()["waiting"])), ([], 1))
        p.change_genre("metal")
        await p.configure({"phase": "slow"})
        self.assertIsNone(p.chosen)
        self.assertEqual(ids(p.plan()[0]), [1])
        await p.configure({"phase": ""})
        self.assertNotIn("ballad", p.rules.auto_genres(None, liked={"ballad"})[0])
        p.change_genre("ballad")
        self.assertEqual(p.forced, "ballad")

    async def test_guest_changes_details(self):
        await self.party.wish(song(1, "rock"), "lea")
        self.party.join("lea", "Lena", 1972, ["disco"])
        self.assertEqual(self.party.state("lea")["profile"], {"name": "Lena", "year": 1972, "genres": ["disco"]})
        self.assertEqual((self.party.wishes[0]["by"], len(self.party.guests)), ("Lena", 2))
        self.assertEqual(self.party.brain.guests, [0, 0, 1, 0, 0, 1])
        self.assertIsNone(self.party.state("stranger")["profile"])

    async def test_genres_guests_dance_to(self):
        for bad in ([], ["dinner"], ["nonsense"], None, "rock"):
            with self.assertRaises(UserError):
                self.party.join("x", "X", 1990, bad)
        self.party.join("x", "X", 1990, ["latin", "disco"])
        self.party.join("y", "Y", 1990, ["latin"])
        await self.party._choose_genre("pop")
        self.assertEqual(set(self.party.brain.options), {"rock", "latin", "disco"})
        wishes = [song(1, "disco", at=1), song(2, "latin", at=2)]
        out, _ = plan(wishes=wishes, dancers=self.party.dancers(), autodj=False)
        self.assertEqual(out[0]["genre"], "latin")
        self.assertIn("Dazu tanzen die meisten Gäste“: 2 Gäste", out[0]["why"][0])
        self.party.guests["y"].pop("genres")  # joined before genres were asked for
        self.assertIsNone(self.party.state("y")["name"])

    async def test_auto_genre_follows_rules(self):
        await self.party._choose_genre("rock")
        self.assertNotIn("rock", self.party.brain.options)
        self.assertNotIn("metal", self.party.brain.options)  # related
        self.assertTrue(lang.tell(self.party.auto[1]).startswith("Auto-DJ: passt"))

    async def test_late_genres_alternate(self):
        self.make({"kind": "late", "params": {"every": 1}})
        self.party.history = [song(i, g) for i, g in enumerate(("metal", "techno", "disco"))]
        with mock.patch("rules.clock_now", return_value=60):
            await self.party._choose_genre("disco")
        self.assertEqual(self.party.auto[0], "ballermann")
        self.assertIn("Später am Abend härter", lang.tell(self.party.auto[1]))

    async def test_wishes_wait_for_late_night(self):
        self.make({"kind": "late", "params": {"from": "22:00", "to": "23:00"}})
        with mock.patch("rules.clock_now", return_value=20 * 60):
            self.assertEqual((await self.party.wish(song(1, "techno")))["opens"], "22:00")
            state = self.party.state()
            self.assertEqual((len(state["upcoming"]), state["waiting"][0]["opens"]), (0, "22:00"))

    async def test_history_time(self):
        self.party.history = [song(1, "rock", at=time.time() - 7200)]
        self.party.history[0]["at"] = time.time() - 7200
        self.party.rules = rules({"kind": "no_repeat", "params": {"hours": 1}}, without=("no_repeat",))
        await self.party.wish(song(1, "rock"), "lea")


def used_texts():
    """Every text for people in the code, English as it stands there."""
    root, out = Path(__file__).parent, set()

    def literals(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.add(node.value)
        elif isinstance(node, ast.IfExp):
            literals(node.body)
            literals(node.orelse)
        elif isinstance(node, ast.Subscript):
            literals(node.value)
        elif isinstance(node, ast.Dict):
            [literals(v) for v in node.values]
        elif isinstance(node, ast.Call):
            [literals(a) for a in node.args]

    for file in root.glob("*.py"):
        if file.name == Path(__file__).name:
            continue
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args:
                if node.func.id in ("T", "UserError", "word", "number"):
                    literals(node.args[0])
                elif node.func.id == "add":  # labels of the facts
                    literals(node.args[0])
                elif node.func.id == "N":
                    [literals(a) for a in node.args[1:]]
    r = rules_module
    out |= {*r.GENRE_NAMES.values(), *r.DECADES.values(), *(n for n, _ in r.LANGUAGES.values()), *r.LANGUAGE_NAMES.values(), *r.OCCASIONS}
    out |= {*(n for n, _ in r.COUNTRIES.values()), *(n for local in r.LOCAL.values() for n, _ in local.values()), *(p[0] for p in r.PHASES.values())}
    out |= {*(t for group in r.GROUPS.values() for t in group), *(t for kind in r.KINDS.values() for t in kind[1:3])}
    out |= {p["label"] for kind in r.KINDS.values() for p in kind[3].values()} | {i["params"]["text"] for i in DEFAULT if i["kind"] == "text"}
    out |= {*brain_module.MOODS.values(), *brain_module.BIRTH_YEARS, "Radio edit", "Remix", "Live version", "Long version", "Folk Music", "Folk-Pop Dance Hits", "Quirky Party Hits"}
    for file in (root / "web").glob("*"):
        if file.suffix == ".png":
            continue
        text = file.read_text()
        head, _, script = text.partition("<script") if file.suffix == ".html" else ("", "", text if file.suffix == ".js" else "")
        head = re.sub(r"<style>.*?</style>", "", head, flags=re.S)
        out |= {t.strip() for t in re.findall(r">([^<>]+)<", head)} | set(re.findall(r' (?:placeholder|aria-label|title)="([^"]+)"', head))
        for call in re.finditer(r"\b(?:say|many)\(", script):
            quote, depth, literal = "", 1, ""
            for c in script[call.end() :]:  # the first argument, for many() all of them
                if quote:
                    if c == quote:
                        quote = ""
                        out.add(literal)
                    literal += c
                elif c == "'":
                    quote, literal = c, ""
                else:
                    depth += (c in "([{") - (c in ")]}")
                    if not depth or c == "," and depth == 1 and call[0] == "say(":
                        break
    return {t for t in out if re.search(r"[A-Za-z]|\d–\d", t)}


class PushTest(unittest.IsolatedAsyncioTestCase):
    """The example of RFC 8291, and who may be written to."""

    keys = {"p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", "auth": "BTBZMqHH6r4Tts7J_aSIgg"}

    def test_encryption(self):
        from cryptography.hazmat.primitives.asymmetric import ec

        own = ec.derive_private_key(int.from_bytes(push_module.unpack("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")), ec.SECP256R1())
        got = push_module.encrypt(b"When I grow up, I want to be a watermelon", **self.keys, salt=push_module.unpack("DGv6ra1nlYgDCS1FRnbzlw"), own=own)
        self.assertEqual(push_module.pack(got), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_only_real_push_services(self):
        def ok(endpoint, **keys):
            return push_module.checked({"endpoint": endpoint, "keys": self.keys | keys}) is not None

        for good in ("https://fcm.googleapis.com/fcm/send/x", "https://web.push.apple.com/x", "https://updates.push.services.mozilla.com/wpush/v2/x"):
            self.assertTrue(ok(good), good)
        for bad in ("http://fcm.googleapis.com/x", "https://localhost/x", "https://127.0.0.1:8420/api/host/skip", "https://fcm.googleapis.com.evil.example/x",
                    "https://evil.example/fcm.googleapis.com", "https://a@fcm.googleapis.com/x", "https://fcm.googleapis.com:22/x", "https://push.apple.com.x/", 5, None):  # fmt: skip
            self.assertFalse(ok(bad), bad)
        self.assertFalse(ok("https://web.push.apple.com/x", auth="AAAA"))
        self.assertFalse(ok("https://web.push.apple.com/x", p256dh="BAAA"))
        self.assertIsNone(push_module.checked({"endpoint": "https://web.push.apple.com/x"}))

    async def test_signed_and_dropped_when_gone(self):
        class Answer:
            status = 201

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def raise_for_status(self):
                pass

        http, to = mock.Mock(post=mock.Mock(return_value=Answer())), {"endpoint": "https://web.push.apple.com/x"} | self.keys
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(push_module, "KEY_FILE", Path(folder) / "key"):
            self.assertTrue(await push_module.send(http, to, {"title": "Hi"}))
            self.assertEqual((Path(folder) / "key").stat().st_mode & 0o777, 0o600)
            headers, key = http.post.call_args.kwargs["headers"], push_module.private_key().public_key()
            self.assertIn(push_module.public_key(), headers["Authorization"])
        token = headers["Authorization"].removeprefix("vapid t=").split(",")[0]
        self.assertEqual(push_module.jwt.decode(token, key, ["ES256"], audience="https://web.push.apple.com")["sub"], push_module.CONTACT)
        self.assertFalse(http.post.call_args.kwargs["allow_redirects"])
        Answer.status = 410
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(push_module, "KEY_FILE", Path(folder) / "key"):
            self.assertFalse(await push_module.send(http, to, {}))


class LanguageTest(unittest.TestCase):
    def test_everything_is_translated(self):
        for code, texts in lang.MESSAGES.items():
            if code == "en":
                continue
            self.assertEqual(sorted(used_texts() - texts.keys()), [], f"missing in locales/{code}.json")
            self.assertEqual(sorted(texts.keys() - used_texts() ), [], f"no longer used in locales/{code}.json")
            for english, other in texts.items():
                self.assertEqual(set(re.findall(r"{\w+}", english)), set(re.findall(r"{\w+}", other)), english)

    def test_the_browser_decides(self):
        for header, code in {
            "": "en", "de": "de", "de-AT,de;q=0.9,en;q=0.8": "de", "en-US,en;q=0.9,de;q=0.8": "en", "fr,de;q=0.7,en;q=0.3": "de",
            "fr-FR": "en", "en;q=0.2,de;q=0.9": "de", "de;q=0,en": "en", "*;q=x": "en",
        }.items():  # fmt: skip
            self.assertEqual(lang.choose(header), code, header)

    def test_one_plan_in_two_languages(self):
        out, _ = make_plan(Situation(rules=rules(), wishes=[song(1, "classic", 100, 2), song(2, "classic", 120)], autodj=False))
        out = json.loads(json.dumps(out))  # reasons survive being saved
        german = told(out)
        lang.current.set("en")
        try:
            english = told(out)
            self.assertEqual(genres_module.sorted_names()["classic"], "Classical")
            self.assertEqual(str(UserError("“{genre}” exists already", genre="Pop")), "“Pop” exists already")
        finally:
            lang.current.set("de")
        self.assertIn("It is time for Classical, to start with. There are open wishes only for this genre", english[0]["why"])
        self.assertIn("Klassik ist dran, zum Start. Nur dafür gibt es offene Wünsche", german[0]["why"])
        self.assertIn("Wish from Lea, 2 votes", english[0]["why"])
        self.assertIn("Tempo steigt von 100 auf 120 BPM", german[1]["why"])

    def test_rules_are_shown_in_the_language_of_the_reader(self):
        german = Rules().describe()["items"][-1]["params"]["text"]
        self.assertIn("Stimmen", german)
        r = Rules([{"kind": "text", "params": {"text": german}}, {"kind": "text", "params": {"text": "Kein Karneval"}}])
        self.assertIn("votes", r.texts[0])  # known texts are stored in English, own ones as they are
        self.assertEqual(r.texts[1], "Kein Karneval")

    def test_sentences(self):
        self.assertEqual(lang.tell(lang.sentences("sing along!", "", "focus on pop.", "it is late")), "Sing along! Focus on pop. It is late")

    def test_pages(self):
        for file in (Path(__file__).parent / "web").glob("*.html"):
            source = file.read_text()
            german = lang.page(source)
            self.assertIn('<html lang="de">', german)
            self.assertEqual(source.partition("<script")[2], german.partition("<script")[2])
            self.assertEqual((source.count("<"), source.count("\n")), (german.count("<"), german.count("\n")))
            self.assertEqual('placeholder="Song or artist"' in source, 'placeholder="Lied oder Interpret"' in german)


if __name__ == "__main__":
    unittest.main()
