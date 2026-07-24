"""Telechargeur d'historique Sika Finance.

Principe :
- Sika expose /marches/download/{CODE} avec un formulaire POST (dtFrom, dtTo)
- Limite : 1 mois par requete -> on boucle mois par mois
- Le POST exige un __RequestVerificationToken extrait de la page (anti-CSRF)
- CSV retourne : symbole;date;ouverture;haut;bas;cloture;volume

Usage :
    python -m app.scrapers.sika_history --start 2015-01 --end 2026-07
    python -m app.scrapers.sika_history --start 2024-01 --end 2024-12 --codes SNTS.sn,CBIBF.bf
    python -m app.scrapers.sika_history --start 2015-01 --end 2026-07 --resume

Le telechargement est idempotent (upsert) et supporte la reprise via
un fichier d'etat JSON (data/sika_history_state.json).
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import csv
import io
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.repositories.prices import PriceRepository
from app.schemas.ingestion import DataSource, PriceData

logger = get_logger(__name__)

BASE_URL = "https://www.sikafinance.com/marches/download/{code}"
RATE_LIMIT_SECONDS = 2.5
STATE_FILE = Path("data/sika_history_state.json")

# ============================================================================
# Mapping ticker BRVM -> code Sika (code.pays)
# Le suffixe = pays du siege social de la societe.
# ============================================================================
SIKA_CODES: dict[str, str] = {
    # Cote d'Ivoire (.ci)
    "ABJC": "ABJC.ci",   # SERVAIR ABIDJAN
    "BICC": "BICC.ci",   # BICICI
    "BNBC": "BNBC.ci",   # BERNABE
    "BOAC": "BOAC.ci",   # BANK OF AFRICA CI
    "CABC": "CABC.ci",   # SICABLE
    "CFAC": "CFAC.ci",   # CFAO CI
    "CIEC": "CIEC.ci",   # CIE CI
    "ECOC": "ECOC.ci",   # ECOBANK CI
    "FTSC": "FTSC.ci",   # FILTISAC
    "NEIC": "NEIC.ci",   # NEI CEDA
    "NTLC": "NTLC.ci",   # NESTLE CI
    "NSBC": "NSBC.ci",   # NSIA BANQUE
    "ORAC": "ORAC.ci",   # ORANGE CI
    "PALC": "PALC.ci",   # PALMCI
    "PRSC": "PRSC.ci",   # TRACTAFRIC MOTORS
    "SAFC": "SAFC.ci",   # SAFCA
    "SCRC": "SCRC.ci",   # SUCRIVOIRE
    "SDCC": "SDCC.ci",   # SODECI
    "SDSC": "SDSC.ci",   # AFRICA GLOBAL LOGISTICS
    "SEMC": "SEMC.ci",   # EVIOSYS/CROWN SIEM
    "SGBC": "SGBC.ci",   # SGBCI
    "SHEC": "SHEC.ci",   # VIVO ENERGY
    "SIBC": "SIBC.ci",   # SOCIETE IVOIRIENNE DE BANQUE
    "SICC": "SICC.ci",   # SICOR
    "SIVC": "SIVC.ci",   # ERIUM (ex-SIVOM)
    "SLBC": "SLBC.ci",   # SOLIBRA
    "SMBC": "SMBC.ci",   # SMB CI
    "SOGC": "SOGC.ci",   # SOGB
    "SPHC": "SPHC.ci",   # SAPH
    "STAC": "STAC.ci",   # SETAO
    "STBC": "STBC.ci",   # SITAB
    "TTLC": "TTLC.ci",   # TOTAL CI
    "UNLC": "UNLC.ci",   # UNILEVER CI
    "UNXC": "UNXC.ci",   # UNIWAX
    # Senegal (.sn)
    "SNTS": "SNTS.sn",   # SONATEL
    "TTLS": "TTLS.sn",   # TOTAL SENEGAL
    # Burkina Faso (.bf)
    "CBIBF": "CBIBF.bf", # CORIS BANK INTERNATIONAL
    "BOABF": "BOABF.bf", # BANK OF AFRICA BF
    "ONTBF": "ONTBF.bf", # ONATEL BF
    # Benin (.bj)
    "BOAB": "BOAB.bj",   # BANK OF AFRICA BENIN
    "BICB": "BICB.bj",   # BANQUE INTERNATIONALE POUR LE COMMERCE DU BENIN
    "LNBB": "LNBB.bj",   # LOTERIE NATIONALE DU BENIN
    # Mali (.ml)
    "BOAM": "BOAM.ml",   # BANK OF AFRICA MALI
    # Niger (.ne)
    "BOAN": "BOAN.ne",   # BANK OF AFRICA NIGER
    # Togo (.tg)
    "ETIT": "ETIT.tg",   # ECOBANK TRANSNATIONAL
    "ORGT": "ORGT.tg",   # ORAGROUP
    # Autres (a verifier si echec)
    "CRSC": "CRSC.ci",   # CROWN SIEM
    "ERIM": "ERIM.ci",   # ERIUM
    "MOVI": "MOVI.ci",   # MOVIS
}

TOKEN_RE = re.compile(
    r'name="__RequestVerificationToken"[^>]*value="([^"]+)"'
)


def _parse_decimal(text: str) -> Decimal | None:
    text = (text or "").strip().replace("\xa0", "").replace(" ", "")
    if not text or text in ("-", ""):
        return None
    try:
        return Decimal(text.replace(",", "."))
    except InvalidOperation:
        return None


def _month_range(start_ym: str, end_ym: str) -> list[tuple[date, date]]:
    """Genere les couples (premier_jour, dernier_jour) pour chaque mois."""
    start = datetime.strptime(start_ym, "%Y-%m").date().replace(day=1)
    end = datetime.strptime(end_ym, "%Y-%m").date()
    end = end.replace(day=calendar.monthrange(end.year, end.month)[1])

    months: list[tuple[date, date]] = []
    current = start
    while current <= end:
        last_day = current.replace(
            day=calendar.monthrange(current.year, current.month)[1]
        )
        months.append((current, min(last_day, end)))
        # Mois suivant
        if current.month == 12:
            current = current.replace(year=current.year + 1, month=1)
        else:
            current = current.replace(month=current.month + 1)
    return months


class SikaHistoryDownloader:
    """Telecharge l'historique OHLCV mois par mois depuis Sika."""

    def __init__(self, rate_limit: float = RATE_LIMIT_SECONDS) -> None:
        self.rate_limit = rate_limit
        self._log = logger.bind(component="SikaHistoryDownloader")
        self._client: httpx.AsyncClient | None = None
        self._state: dict = {"done": []}

    # ------------------------------------------------------------------
    # Etat / reprise
    # ------------------------------------------------------------------
    def _load_state(self) -> None:
        if STATE_FILE.exists():
            self._state = json.loads(STATE_FILE.read_text())
            self._log.info("state_loaded", done_count=len(self._state["done"]))

    def _save_state(self) -> None:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(self._state))

    def _is_done(self, code: str, month_start: date) -> bool:
        return f"{code}:{month_start.isoformat()}" in self._state["done"]

    def _mark_done(self, code: str, month_start: date) -> None:
        self._state["done"].append(f"{code}:{month_start.isoformat()}")
        self._save_state()

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    async def _get_token(self, url: str) -> str | None:
        """Charge la page et extrait le __RequestVerificationToken."""
        assert self._client is not None
        r = await self._client.get(url)
        r.raise_for_status()
        m = TOKEN_RE.search(r.text)
        return m.group(1) if m else None

    async def _download_month(
        self, code: str, d_from: date, d_to: date
    ) -> str | None:
        """POST le formulaire, retourne le CSV texte ou None."""
        assert self._client is not None
        url = BASE_URL.format(code=code)

        token = await self._get_token(url)
        if not token:
            self._log.warning("token_not_found", code=code)
            return None

        data = {
            "dtFrom": d_from.isoformat(),
            "dtTo": d_to.isoformat(),
            "__RequestVerificationToken": token,
        }
        r = await self._client.post(url, data=data)
        r.raise_for_status()

        text = r.text
        # Si la reponse est la page HTML (pas un CSV), c'est un echec
        if text.lstrip().startswith("<!DOCTYPE") or "<html" in text[:200].lower():
            return None
        return text

    # ------------------------------------------------------------------
    # Parsing CSV
    # ------------------------------------------------------------------
    def _parse_csv(self, csv_text: str, ticker: str) -> list[PriceData]:
        """Parse le CSV Sika : symbole;date;ouverture;haut;bas;cloture;volume."""
        items: list[PriceData] = []
        reader = csv.reader(io.StringIO(csv_text), delimiter=";")

        for row in reader:
            if len(row) < 7:
                continue
            # Skip header
            if row[1].strip().lower() == "date":
                continue
            try:
                trade_date = datetime.strptime(row[1].strip(), "%d/%m/%Y").date()
                open_p = _parse_decimal(row[2])
                high_p = _parse_decimal(row[3])
                low_p = _parse_decimal(row[4])
                close_p = _parse_decimal(row[5])
                volume = int(_parse_decimal(row[6]) or 0)

                if close_p is None or close_p <= 0:
                    continue

                # Garde-fou OHLC (Sika est generalement coherent mais prudence)
                if high_p is not None and high_p < close_p:
                    high_p = close_p
                if low_p is not None and low_p > close_p:
                    low_p = close_p

                items.append(
                    PriceData(
                        ticker=ticker,
                        trade_date=trade_date,
                        open_price=open_p,
                        high_price=high_p,
                        low_price=low_p,
                        close_price=close_p,
                        volume=volume,
                        source=DataSource.SIKA,
                        raw_payload={"csv_row": row},
                    )
                )
            except (ValueError, IndexError):
                continue
        return items

    # ------------------------------------------------------------------
    # Pilotage
    # ------------------------------------------------------------------
    async def run(
        self,
        start_ym: str,
        end_ym: str,
        tickers: list[str] | None = None,
        resume: bool = False,
    ) -> dict:
        """Boucle valeurs x mois, telecharge, parse, upsert."""
        if resume:
            self._load_state()

        codes = {
            t: c for t, c in SIKA_CODES.items() if tickers is None or t in tickers
        }
        months = _month_range(start_ym, end_ym)
        total_ops = len(codes) * len(months)

        self._log.info(
            "history_download_start",
            tickers=len(codes),
            months=len(months),
            total_requests=total_ops,
            eta_minutes=round(total_ops * self.rate_limit / 60),
        )

        stats = {"downloaded": 0, "skipped": 0, "empty": 0, "errors": 0, "prices": 0}

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "fr-FR,fr;q=0.9",
        }

        async with httpx.AsyncClient(
            timeout=45, follow_redirects=True, headers=headers
        ) as client:
            self._client = client

            for ticker, code in codes.items():
                for m_start, m_end in months:
                    if resume and self._is_done(code, m_start):
                        stats["skipped"] += 1
                        continue

                    try:
                        csv_text = await self._download_month(code, m_start, m_end)

                        if not csv_text or len(csv_text.strip()) < 10:
                            stats["empty"] += 1
                            self._mark_done(code, m_start)
                        else:
                            prices = self._parse_csv(csv_text, ticker)
                            if prices:
                                async with db_session() as session:
                                    repo = PriceRepository(session)
                                    result = await repo.upsert_batch(prices)
                                stats["prices"] += result["inserted"]
                                stats["downloaded"] += 1
                                self._log.info(
                                    "month_ok",
                                    ticker=ticker,
                                    month=m_start.strftime("%Y-%m"),
                                    prices=len(prices),
                                )
                            else:
                                stats["empty"] += 1
                            self._mark_done(code, m_start)

                    except httpx.HTTPStatusError as exc:
                        stats["errors"] += 1
                        self._log.error(
                            "month_http_error",
                            ticker=ticker,
                            month=m_start.strftime("%Y-%m"),
                            status=exc.response.status_code,
                        )
                        # 429 -> pause longue
                        if exc.response.status_code == 429:
                            self._log.warning("rate_limited_pausing_120s")
                            await asyncio.sleep(120)
                    except Exception as exc:  # noqa: BLE001
                        stats["errors"] += 1
                        self._log.error(
                            "month_failed",
                            ticker=ticker,
                            month=m_start.strftime("%Y-%m"),
                            error=str(exc)[:150],
                        )

                    await asyncio.sleep(self.rate_limit)

        self._log.info("history_download_complete", **stats)
        return stats


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
async def _main_async(args: argparse.Namespace) -> None:
    configure_logging()
    tickers = (
        [t.strip().upper() for t in args.codes.split(",") if t.strip()]
        if args.codes
        else None
    )
    downloader = SikaHistoryDownloader(rate_limit=args.rate_limit)
    stats = await downloader.run(
        start_ym=args.start,
        end_ym=args.end,
        tickers=tickers,
        resume=args.resume,
    )
    print("\n=== RESULTAT ===")
    print(json.dumps(stats, indent=2))
    await close_db()


def main() -> None:
    parser = argparse.ArgumentParser(description="Telechargeur historique Sika")
    parser.add_argument("--start", required=True, help="Mois debut (YYYY-MM)")
    parser.add_argument("--end", required=True, help="Mois fin (YYYY-MM)")
    parser.add_argument("--codes", help="Tickers BRVM separes par virgule (defaut: tous)")
    parser.add_argument("--rate-limit", type=float, default=RATE_LIMIT_SECONDS)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Reprend ou le telechargement s'etait arrete",
    )
    args = parser.parse_args()
    asyncio.run(_main_async(args))


if __name__ == "__main__":
    main()
