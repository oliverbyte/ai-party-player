"""Genres the host adds or changes on the host page. They are kept in genres.json and behave like the built-in ones.

An own genre is related to a built-in one and takes over what the rules know about it: the phases it suits,
who dances to it and what may follow. All tables of rules.py are changed in place, so every module sees them."""

import copy
import json
import re
import unicodedata

import rules as r
from lang import spellings, word
from music import ROOT, UserError

FILE = ROOT / "genres.json"
MOST = 30  # own genres
SETS = ("NICHE", "CALM", "HOMELY", "NOT_DANCED", "REMAKES")
TABLES = ("GENRE_NAMES", "GENRES", "SEARCHES", "RELATED", "HARSH", "CROWDS", "PHASES", "DATED", "GENRE_ERAS", "NEAR", "DANCED_TO", "DANCE_TEMPO", *SETS)
BUILT_IN = {name: copy.deepcopy(getattr(r, name)) for name in TABLES}
YEARS = [int(d) for d in r.DECADES if d]

own: dict[str, dict] = {}  # key -> name, about, like, from, to, songs
edits: dict[str, dict] = {}  # built-in genre -> name and about of the host


def load():
    own.clear()
    edits.clear()
    try:
        data = json.loads(FILE.read_text())
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        raise UserError("{file} cannot be read: {error}", file=FILE.name, error=str(e)) from e
    for key, entry in (data.get("own") or {}).items():
        if key not in BUILT_IN["GENRE_NAMES"]:  # it may have become a built-in one
            own[key] = check(entry, key, unique=False)
    edits.update({k: v for k, v in (data.get("edits") or {}).items() if k in BUILT_IN["GENRE_NAMES"] and k != "other"})


def save():
    temp = FILE.with_suffix(".tmp")
    temp.write_text(json.dumps({"own": own, "edits": edits}, ensure_ascii=False, indent=2) + "\n")
    temp.replace(FILE)


def text(value, most: int) -> str:
    return re.sub(r"\s+", " ", value if isinstance(value, str) else "").strip()[:most]


def check(entry: dict, key: str = "", unique: bool = True) -> dict:
    """A clean copy of what the host or the model wrote. Fields that make no sense are left empty."""
    name = text(entry.get("name"), 30)
    if not name:
        raise UserError("Please give the genre a name")
    taken = {s.casefold() for k, n in r.GENRE_NAMES.items() if k != key for s in spellings(n)}
    if unique and name.casefold() in taken:
        raise UserError("“{genre}” exists already", genre=name)
    like = text(entry.get("like"), 30)
    first, last = (y if (y := entry.get(k)) in YEARS else None for k in ("from", "to"))
    if first and last and first > last:
        first, last = last, first
    songs = entry.get("songs") if isinstance(entry.get("songs"), list) else []
    return {
        "name": name, "about": text(entry.get("about"), 300),
        "like": like if like in BUILT_IN["GENRE_NAMES"] and like != "other" else "",
        "from": first, "to": last, "songs": [s for s in (text(s, 100) for s in songs) if s][:12],
    }  # fmt: skip


def alphabetical(name: str) -> str:
    return unicodedata.normalize("NFKD", name.casefold())


def sorted_names() -> dict[str, str]:
    """The names for lists on the pages, from A to Z with "other" at the end."""
    def order(item: tuple[str, str]) -> tuple:
        return item[0] == "other", alphabetical(item[1])

    return dict(sorted(((k, word(n)) for k, n in r.GENRE_NAMES.items()), key=order))


def new_key(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name.casefold().replace("ß", "ss")).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:24] or "genre"
    key, n = base, 2
    while key in r.GENRE_NAMES or key in r.LEGACY:
        key, n = f"{base}_{n}", n + 1
    return key


def apply(country: str):
    """Set up all tables for the country and the genres of the host."""
    for name, before in BUILT_IN.items():
        table, before = getattr(r, name), copy.deepcopy(before)
        table.clear()
        (table.extend if isinstance(table, list) else table.update)(before)
    r.set_country(country)
    if country not in r.GERMAN_SPEAKING:
        r.NICHE |= {"ndw", "discofox"}
        r.PHASES["couples"] = (r.PHASES["couples"][0], r.COUPLES_ABROAD[0], list(r.COUPLES_ABROAD[1]))
    for key, edit in edits.items():
        r.GENRE_NAMES[key] = edit.get("name") or r.GENRE_NAMES[key]
        r.GENRES[key] = edit.get("about") or r.GENRES[key]
    other = {t: getattr(r, t).pop("other") for t in ("GENRE_NAMES", "GENRES")}
    for key, g in own.items():
        _add(key, g, g["like"] or "pop")
    for table, value in other.items():
        getattr(r, table)["other"] = value  # stays the last one


def _add(key: str, g: dict, like: str):
    r.GENRE_NAMES[key] = g["name"]
    r.GENRES[key] = f"{g['about'] or g['name']} (more special than {like}, so it comes first)"
    for table in (r.RELATED, r.HARSH):
        table += [{key, *pair - {like}} for pair in table if like in pair and key not in pair]
    r.RELATED.append({key, like})
    for crowd in r.CROWDS:
        if like in crowd:
            crowd.add(key)
    for _, _, genres in r.PHASES.values():
        if like in genres:
            genres.append(key)
    for name in SETS:
        if like in getattr(r, name):
            getattr(r, name).add(key)
    for table in (r.DATED, r.DANCE_TEMPO, r.DANCED_TO, r.NEAR):
        if like in table:
            table[key] = copy.copy(table[like])
    first, last = r.GENRE_ERAS.get(like, (YEARS[0], YEARS[-1]))
    if g["from"] or g["to"] or like in r.GENRE_ERAS:
        r.GENRE_ERAS[key] = (g["from"] or min(first, g["to"] or first), g["to"] or max(last, g["from"] or last))
    if g["songs"]:
        r.SEARCHES[key] = g["songs"]
