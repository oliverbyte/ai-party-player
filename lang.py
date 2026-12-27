"""Languages of the pages. English is written in the code, every other language is a file in locales/.

A text that depends on the reader is not a string but a small message made with T(), which can be kept, saved as
JSON and put into other messages. tell() turns it into words in the language of the current request."""

import json
import re
from contextvars import ContextVar
from pathlib import Path

FOLDER = Path(__file__).parent / "locales"
MESSAGES: dict[str, dict[str, str]] = {"en": {}}
MESSAGES |= {f.stem: json.loads(f.read_text()) for f in sorted(FOLDER.glob("*.json"))}
NAMES = {code: texts.pop("@language", "English" if code == "en" else code) for code, texts in MESSAGES.items()}  # for the model

current: ContextVar[str] = ContextVar("language", default="en")


def T(text: str, **values) -> dict:
    """A message, for example T("Hello {name}", name="Lea"). Values may be messages too."""
    return {"$t": text} | values


def N(n: int, one: str, many: str) -> dict:
    """A message with a number, for example N(2, "{n} vote", "{n} votes")."""
    return T(one if n == 1 else many, n=n)


def join(parts: list, by: str = ", ") -> dict:
    return {"$join": [p for p in parts if p], "by": by}


def sentences(*parts) -> dict:
    """Several messages one after the other, each as a sentence."""
    return {"$sentences": [p for p in parts if p]}


def each(texts: dict[str, str]) -> dict:
    """The same text in several languages, written by the model."""
    return {"$each": texts}


def tell(what):
    """Everything in it that is a message as words in the current language."""
    if isinstance(what, list | tuple):
        return [tell(w) for w in what]
    if not isinstance(what, dict):
        return what
    if "$t" in what:
        text = MESSAGES[current.get()].get(what["$t"], what["$t"])
        values = {k: tell(v) for k, v in what.items() if k != "$t"}
        return text.format(**values) if values else text
    if "$join" in what:
        return what["by"].join(filter(None, tell(what["$join"])))
    if "$sentences" in what:
        text = ". ".join(p[:1].upper() + p[1:].rstrip(". ") for p in tell(what["$sentences"]) if p)
        return re.sub(r"([!?…])\. ", r"\1 ", text)
    if "$each" in what:
        texts = what["$each"]
        return texts.get(current.get()) or texts.get("en") or next(iter(texts.values()), "")
    return {k: tell(v) for k, v in what.items()}


def speak(code: str, what):
    """The same in a certain language, for readers who are not asking right now."""
    token = current.set(code if code in MESSAGES else "en")
    try:
        return tell(what)
    finally:
        current.reset(token)


def word(text: str) -> str:
    """The text itself in the current language."""
    return tell(T(text))


def spellings(text: str) -> set[str]:
    """The text in all languages."""
    return {text, *(texts[text] for texts in MESSAGES.values() if text in texts)}


def original(text: str) -> str:
    """The English text if this is its translation, so that others can read it in their language."""
    return next((en for texts in MESSAGES.values() for en, other in texts.items() if other == text), text)


def choose(accepted: str) -> str:
    """The best language for a browser, by its header Accept-Language."""
    wanted = []
    for part in accepted.split(","):
        code, _, quality = part.partition(";")
        try:
            weight = float(quality.partition("=")[2] or 1)
        except ValueError:
            weight = 0
        if weight > 0:
            wanted.append((-weight, len(wanted), code.strip().casefold().split("-")[0]))
    return next((code for *_, code in sorted(wanted) if code in MESSAGES), "en")


def page(html: str) -> str:
    """A page in the current language. What its script shows is translated there, see common.js."""
    texts = MESSAGES[current.get()]
    head, script, rest = html.partition("<script")

    def swap(m: re.Match) -> str:
        text = m[1].strip()
        return m[0].replace(text, texts.get(text, text), 1) if text else m[0]

    head = re.sub(r"(?<=>)([^<>]+)(?=<)", swap, head)
    head = re.sub(r'(?<=(?:holder|-label|.title)=")([^"]+)', swap, head)
    return head.replace('<html lang="en">', f'<html lang="{current.get()}">', 1) + script + rest
