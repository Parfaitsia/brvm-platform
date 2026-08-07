"""Met a jour un portefeuille papier : ouvre, suit et ferme les positions.

A lancer chaque jour apres generate_signals.py. Idempotent : relancable
autant de fois qu'on veut, il ne rouvre pas une position deja prise.

Plusieurs portefeuilles coexistent (voir PROFILES dans paper_trading.py) :
ils suivent les memes signaux avec des capitaux et des nombres de lignes
differents, ce qui permet de comparer.

Usage :
    python scripts/run_paper_portfolio.py                  # profil par defaut
    python scripts/run_paper_portfolio.py --profile demo   # l'autre portefeuille
    python scripts/run_paper_portfolio.py --all            # tous les profils
    python scripts/run_paper_portfolio.py --report         # lecture seule
"""

import argparse
import asyncio
from datetime import date

from sqlalchemy import text

from app.core.database import close_db, db_session
from app.core.logging import configure_logging, get_logger
from app.ml.strategy import CONFIG, STRATEGY_VERSION
from app.services.paper_trading import (
    DEFAULT_PROFILE,
    DEFAULT_USER_ID,
    ML_PROFILES,
    PROFILES,
    evaluate_exit,
    position_quantity,
    realized_pnl,
    total_fees,
    trailing_stop_level,
    unrealized_pnl,
)

configure_logging()
logger = get_logger("paper_portfolio")

FEE = CONFIG["fee_rate"]


# ---------------------------------------------------------------------------
async def ensure_portfolio(session, profile: dict, dry: bool) -> tuple[int, float]:
    """Retourne (portfolio_id, cash disponible), en le creant si besoin."""
    row = (
        await session.execute(
            text("""
                SELECT id, current_cash_xof FROM portfolios
                WHERE user_id = :u AND name = :n
            """),
            {"u": DEFAULT_USER_ID, "n": profile["name"]},
        )
    ).first()
    if row:
        return row[0], float(row[1])

    if dry:
        # En lecture seule on ne cree rien : on signale simplement l'absence.
        return -1, float(profile["capital"])

    pid = (
        await session.execute(
            text("""
                INSERT INTO portfolios
                    (user_id, name, description, initial_capital_xof,
                     current_cash_xof, benchmark_ticker)
                VALUES (:u, :n, :d, :c, :c, 'BRVMC')
                RETURNING id
            """),
            {
                "u": DEFAULT_USER_ID,
                "n": profile["name"],
                "d": (
                    f"{profile['description']} Strategie {STRATEGY_VERSION}, "
                    f"{profile['max_positions']} lignes. Aucun argent reel engage."
                ),
                "c": profile["capital"],
            },
        )
    ).scalar()
    logger.info(
        "portfolio_created",
        portfolio_id=pid, name=profile["name"], capital=profile["capital"],
    )
    return pid, float(profile["capital"])


async def sessions_after(session, company_id: int, after: date) -> list[tuple]:
    """Seances (date, cloture) posterieures a une date, ordre chronologique."""
    rows = (
        await session.execute(
            text("""
                SELECT trade_date, close_price FROM prices
                WHERE company_id = :c AND trade_date > :d
                ORDER BY trade_date
            """),
            {"c": company_id, "d": after},
        )
    ).all()
    return [(r[0], float(r[1])) for r in rows]


async def atr_on(session, company_id: int, d: date) -> float | None:
    """ATR stocke en base a une date donnee (peut etre absent)."""
    return None  # l'ATR n'est pas persiste ; le plancher 30% s'applique


