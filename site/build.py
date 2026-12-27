"""Builds the website into _site. Genres, phases and rules come from the code, the documentation from README.md."""

import html
import json
import re
import shutil
import sys
from pathlib import Path

import markdown

SITE = Path(__file__).parent
ROOT = SITE.parent
OUT = ROOT / "_site"
sys.path.insert(0, str(ROOT))

from rules import DEFAULT, GENRE_NAMES, GROUPS, KINDS, PHASES  # noqa: E402


def items(texts) -> str:
    return "".join(f"<li>{html.escape(t)}</li>" for t in texts)


def rules() -> str:
    """The default rules that are switched on, by group."""
    out = []
    for group, (title, *_) in GROUPS.items():
        mine = [r for r in DEFAULT if KINDS[r["kind"]][0] == group and r.get("on", True)]
        if group == "text" or not mine:
            continue
        rows = "".join(f"<dt>{html.escape(KINDS[r['kind']][1])}</dt><dd>{html.escape(KINDS[r['kind']][2])}</dd>" for r in mine)
        out.append(f"<details><summary>{html.escape(title)} <span>{len(mine)}</span></summary><dl>{rows}</dl></details>")
    return "".join(out)


def fill(name: str, **values: str):
    page = (SITE / name).read_text()
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)
    if left := re.findall(r"{{\w+}}", page):
        sys.exit(f"{name}: nothing to put in for {left}")
    (OUT / name).write_text(page)


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    shutil.copytree(SITE / "img", OUT / "img")
    shutil.copy(SITE / "site.css", OUT)
    genres = sorted((n for g, n in GENRE_NAMES.items() if g != "other"), key=str.casefold)
    phases = [name for key, (name, *_) in PHASES.items() if key]
    fill("index.html", genres=items(genres), genre_count=str(len(genres)), phases=items(phases), phase_count=str(len(phases)), rules=rules())
    readme = (ROOT / "README.md").read_text().replace("](site/img/", "](img/")
    converter = markdown.Markdown(extensions=["tables", "fenced_code", "toc", "sane_lists"], extension_configs={"toc": {"toc_depth": "2-3"}})
    fill("docs.html", docs=converter.convert(readme), toc=converter.toc)
    print(json.dumps({"genres": len(genres), "phases": len(phases), "rules": len(DEFAULT)}))


if __name__ == "__main__":
    main()
