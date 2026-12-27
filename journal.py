"""The diary of the parties: which song played and why, what guests and the DJ did, and what went wrong.

One file per day in logs/, one JSON object per line, everything in English, so that people and language models can read it
later. It stays on this computer. Guests appear under a short tag, their name and year of birth only where they sign up.
The host page shows it in the language of the browser, "texts" holds the messages from which that is made."""

import contextlib
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from lang import N, T, join, speak
from rules import DECADES, GENRE_NAMES, LANGUAGES, PHASES

FOLDER = Path(__file__).parent / "logs"
SONG = ("uri", "name", "artists", "genre", "year", "bpm")
_on = False  # only the running app keeps a diary, not the tests


def write(event: str, **data):
    """Add a line. A full disk must not stop the party."""
    if not _on:
        return
    now = datetime.now().astimezone()
    if now.hour < 6:  # what happens after midnight still belongs to the evening before
        day = datetime.fromtimestamp(now.timestamp() - 6 * 3600)
    else:
        day = now
    with contextlib.suppress(OSError, TypeError, ValueError):
        said = speak("en", data)
        texts = {k: v for k, v in data.items() if said[k] != v and not isinstance(v, tuple)}
        entry = {"at": now.isoformat(timespec="seconds"), "event": event} | said | ({"texts": texts} if texts else {})
        line = json.dumps(entry, ensure_ascii=False)
        file = FOLDER / f"{day:%Y-%m-%d}.jsonl"
        with open(file, "a", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
            f.write(line + "\n")


def song(track: dict) -> dict:
    """What identifies a song and how the Auto-DJ sees it."""
    return {k: track[k] for k in SONG if track.get(k)}


class Handler(logging.Handler):
    """The messages of the program as well, for finding errors."""

    def emit(self, record: logging.LogRecord):
        with contextlib.suppress(Exception):
            text = record.getMessage()
            trace = {"trace": logging.Formatter().formatException(record.exc_info)} if record.exc_info else {}
            write("log", level=record.levelname.lower(), text=text, **trace)


def start():
    global _on
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    _on = True
    logging.getLogger().addHandler(Handler())


# --- reading it, for the host page

DID = {
    "join": T("Signed up or changed the profile"),
    "wish": T("Wished for a song"),
    "vote": T("Voted for a song"),
    "withdraw": T("Withdrew a wish or vote"),
    "push": T("Changed the notifications"),
    "search": T("Searched"),
    "proposals": T("Asked for proposals"),
    "play": T("Played a song at once"),
    "remove": T("Removed a song"),
    "genres": T("Changed a genre"),
    "genres/delete": T("Deleted a genre"),
    "genres/block": T("Blocked or allowed a genre"),
    "guest/remove": T("Removed a guest"),
    "order": T("Changed the order"),
    "pause": T("Paused or went on"),
    "event": T("Started a new party"),
    "jump": T("Jumped to a song"),
    "skip-block": T("Skipped the next genre"),
    "extend": T("Made the block longer"),
    "skip": T("Went on to the next song"),
    "genre": T("Chose a genre"),
    "save": T("Saved the playlist"),
    "settings": T("Changed the settings"),
    "rules": T("Changed the rules"),
    "rules/understand": T("Described a rule"),
}
PLAIN = {
    "app started": T("The app has started"),
    "app stopped": T("The app has stopped"),
    "big screen connected": T("The big screen is connected"),
    "big screen gone": T("The big screen is gone"),
}
KINDS = {"song": "songs", "song over": "songs", "guest": "guests", "notification": "guests", "dj": "dj", "rules": "dj", "genre planned": "autodj"}
SHOWN = 100


def days() -> list[str]:
    """The evenings with a diary, the latest first."""
    return sorted((f.stem for f in FOLDER.glob("*.jsonl") if re.fullmatch(r"\d{4}-\d\d-\d\d", f.stem)), reverse=True)


def read(day: str, kind: str, limit: int, names: dict[str, str]) -> tuple[list[dict], bool]:
    """The latest entries of an evening in words and whether there are more. The names of the guests are given by their tag."""
    if day not in days():
        return [], False
    lines = (FOLDER / f"{day}.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    names, out = dict(names), []
    for line in lines:  # those who are gone by now
        if '"did": "join"' in line and (e := _entry(line)) and isinstance(what := e.get("what"), dict) and what.get("name"):
            names.setdefault(e.get("who"), str(what["name"]))
    for i in range(len(lines) - 1, -1, -1):
        if (e := _entry(lines[i])) is None:
            continue
        of = KINDS.get(e["event"], "program")
        if kind and of != kind or not kind and e.get("level") == "info":
            continue
        if len(out) >= limit:
            return out, True
        with contextlib.suppress(KeyError, TypeError, AttributeError, ValueError):  # a line of another version
            out.append({"id": i, "at": datetime.fromisoformat(e["at"]).timestamp(), "kind": of} | _words(e | (e.get("texts") or {}), names))
    return out, False


def _entry(line: str) -> dict | None:
    with contextlib.suppress(ValueError):
        entry = json.loads(line)
        if isinstance(entry, dict) and isinstance(entry.get("event"), str):
            return entry
    return None


def _title(track: dict) -> str:
    return " – ".join(filter(None, (track.get("artists"), track.get("name")))) or str(track.get("uri", ""))


def _choice(key: str, value):
    """A chosen value in words."""
    names = {"genre": GENRE_NAMES, "phase": {k: p[0] for k, p in PHASES.items()}, "decade": DECADES, "language": {k: n for k, (n, _) in LANGUAGES.items()}}
    if key in names and isinstance(value, str) and (value in names[key] or not value):
        return T(names[key].get(value) or "Automatic")
    if isinstance(value, bool):
        return T("yes") if value else T("no")
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


LABELS = {
    "phase": T("Phase"), "genre": T("Genre"), "decade": T("Decade"), "language": T("Language"), "occasion": T("Occasion"), "country": T("Country or region"),
    "volume": T("Volume"), "autodj": T("Auto-DJ"), "title": T("Name of the party"),
}  # fmt: skip


def _words(e: dict, names: dict[str, str]) -> dict:
    """An entry for people: who or what, a note and the details."""

    def name(tag) -> str | dict:
        return names.get(tag) or T("Guest")

    event = e["event"]
    if event == "song":
        t = e["song"]
        facts = [_choice("genre", t.get("genre") or "other"), T(DECADES[t["decade"]]) if t.get("decade") in DECADES and t["decade"] else "", T("{n} BPM", n=round(t["bpm"])) if t.get("bpm") else ""]
        fans = [name(g) for g in e.get("votes") or []]
        return {
            "title": _title(t), "note": join(facts, " · "), "genre_why": e.get("why_genre"), "why": e.get("why") or [],
            "fans": T("Wished or voted for by {names}", names=join(fans)) if fans else None,
        }  # fmt: skip
    if event == "song over":
        heard = f"{e['seconds'] // 60}:{e['seconds'] % 60:02}"
        return {"title": _title(e["song"]), "note": T("Played to the end") if e["how"] == "played to the end" else T("Ended early after {time}", time=heard)}
    if event == "genre planned":
        return {"title": T("Next genre: {genre}", genre=_choice("genre", e["genre"])), "note": "", "why": [e["why"]] if e.get("why") else []}
    if event == "notification":
        return {"title": T("Notification to {name}", name=name(e.get("guest"))), "note": join([e.get("title"), e.get("body")], ": ")}
    if event == "log":
        return {"title": e["text"], "note": "", "bad": e.get("level") != "info", "trace": e.get("trace")}
    if event == "rules":
        return {"title": DID["rules"], "note": join([N(len(e.get("changed") or []), "{n} changed", "{n} changed"), N(len(e.get("removed") or []), "{n} removed", "{n} removed")]), "who": T("DJ")}
    if event in ("dj", "guest"):
        what = e.get("what") or {}
        did = T("Voted against a song") if e["did"] == "vote" and what.get("vote") == -1 else DID.get(e["did"], e["did"])
        if isinstance(what.get("song"), dict):
            note = _title(what["song"])
        elif e["did"] == "settings":
            note = join([join([LABELS.get(k, k), _choice(k, v)], ": ") for k, v in what.items()])
        elif e["did"] == "guest/remove":
            note = name(what.get("id"))
        else:
            note = join([_choice("genre" if k == "key" else k, v) for k, v in what.items() if k in ("q", "genre", "key", "decade", "language", "text", "name", "year") and v not in ("", None)])
        found = what.get("found") if isinstance(what.get("found"), list) else what.get("songs") or []
        return {
            "title": did, "who": T("DJ") if event == "dj" else name(e.get("who")), "note": note, "why": found[:20],
            "refused": T("Refused: {reason}", reason=e["refused"]) if e.get("refused") else None,
        }  # fmt: skip
    return {"title": PLAIN.get(event, event), "note": ""}
