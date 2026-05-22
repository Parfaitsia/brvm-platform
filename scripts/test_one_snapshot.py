"""Test UNIQUE d'un snapshot Wayback Sika - pour ne pas re-declencher le 429.

Lance : python scripts\test_one_snapshot.py
"""

import httpx
from bs4 import BeautifulSoup

API = "https://archive.org/wayback/available"
SIKA = "sikafinance.com/marches/aaz"
DATE = "20240515"  # change la date pour tester d'autres annees


def main():
    print(f"\n1) Interrogation API Wayback pour {SIKA} @ {DATE}...")
    r = httpx.get(
        API,
        params={"url": SIKA, "timestamp": DATE},
        timeout=20,
        follow_redirects=True,
    )
    print(f"   STATUS API : {r.status_code}")
    if r.status_code != 200:
        print(f"   Bloque ou erreur. Body : {r.text[:200]}")
        return

    data = r.json()
    snaps = data.get("archived_snapshots", {})
    if "closest" not in snaps:
        print("   Aucun snapshot disponible pour cette date.")
        return

    snap = snaps["closest"]
    ts = snap["timestamp"]
    snap_date = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
    print(f"   Snapshot trouve : {snap_date}")
    print(f"   URL : {snap['url']}")

    print("\n2) Telechargement du HTML archive...")
    r2 = httpx.get(snap["url"], timeout=40, follow_redirects=True)
    print(f"   STATUS : {r2.status_code}, taille : {len(r2.text)} chars")

    print("\n3) Analyse des tableaux...")
    soup = BeautifulSoup(r2.text, "lxml")
    tables = soup.find_all("table")
    print(f"   {len(tables)} table(s) trouvee(s)")

    for i, t in enumerate(tables):
        rows = t.find_all("tr")
        if len(rows) < 5:
            continue
        sample_cells = []
        if len(rows) > 1:
            sample_cells = [c.get_text(strip=True) for c in rows[1].find_all("td")]
        print(f"   Table {i} : {len(rows)} lignes, {len(sample_cells)} colonnes")
        if sample_cells:
            print(f"     Exemple ligne : {sample_cells[:8]}")

    print("\n=> Si tu vois une table avec ~40-49 lignes et des prix,")
    print("   alors Wayback marche pour Sika. On peut coder le scraper.")


if __name__ == "__main__":
    main()