# ---------------------------------------------------------------------------
async def close_due_positions(session, portfolio_id: int, dry: bool) -> list[dict]:
    """Ferme les positions dont le stop est touche ou l'echeance atteinte."""
    rows = (
        await session.execute(
            text("""
                SELECT p.id, p.company_id, c.ticker, p.quantity,
                       p.entry_price, p.opened_at::date
                FROM portfolio_positions p
                JOIN companies c ON c.id = p.company_id
                WHERE p.portfolio_id = :pid AND p.closed_at IS NULL
                ORDER BY c.ticker
            """),
            {"pid": portfolio_id},
        )
    ).all()

    closed = []
    for pos_id, cid, ticker, qty, entry, opened in rows:
        entry = float(entry)
        qty = int(qty)
        sessions = await sessions_after(session, cid, opened)
        decision = evaluate_exit(sessions, entry, await atr_on(session, cid, opened))

        if not decision.should_close:
            # Le stop trailing a peut-etre monte : on le rafraichit
            if sessions:
                highest = max(c for _, c in sessions)
                new_stop = trailing_stop_level(entry, highest, None)
                if not dry:
                    await session.execute(
                        text("UPDATE portfolio_positions SET stop_loss = :s WHERE id = :i"),
                        {"s": new_stop, "i": pos_id},
                    )
            continue

        pnl = realized_pnl(qty, entry, decision.exit_price, FEE)
        fees = total_fees(qty, entry, decision.exit_price, FEE)
        proceeds = qty * decision.exit_price * (1 - FEE)

        if not dry:
            await session.execute(
                text("""
                    UPDATE portfolio_positions
                    SET closed_at = :dt, exit_price = :px,
                        realized_pnl_xof = :pnl, fees_xof = :fees,
                        notes = COALESCE(notes,'') || ' | sortie: ' || :reason
                    WHERE id = :i
                """),
                {
                    "dt": decision.exit_date,
                    "px": decision.exit_price,
                    "pnl": round(pnl, 2),
                    "fees": fees,
                    "reason": decision.reason,
                    "i": pos_id,
                },
            )
            await session.execute(
                text("""
                    UPDATE portfolios
                    SET current_cash_xof = current_cash_xof + :p, updated_at = NOW()
                    WHERE id = :pid
                """),
                {"p": int(proceeds), "pid": portfolio_id},
            )
        closed.append({
            "ticker": ticker, "reason": decision.reason,
            "entry": entry, "exit": decision.exit_price,
            "date": decision.exit_date, "pnl": pnl,
            "pct": pnl / (qty * entry * (1 + FEE)) * 100,
        })
    return closed


