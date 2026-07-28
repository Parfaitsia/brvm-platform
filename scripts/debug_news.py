"""Inspecte la structure HTML reelle des flux d'actualites Sika.

N'ecrit rien, n'analyse rien : montre juste ce que la page contient,
pour construire un parser sur des faits plutot que sur des suppositions.

Usage : python scripts/debug_news.py
"""

import asyncio
import re

import httpx
from bs4 import BeautifulSoup

BASE = "https://www.sikafinance.com"
PAGES = {
    "market": f"{BASE}/marches/actualites_bourse_brvm",
    "communiques": f"{BASE}/marches/communiques_brvm",
}
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}
DATE_RE = re.compile(r"\d{2}/\d{2}/\d{4}")


async def inspect(client, name, url):
    print(f"\n{'='*76}")
    print(f"  {name.upper()}  —  {url}")
    print(f"{'='*76}")
    r = await client.get(url, timeout=30)
    print(f"HTTP {r.status_code} · {len(r.text):,} caracteres\n")
    soup = BeautifulSoup(r.text, "lxml")

    # --- 1. Toutes les images du corps, avec leurs attributs ---
    print("--- IMAGES (10 premieres, hors logo/menu) ---")
    shown = 0
    for img in soup.find_all("img"):
        attrs = {k: v for k, v in img.attrs.items()
                 if k in ("src", "data-src", "data-original", "srcset", "alt", "class")}
        val = " ".join(str(v) for v in attrs.values())
        if "/img/" in val or "/i/" in val and "info" not in val:
            continue
        print(f"  {attrs}")
        shown += 1
        if shown >= 10:
            break
    if shown == 0:
        print("  (aucune image de contenu trouvee)")

    # --- 2. Liens contenant une date a proximite ---
    print("\n--- LIENS DE CONTENU (8 premiers) ---")
    count = 0
    for a in soup.find_all("a", href=True):
        txt = a.get_text(strip=True)
        if len(txt) < 20:
            continue
        print(f"  href = {a['href'][:95]}")
        print(f"  txt  = {txt[:80]}")
        count += 1
        if count >= 8:
            break
    if count == 0:
        print("  (aucun lien avec texte long)")

    # --- 3. Bloc HTML brut autour du premier element date ---
    print("\n--- BLOC HTML BRUT AUTOUR D'UNE DATE ---")
    node = soup.find(string=DATE_RE)
    if node is None:
        print("  (aucune date trouvee dans la page)")
    else:
        parent = node.parent
        for _ in range(3):
            if parent.parent is not None:
                parent = parent.parent
        raw = str(parent)[:1600]
        print(raw)

    # --- 4. Structure : conteneurs repetitifs ---
    print("\n--- CLASSES LES PLUS FREQUENTES ---")
    from collections import Counter
    classes = Counter()
    for el in soup.find_all(class_=True):
        for cls in el.get("class", []):
            classes[cls] += 1
    for cls, n in classes.most_common(12):
        print(f"  {n:>4}x  .{cls}")


async def main():
    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as client:
        for name, url in PAGES.items():
            try:
                await inspect(client, name, url)
            except Exception as exc:
                print(f"  ECHEC {name} : {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    asyncio.run(main())
