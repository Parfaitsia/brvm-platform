"""Debug : voir le HTML que Sika renvoie reellement."""
import asyncio
import httpx
from bs4 import BeautifulSoup

URL = "https://www.sikafinance.com/marches/aaz"

async def main():
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0"}
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        r = await client.get(URL, headers=headers)
        print(f"HTTP {r.status_code}, {len(r.text)} chars")
    
    soup = BeautifulSoup(r.text, "lxml")
    tables = soup.find_all("table")
    print(f"\n{len(tables)} table(s) trouvees")
    
    for i, t in enumerate(tables):
        classes = t.get("class", [])
        rows = t.find_all("tr")
        first_row = rows[1] if len(rows) > 1 else (rows[0] if rows else None)
        nb_cells = len(first_row.find_all("td")) if first_row else 0
        print(f"  Table {i}: class={classes}, {len(rows)} rows, {nb_cells} cells/row")
    
    # Affiche les 3 premieres lignes de la table 'tablesorter' si trouvee
    target = soup.select_one("table.tablesorter")
    if target:
        print("\n=== Echantillon table.tablesorter ===")
        for tr in target.find_all("tr")[:4]:
            cells = [c.get_text(strip=True) for c in tr.find_all(["td", "th"])]
            print(f"  ({len(cells)} cells) {cells[:8]}")

if __name__ == "__main__":
    asyncio.run(main())