async def open_new_positions(
    session, portfolio_id: int, cash: float, profile: dict, dry: bool
) -> list[dict]:
    """Ouvre une position pour chaque signal BUY eligible."""
    open_rows = (
        await session.execute(
            text("""
                SELECT c.ticker FROM portfolio_positions p
                JOIN companies c ON c.id = p.company_id
                WHERE p.portfolio_id = :pid AND p.closed_at IS NULL
            """),
            {"pid": portfolio_id},
        )
    ).scalars().all()
    held = set(open_rows)
    slots = profile["max_positions"] - len(held)
    if slots <= 0:
        return []

    # On prend les signaux de la derniere seance qui a DEJA une seance
    # suivante : les signaux sont calcules apres cloture, donc ceux du jour
    # ne sont pas encore executables (pas de cours d'execution disponible).
    # Chaque profil ne lit que SES signaux : le modele ML pour les profils
    # de reference, la strategie correspondante pour les comparaisons.
    version = profile.get("model_version")
    if version:
        version_clause = "AND s.model_version = :ver"
        params = {"ver": version}
    else:
        # Les signaux du modele ML : tout sauf les strategies de comparaison
        version_clause = (
            "AND (s.model_version IS NULL OR s.model_version NOT LIKE 'ALT-%')"
        )
        params = {}

    signals = (
        await session.execute(
            text(f"""
                SELECT s.id, s.company_id, c.ticker, s.as_of_date,
                       s.probability_up
                FROM signals s JOIN companies c ON c.id = s.company_id
                WHERE s.action = 'BUY'
                  {version_clause}
                  AND s.as_of_date = (
                      SELECT MAX(as_of_date) FROM signals s2
                      WHERE s2.action = 'BUY'
                        {version_clause.replace('s.', 's2.')}
                        AND s2.as_of_date < (SELECT MAX(trade_date) FROM prices)
                  )
                ORDER BY s.probability_up DESC
            """),
            params,
        )
    ).all()

    if not signals:
        logger.info("no_executable_signals")

    opened = []
    for sig_id, cid, ticker, as_of, prob in signals:
        if slots <= 0:
            break
        if ticker in held:
            continue

        # Cooldown apres un stop sur ce titre
        recent_stop = (
            await session.execute(
                text("""
                    SELECT closed_at::date FROM portfolio_positions
                    WHERE portfolio_id = :pid AND company_id = :c
                      AND closed_at IS NOT NULL AND notes LIKE '%stop%'
                    ORDER BY closed_at DESC LIMIT 1
                """),
                {"pid": portfolio_id, "c": cid},
            )
        ).scalar()
        if recent_stop:
            gap = (
                await session.execute(
                    text("""
                        SELECT COUNT(*) FROM prices
                        WHERE company_id = :c AND trade_date > :d
                    """),
                    {"c": cid, "d": recent_stop},
                )
            ).scalar()
            if gap < CONFIG["cooldown_days"]:
                continue

        # Entree a la seance SUIVANT le signal
        entry_row = (
            await session.execute(
                text("""
                    SELECT trade_date, close_price FROM prices
                    WHERE company_id = :c AND trade_date > :d
                    ORDER BY trade_date LIMIT 1
                """),
                {"c": cid, "d": as_of},
            )
        ).first()
        if entry_row is None:
            continue  # la seance d'execution n'a pas encore eu lieu

        entry_date, entry_price = entry_row[0], float(entry_row[1])
        qty = position_quantity(
            profile["capital"], entry_price, profile["max_positions"]
        )
        if qty < 1:
            continue

        cost = qty * entry_price * (1 + FEE)
        if cost > cash:
            continue

        stop = trailing_stop_level(entry_price, entry_price, None)
        if not dry:
            await session.execute(
                text("""
                    INSERT INTO portfolio_positions
                        (portfolio_id, company_id, opened_at, quantity,
                         entry_price, stop_loss, fees_xof, signal_id, notes)
                    VALUES (:pid, :c, :dt, :q, :px, :stop, :fees, :sid, :notes)
                """),
                {
                    "pid": portfolio_id, "c": cid, "dt": entry_date, "q": qty,
                    "px": entry_price, "stop": stop,
                    "fees": round(qty * entry_price * FEE, 2),
                    "sid": sig_id,
                    "notes": (
                        f"signal {STRATEGY_VERSION} du {as_of}, "
                        f"conviction {float(prob):.0%}"
                    ),
                },
            )
            await session.execute(
                text("""
                    UPDATE portfolios
                    SET current_cash_xof = current_cash_xof - :c, updated_at = NOW()
                    WHERE id = :pid
                """),
                {"c": int(cost), "pid": portfolio_id},
            )
        cash -= cost
        slots -= 1
        held.add(ticker)
        opened.append({
            "ticker": ticker, "date": entry_date, "price": entry_price,
            "qty": qty, "cost": cost, "stop": stop, "prob": float(prob),
        })
    return opened


