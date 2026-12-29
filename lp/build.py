#!/usr/bin/env python3
"""Puts the landing page together: src/*.html -> index.html, guide.html (English) and pl/ (Polish).

    python3 lp/build.py                               plain static files, relative paths
    python3 lp/build.py --url https://example.com     also writes canonical, hreflang and og: tags

Both languages live side by side in the sources, so neither can fall behind:

    {%English||Polski%}                a text in both languages
    <!--include name-->                src/_name.html
    <!--shot name--> … <!--/shot-->    a screenshot; one line per numbered spot of shots.json
    <!--find--> … <!--/find-->         "goal => Click > Click", one per line

Standard library only. The result is committed, so publishing means copying the folder.
"""
from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"
PAGES = ("index.html", "guide.html")
LANGS = ("en", "pl")
SHOTS = json.loads((SRC / "shots.json").read_text(encoding="utf-8"))


def lines(block: str) -> list[str]:
    return [line.strip() for line in block.strip().splitlines() if line.strip()]


def shot(match: re.Match) -> str:
    """A screenshot in both themes with numbered spots and the list that explains them."""
    name, labels = match[1], lines(match[2])
    alt, labels = labels[0], labels[1:]
    width, height = SHOTS[name]["size"]
    spots = [spot for spot in SHOTS[name]["pts"] if spot]
    if len(labels) > len(spots):
        raise SystemExit(f"shot {name}: {len(labels)} labels for {len(spots)} spots")
    dots = "".join(
        f'<i class="spot{" above" if w < 18 else ""}" style="left:{x}%;top:{y}%;width:{w}%;height:{h}%"><b>{n}</b></i>'
        for n, (x, y, w, h) in enumerate(spots[:len(labels)], 1))
    images = "".join(
        f'<img class="on-{theme}" src="{{{{base}}}}assets/img/{name}-{theme}.webp" '
        f'width="{width}" height="{height}" loading="lazy" decoding="async" alt="{alt}">'
        for theme in ("light", "dark"))
    items = "".join(f"<li>{label}</li>" for label in labels)
    small = " small" if width < 1300 else ""
    return (f'<figure class="shot{small}"><div class="shot-frame">{images}{dots}</div>'
            f"<ol>{items}</ol></figure>" if labels else
            f'<figure class="shot{small}"><div class="shot-frame">{images}</div></figure>')


def find(match: re.Match) -> str:
    rows = []
    for line in lines(match[1]):
        goal, path = line.split(" => ")
        steps = "".join(f"<span>{step.strip()}</span>" for step in path.split(" > "))
        rows.append(f'<li><b>{goal}</b><span class="path">{steps}</span></li>')
    return f'<ul class="finder-list" id="finder-list">{"".join(rows)}</ul>'


def seo(page: str, lang: str, url: str) -> str:
    if not url:
        return ""
    def address(code: str) -> str:
        return f"{url}/{'pl/' if code == 'pl' else ''}{'' if page == 'index.html' else page}"
    alternates = "".join(f'<link rel="alternate" hreflang="{code}" href="{address(code)}">\n' for code in LANGS)
    return (f'<link rel="canonical" href="{address(lang)}">\n{alternates}'
            f'<link rel="alternate" hreflang="x-default" href="{address("en")}">\n'
            f'<meta property="og:url" content="{address(lang)}">\n'
            f'<meta property="og:image" content="{url}/assets/img/og.png">\n')


def render(page: str, lang: str, url: str) -> str:
    text = (SRC / page).read_text(encoding="utf-8")
    text = re.sub(r"<!--include (\w+)-->",
                  lambda m: (SRC / f"_{m[1]}.html").read_text(encoding="utf-8").strip(), text)
    pick = LANGS.index(lang)
    text = re.sub(r"\{%(.*?)\|\|(.*?)%\}", lambda m: m[pick + 1], text, flags=re.S)
    if "{%" in text or "%}" in text:
        raise SystemExit(f"{page}: a text without its translation near "
                         f"{text[max(0, text.find('%}') - 60):][:120]!r}")
    text = re.sub(r"<!--shot ([\w-]+)-->(.*?)<!--/shot-->", shot, text, flags=re.S)
    text = re.sub(r"<!--find-->(.*?)<!--/find-->", find, text, flags=re.S)
    other = "pl" if lang == "en" else "en"
    values = {
        "base": "" if lang == "en" else "../", "lang": lang, "page": page,
        "other": f"pl/{page}" if other == "pl" else f"../{page}",
        "seo": seo(page, lang, url),
    }
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="", help="public address, e.g. https://example.com")
    url = html.escape(parser.parse_args().url.rstrip("/"), quote=True)
    for lang in LANGS:
        folder = HERE if lang == "en" else HERE / lang
        folder.mkdir(exist_ok=True)
        for page in PAGES:
            (folder / page).write_text(render(page, lang, url), encoding="utf-8")
            print(f"-> {(folder / page).relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
