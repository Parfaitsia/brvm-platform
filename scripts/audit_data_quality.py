"""Audit qualite complet de la DB BRVM.

Verifie :
1. Volumetrie (combien de prix, combien de tickers, combien de jours)
2. Couverture temporelle (dates min/max, jours manquants)
3. Coherence des donnees (prix positifs, OHLC coherents)
4. Qualite des sources (BRVM vs Sika, high/low disponibles)
5. Anomalies potentielles (variations extremes, volumes suspects)
6. Verdict final : peut-on faire du ML ?

Lance : python scripts\audit_data_quality.py
"""

import asyncio
from datetime import date, timedelta

from sqlalchemy import func, select, text

from app.core.database import close_db, db_session
from app.models.market import Company, Price


async def audit():
    print("\n" + "=" * 70)
    print("  AUDIT QUALITE DES DONNEES - SIA BRVM")
    print("=" * 70)

    async with db_session() as session:
        # ============================================================
        # 1. VOLUMETRIE
        # ============================================================
        print("\n[1/6] VOLUMETRIE")
        print("-" * 70)

        total_prices = (await session.execute(select(func.count(Price.id)))).scalar()
        total_companies = (await session.execute(select(func.count(Company.id)))).scalar()
        active_companies = (
            await session.execute(
                select(func.count(Company.id)).where(Company.is_active.is_(True))
            )
        ).scalar()
        distinct_days = (
            await session.execute(select(func.count(func.distinct(Price.trade_date))))
        ).scalar()

        print(f"  Total prix en base : {total_prices}")
        print(f"  Total societes     : {total_companies} (dont {active_companies} actives)")
        print(f"  Jours distincts    : {distinct_days}")

        # ============================================================
        # 2. COUVERTURE TEMPORELLE
        # ============================================================
        print("\n[2/6] COUVERTURE TEMPORELLE")
        print("-" * 70)

        result = await session.execute(
            select(func.min(Price.trade_date), func.max(Price.trade_date))
        )
        min_date, max_date = result.first()

        if min_date and max_date:
            days_span = (max_date - min_date).days + 1
            print(f"  Date min : {min_date}")
            print(f"  Date max : {max_date}")
            print(f"  Etendue  : {days_span} jours calendaires")

            # Jours ouvres attendus
            business_days = sum(
                1
                for i in range(days_span)
                if (min_date + timedelta(days=i)).weekday() < 5
            )
            print(f"  Jours ouvres attendus : {business_days}")
            print(f"  Jours reellement scrapes : {distinct_days}")

            coverage_pct = (distinct_days / business_days * 100) if business_days else 0
            print(f"  Couverture : {coverage_pct:.1f}%")

            if coverage_pct < 80:
                print(f"  ATTENTION : {business_days - distinct_days} jour(s) ouvres manquants")

        # ============================================================
        # 3. COHERENCE DES DONNEES
        # ============================================================
        print("\n[3/6] COHERENCE DES DONNEES")
        print("-" * 70)

        # Prix negatifs ou nuls
        bad_prices = (
            await session.execute(
                select(func.count(Price.id)).where(Price.close_price <= 0)
            )
        ).scalar()
        print(f"  Prix negatifs ou nuls : {bad_prices}", "OK" if bad_prices == 0 else "PROBLEME")

        # Volumes negatifs
        bad_volumes = (
            await session.execute(
                select(func.count(Price.id)).where(Price.volume < 0)
            )
        ).scalar()
        print(f"  Volumes negatifs : {bad_volumes}", "OK" if bad_volumes == 0 else "PROBLEME")

        # Coherence OHLC (quand disponibles)
        result = await session.execute(
            text("""
                SELECT COUNT(*) FROM prices
                WHERE high_price IS NOT NULL AND low_price IS NOT NULL
                  AND (high_price < close_price OR low_price > close_price
                       OR high_price < low_price)
            """)
        )
        ohlc_errors = result.scalar()
        print(f"  OHLC incoherents : {ohlc_errors}", "OK" if ohlc_errors == 0 else "PROBLEME")

        # ============================================================
        # 4. QUALITE PAR SOURCE
        # ============================================================
        print("\n[4/6] REPARTITION PAR SOURCE")
        print("-" * 70)

        result = await session.execute(
            text("SELECT source, COUNT(*) FROM prices GROUP BY source ORDER BY COUNT(*) DESC")
        )
        for src, count in result.all():
            pct = count / total_prices * 100 if total_prices else 0
            print(f"  {src:10s} : {count:6d} prix ({pct:.1f}%)")

        # Couverture high/low
        with_highlow = (
            await session.execute(
                text("SELECT COUNT(*) FROM prices WHERE high_price IS NOT NULL")
            )
        ).scalar()
        pct_hl = with_highlow / total_prices * 100 if total_prices else 0
        print(f"\n  Prix avec high/low : {with_highlow} ({pct_hl:.1f}%)")
        if pct_hl < 50:
            print("  Note: ATR et Bollinger seront limites aux tickers avec high/low")

        # Prix imputes (forward-fill)
        imputed = (
            await session.execute(
                text("SELECT COUNT(*) FROM prices WHERE is_imputed IS TRUE")
            )
        ).scalar()
        print(f"  Prix imputes (forward-fill) : {imputed}")

        # ============================================================
        # 5. TOP TICKERS PAR LIQUIDITE
        # ============================================================
        print("\n[5/6] TOP 10 TICKERS PAR LIQUIDITE (valeur echangee derniere seance)")
        print("-" * 70)

        result = await session.execute(
            text("""
                SELECT c.ticker, c.name, p.close_price, p.volume,
                       (p.close_price * p.volume) as valeur_xof
                FROM prices p
                JOIN companies c ON c.id = p.company_id
                WHERE p.trade_date = (SELECT MAX(trade_date) FROM prices)
                ORDER BY valeur_xof DESC NULLS LAST
                LIMIT 10
            """)
        )
        print(f"  {'TICKER':<10} {'NOM':<30} {'PRIX':>10} {'VOLUME':>10} {'VALEUR M':>10}")
        for row in result.all():
            ticker, name, close, vol, val = row
            name_short = (name[:28] + "..") if len(name) > 30 else name
            val_m = (float(val) / 1_000_000) if val else 0
            print(f"  {ticker:<10} {name_short:<30} {float(close):>10.0f} {vol or 0:>10} {val_m:>10.2f}")

        # ============================================================
        # 6. ANOMALIES DETECTEES
        # ============================================================
        print("\n[6/6] ANOMALIES POTENTIELLES")
        print("-" * 70)

        # Variations extremes j/j-1 (> 15%)
        result = await session.execute(
            text("""
                WITH consecutive AS (
                    SELECT c.ticker, p.trade_date, p.close_price,
                           LAG(p.close_price) OVER (PARTITION BY p.company_id ORDER BY p.trade_date) AS prev
                    FROM prices p JOIN companies c ON c.id = p.company_id
                )
                SELECT ticker, trade_date, close_price, prev,
                       ((close_price - prev) / prev * 100) as var_pct
                FROM consecutive
                WHERE prev IS NOT NULL
                  AND ABS((close_price - prev) / prev) > 0.15
                ORDER BY ABS((close_price - prev) / prev) DESC
                LIMIT 5
            """)
        )
        extremes = result.all()
        if extremes:
            print(f"  Variations > 15% detectees : {len(extremes)}")
            for ticker, td, close, prev, var in extremes:
                print(f"    {ticker} le {td} : {float(prev):.0f} -> {float(close):.0f} ({float(var):+.1f}%)")
        else:
            print("  Aucune variation extreme (> 15%)")

        # Tickers avec volume nul plusieurs jours
        result = await session.execute(
            text("""
                SELECT c.ticker, COUNT(*) as jours_zero
                FROM prices p JOIN companies c ON c.id = p.company_id
                WHERE p.volume = 0
                GROUP BY c.ticker
                HAVING COUNT(*) >= 2
                ORDER BY COUNT(*) DESC
                LIMIT 5
            """)
        )
        zeros = result.all()
        if zeros:
            print(f"\n  Tickers avec volume nul (illiquides) :")
            for ticker, jours in zeros:
                print(f"    {ticker} : {jours} jours a volume 0")

        # ============================================================
        # VERDICT FINAL
        # ============================================================
        print("\n" + "=" * 70)
        print("  VERDICT")
        print("=" * 70)

        checks = []
        checks.append(("Aucun prix invalide", bad_prices == 0))
        checks.append(("Aucun volume negatif", bad_volumes == 0))
        checks.append(("OHLC coherents", ohlc_errors == 0))
        checks.append(("Au moins 1 jour scrape", distinct_days >= 1))
        checks.append(("Au moins 10 tickers", active_companies >= 10))

        for label, ok in checks:
            print(f"  [{('OK' if ok else 'KO'):2s}] {label}")

        print("\n  Recommandations pour la suite:")
        if distinct_days < 200:
            print(f"  - Tu as {distinct_days} jours de data. La ML (Phase 3) demande")
            print(f"    idealement >= 200 jours par ticker pour etre pertinente.")
            print(f"  - En attendant, on peut coder la Phase 3 sur donnees synthetiques,")
            print(f"    ou attendre la reponse BRVM pour importer l'historique.")
        elif distinct_days < 500:
            print(f"  - {distinct_days} jours : suffisant pour un MVP ML avec precaution")
        else:
            print(f"  - {distinct_days} jours : excellent, ML pleinement exploitable")

        if pct_hl < 50:
            print(f"  - Couverture high/low a {pct_hl:.1f}%. Envisager d'enrichir")
            print(f"    le mapping Sika pour capter plus de tickers.")

    await close_db()
    print("\n" + "=" * 70 + "\n")


if __name__ == "__main__":
    asyncio.run(audit())