async def report(session, portfolio_id: int, profile: dict) -> None:
    """Etat courant du portefeuille."""
    pf = (
        await session.execute(
            text("""
                SELECT initial_capital_xof, current_cash_xof
                FROM portfolios WHERE id = :pid
            """),
            {"pid": portfolio_id},
        )
    ).first()
    initial, cash = float(pf[0]), float(pf[1])

    open_rows = (
        await session.execute(
            text("""
                SELECT c.ticker, p.opened_at::date, p.quantity, p.entry_price,
                       p.stop_loss,
                       (SELECT close_price FROM prices pr
                         WHERE pr.company_id = p.company_id
                         ORDER BY pr.trade_date DESC LIMIT 1) AS last_px
                FROM portfolio_positions p
                JOIN companies c ON c.id = p.company_id
                WHERE p.portfolio_id = :pid AND p.closed_at IS NULL
                ORDER BY p.opened_at
            """),
            {"pid": portfolio_id},
        )
    ).all()

    closed_rows = (
        await session.execute(
            text("""
                SELECT c.ticker, p.opened_at::date, p.closed_at::date,
                       p.quantity, p.entry_price, p.exit_price,
                       p.realized_pnl_xof, p.notes
                FROM portfolio_positions p
                JOIN companies c ON c.id = p.company_id
                WHERE p.portfolio_id = :pid AND p.closed_at IS NOT NULL
                ORDER BY p.closed_at DESC
            """),
            {"pid": portfolio_id},
        )
    ).all()

    market_value = 0.0
    print(f"\n{'='*74}")
    print(f"  {profile['name'].upper()} — {profile['max_positions']} lignes de "
          f"{profile['capital'] // profile['max_positions']:,} FCFA")
    print(f"{'='*74}")

    if open_rows:
        print(f"\n  POSITIONS OUVERTES ({len(open_rows)})")
        print(f"  {'TITRE':<8}{'DEPUIS':>12}{'QTE':>7}{'ENTREE':>10}"
              f"{'COURS':>10}{'STOP':>10}{'LATENT':>14}")
        print(f"  {'-'*71}")
        for tk, opened, qty, entry, stop, last in open_rows:
            entry, qty = float(entry), int(qty)
            last = float(last) if last else entry
            market_value += qty * last
            latent = unrealized_pnl(qty, entry, last, FEE)
            pct = latent / (qty * entry * (1 + FEE)) * 100
            print(f"  {tk:<8}{str(opened):>12}{qty:>7}{entry:>10,.0f}"
                  f"{last:>10,.0f}{float(stop or 0):>10,.0f}"
                  f"{latent:>+11,.0f} ({pct:+.0f}%)")
    else:
        print("\n  Aucune position ouverte.")

    realized = sum(float(r[6] or 0) for r in closed_rows)
    if closed_rows:
        print(f"\n  POSITIONS FERMEES ({len(closed_rows)})")
        wins = sum(1 for r in closed_rows if float(r[6] or 0) > 0)
        for tk, o, c, qty, entry, exit_px, pnl, notes in closed_rows[:10]:
            reason = "stop" if notes and "stop" in notes.split("sortie:")[-1] else "echeance"
            pct = float(pnl) / (int(qty) * float(entry) * (1 + FEE)) * 100
            print(f"    {tk:<8}{str(o)} -> {str(c)}  "
                  f"{float(pnl):+11,.0f} FCFA ({pct:+.1f}%, {reason})")
        print(f"    Taux de reussite : {wins}/{len(closed_rows)} "
              f"({wins/len(closed_rows)*100:.0f}%)")

    total = cash + market_value
    perf = (total - initial) / initial * 100
    print(f"\n  {'-'*71}")
    print(f"  Liquidites          : {cash:>15,.0f} FCFA")
    print(f"  Valeur des positions: {market_value:>15,.0f} FCFA")
    print(f"  Total               : {total:>15,.0f} FCFA")
    print(f"  Capital initial     : {initial:>15,.0f} FCFA")
    print(f"  Performance         : {perf:>+14.2f} %"
          f"   (dont {realized:+,.0f} realises)")


async def run_profile(session, profile: dict, dry: bool) -> None:
    """Traite un portefeuille : cloture, ouverture, rapport."""
    pid, cash = await ensure_portfolio(session, profile, dry)
    if pid == -1:
        print(f"\n  {profile['name']} : pas encore cree "
              f"(lancer sans --report pour l'initialiser).")
        return

    closed = await close_due_positions(session, pid, dry)
    for c in closed:
        print(f"  [SORTIE {c['reason']:<8}] {c['ticker']:<7} "
              f"{c['entry']:,.0f} -> {c['exit']:,.0f} le {c['date']}  "
              f"{c['pnl']:+,.0f} FCFA ({c['pct']:+.1f}%)")

    cash = (
        await session.execute(
            text("SELECT current_cash_xof FROM portfolios WHERE id = :p"),
            {"p": pid},
        )
    ).scalar()

    opened = await open_new_positions(session, pid, float(cash), profile, dry)
    for o in opened:
        print(f"  [ENTREE           ] {o['ticker']:<7} "
              f"{o['qty']} x {o['price']:,.0f} le {o['date']}  "
              f"stop {o['stop']:,.0f}  conviction {o['prob']:.0%}")

    if not closed and not opened:
        print(f"\n  {profile['name']} : aucun mouvement aujourd'hui.")

    await report(session, pid, profile)


