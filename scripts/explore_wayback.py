"""Test : voir si Wayback Machine a des snapshots Sika utilisables.

Lance plusieurs requetes a la Wayback Machine pour verifier :
1. Combien de snapshots disponibles par annee
2. Si le HTML archive contient bien le tableau de cotation
3. Si on peut extraire des prix

A lancer avec : python explore_wayback.py
Duree : environ 2-3 minutes.
"""

import asyncio
import httpx
from bs4 import BeautifulSoup

WAYBACK_API = "https://archive.org/wayback/available"
SIKA_URL = "https://www.sikafinance.com/marches/aaz"
BRVM_URL = "https://www.brvm.org/fr/cours-actions/0"

# Dates a tester : une par an sur 10 ans
TEST_DATES = [
    "20250515",  # mai 2025
    "20240515",  # mai 2024
    "20230515",  # mai 2023
    "20220515",  # mai 2022
    "20210515",  # mai 2021
    "20200515",  # mai 2020
    "20190515",  # mai 2019
    "20180515",  # mai 2018
    "20160515",  # mai 2016
]


async def check_snapshot(client, target_url, date_str):
    """Verifie si Wayback a un snapshot pour cette date + analyse le contenu."""
    try:
        r = await client.get(
            WAYBACK_API,
            params={"url": target_url, "timestamp": date_str},
            timeout=15,
        )
        data = r.json()

        snapshots = data.get("archived_snapshots", {})
        if not snapshots or "closest" not in snapshots:
            print(f"  {date_str} : aucun snapshot")
            return

        closest = snapshots["closest"]
        if not closest.get("available"):
            print(f"  {date_str} : snapshot non disponible")
            return

        snap_url = closest["url"]
        snap_ts = closest["timestamp"]
        snap_date = f"{snap_ts[:4]}-{snap_ts[4:6]}-{snap_ts[6:8]}"
        print(f"  {date_str} : snapshot trouve du {snap_date}")

        r2 = await client.get(snap_url, timeout=30, follow_redirects=True)
        if r2.status_code != 200:
            print(f"    HTTP {r2.status_code} sur le snapshot")
            return

        html = r2.text
        print(f"    {len(html)} chars telecharges")

        soup = BeautifulSoup(html, "lxml")
        tables = soup.find_all("table")
        print(f"    {len(tables)} table(s) trouvee(s)")

        for i, t in enumerate(tables):
            rows = t.find_all("tr")
            if len(rows) < 10:
                continue
            cells_first_row = (
                [c.get_text(strip=True) for c in rows[1].find_all("td")]
                if len(rows) > 1
                else []
            )
            if len(cells_first_row) >= 6:
                print(
                    f"    -> Table {i} : {len(rows)} lignes, "
                    f"{len(cells_first_row)} cols, "
                    f"1ere ligne: {cells_first_row[:5]}"
                )

    except Exception as exc:
        print(f"  {date_str} : ERREUR {type(exc).__name__}: {exc}")


async def main():
    print("\n" + "=" * 70)
    print("Test Wayback Machine - SIKA")
    print("=" * 70)
    async with httpx.AsyncClient() as client:
        for d in TEST_DATES:
            await check_snapshot(client, SIKA_URL, d)
            await asyncio.sleep(2)

    print("\n" + "=" * 70)
    print("Test Wayback Machine - BRVM officiel")
    print("=" * 70)
    async with httpx.AsyncClient() as client:
        for d in TEST_DATES:
            await check_snapshot(client, BRVM_URL, d)
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
