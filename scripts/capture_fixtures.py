"""Capture les pages reelles de BRVM et Sika comme fixtures de test.

POURQUOI CE SCRIPT
------------------
Les fixtures figees se perimment : les deux sites ont change de structure
depuis la creation du projet, et les tests ont continue a valider une mise
en page qui n'existait plus. Un test vert sur une fixture obsolete ne
prouve rien.

En capturant les pages a la demande, les tests portent sur la structure
ACTUELLE. Quand un site change, on relance ce script, on constate les
differences, et on adapte le parseur en connaissance de cause.

Les fichiers sont horodates dans un fichier annexe pour savoir de quand
date la capture.

Usage :
    python scripts/capture_fixtures.py
    python scripts/capture_fixtures.py --source sika
"""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

FIXTURES = Path("tests/fixtures/html")
META = FIXTURES / "captured_at.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}

# Le marqueur permet de verifier qu'on a bien capture la bonne page :
# une page d'erreur ou une redirection ne le contiendrait pas.
SOURCES = {
    "sika": {
        "url": "https://www.sikafinance.com/marches/aaz",
        "file": "sika_sample.html",
        "marker": "tablesorter",
        "playwright": False,
    },
    "brvm": {
        "url": "https://www.brvm.org/fr/cours-actions/0",
        "file": "brvm_sample.html",
        "marker": "table-responsive",
        # La page BRVM charge son tableau en JavaScript : httpx ne
        # recupererait qu'une coquille vide.
        "playwright": True,
    },
}


async def capture_http(url: str) -> str:
    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as c:
        r = await c.get(url, timeout=30)
        r.raise_for_status()
        return r.text


async def capture_playwright(url: str) -> str:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(url, wait_until="networkidle", timeout=60000)
        # Laisser le tableau se remplir
        await page.wait_for_timeout(2500)
        html = await page.content()
        await browser.close()
        return html


async def main(only: str | None) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    meta = json.loads(META.read_text()) if META.exists() else {}

    for name, conf in SOURCES.items():
        if only and name != only:
            continue

        print(f"\n  {name.upper()} — {conf['url']}")
        try:
            html = (
                await capture_playwright(conf["url"])
                if conf["playwright"]
                else await capture_http(conf["url"])
            )
        except Exception as exc:  # noqa: BLE001
            print(f"    ECHEC : {type(exc).__name__}: {str(exc)[:120]}")
            continue

        if conf["marker"] not in html:
            print(f"    ATTENTION : le marqueur '{conf['marker']}' est absent.")
            print(f"    La page a peut-etre change de structure, ou la capture")
            print(f"    a recupere une page d'erreur. Fixture NON remplacee.")
            continue

        path = FIXTURES / conf["file"]
        previous = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(html, encoding="utf-8")

        meta[name] = {
            "url": conf["url"],
            "captured_at": datetime.now(UTC).isoformat(),
            "size": len(html),
        }
        change = ""
        if previous:
            delta = len(html) - len(previous)
            change = f" ({delta:+,} caracteres par rapport a la precedente)"
        print(f"    OK — {len(html):,} caracteres{change}")
        print(f"    -> {path}")

    META.write_text(json.dumps(meta, indent=2))
    print(f"\n  Horodatage : {META}")
    print(f"  Relancer les tests : pytest tests/unit/scrapers/ -v")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=list(SOURCES),
                        help="Ne capturer qu'une source")
    args = parser.parse_args()
    asyncio.run(main(args.source))