async def comparison_table(session, keys: list[str]) -> None:
    """Tableau recapitulatif quand plusieurs portefeuilles sont suivis."""
    rows = []
    for key in keys:
        profile = PROFILES[key]
        pf = (
            await session.execute(
                text("""
                    SELECT id, initial_capital_xof, current_cash_xof
                    FROM portfolios WHERE user_id = :u AND name = :n
                """),
                {"u": DEFAULT_USER_ID, "n": profile["name"]},
            )
        ).first()
        if not pf:
            continue
        pid, initial, cash = pf[0], float(pf[1]), float(pf[2])

        market = (
            await session.execute(
                text("""
                    SELECT COALESCE(SUM(
                        p.quantity * (
                            SELECT close_price FROM prices pr
                            WHERE pr.company_id = p.company_id
                            ORDER BY pr.trade_date DESC LIMIT 1
                        )
                    ), 0), COUNT(*)
                    FROM portfolio_positions p
                    WHERE p.portfolio_id = :pid AND p.closed_at IS NULL
                """),
                {"pid": pid},
            )
        ).first()
        market_value, n_open = float(market[0]), int(market[1])

        closed = (
            await session.execute(
                text("""
                    SELECT COUNT(*), COALESCE(SUM(realized_pnl_xof), 0)
                    FROM portfolio_positions
                    WHERE portfolio_id = :pid AND closed_at IS NOT NULL
                """),
                {"pid": pid},
            )
        ).first()

        total = cash + market_value
        rows.append({
            "key": key,
            "name": profile["name"],
            "perf": (total - initial) / initial * 100 if initial else 0.0,
            "open": n_open,
            "closed": int(closed[0]),
            "realized": float(closed[1]),
        })

    if len(rows) < 2:
        return

    print(f"\n{'='*74}")
    print(f"  COMPARAISON DES PORTEFEUILLES")
    print(f"{'='*74}")
    print(f"  {'PORTEFEUILLE':<30}{'PERF':>9}{'OUVERTES':>10}"
          f"{'FERMEES':>9}{'REALISE':>14}")
    print(f"  {'-'*70}")
    for r in sorted(rows, key=lambda x: x["perf"], reverse=True):
        print(f"  {r['name']:<30}{r['perf']:>+8.2f}%{r['open']:>10}"
              f"{r['closed']:>9}{r['realized']:>+13,.0f}")

    ml = next((r for r in rows if r["key"] == "reel"), None)
    blind = next((r for r in rows if r["key"] == "aveugle"), None)
    if ml and blind:
        gap = ml["perf"] - blind["perf"]
        print(f"\n  Modele contre selection aveugle : {gap:+.2f} point(s)")
        print(f"  C'est la mesure qui compte : elle dit si la prediction")
        print(f"  apporte quelque chose que le hasard n'apporte pas.")
    print(f"\n  Ces chiffres ne signifient rien avant plusieurs mois : les")
    print(f"  positions durent jusqu'a 180 seances.")


async def main(dry: bool, profile_keys: list[str]) -> None:
    async with db_session() as session:
        for key in profile_keys:
            await run_profile(session, PROFILES[key], dry)

        if len(profile_keys) > 1:
            await comparison_table(session, profile_keys)

    if dry:
        print("\n  MODE RAPPORT : aucune modification enregistree.")
    await close_db()
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", action="store_true",
                        help="Afficher l'etat sans rien modifier")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        choices=list(PROFILES.keys()),
                        help=f"Portefeuille a traiter (defaut : {DEFAULT_PROFILE})")
    parser.add_argument("--all", action="store_true",
                        help="Traiter tous les portefeuilles")
    parser.add_argument("--ml", action="store_true",
                        help="Seulement les portefeuilles suivant le modele")
    args = parser.parse_args()
    if args.all:
        keys = list(PROFILES.keys())
    elif args.ml:
        keys = list(ML_PROFILES)
    else:
        keys = [args.profile]
    asyncio.run(main(args.report, keys))