"""Verifie quel modele de langage sera utilise pour les resumes.

Usage :
    python scripts/check_llm.py
    python scripts/check_llm.py --test    # produit un resume de controle
"""

import argparse
import time

import httpx

from app.services.news_summary import (
    GROQ_MODEL,
    OLLAMA_MODEL,
    OLLAMA_URL,
    PROVIDER,
    active_provider,
    get_api_key,
    ollama_available,
    summarize,
)

EXEMPLE = """La Societe Generale Cote d'Ivoire publie ses resultats du premier
semestre 2026. Le produit net bancaire s'etablit a 98,4 milliards FCFA, en
hausse de 7,2 % sur un an. Le resultat net atteint 31,7 milliards FCFA contre
28,9 milliards un an plus tot. Le coefficient d'exploitation s'ameliore a
44,1 %. La banque annonce le maintien de sa politique de distribution."""


def main(run_test: bool) -> None:
    print(f"\n  Configuration (.env) : LLM_PROVIDER={PROVIDER}")
    print(f"  {'-'*58}")

    # --- Ollama ---
    print(f"  Ollama   : {OLLAMA_URL}, modele {OLLAMA_MODEL}")
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3)
        models = [m["name"] for m in r.json().get("models", [])]
        print(f"             serveur joignable, {len(models)} modele(s) installe(s)")
        for m in models[:8]:
            mark = " <-" if m.split(":")[0] == OLLAMA_MODEL.split(":")[0] else ""
            print(f"               {m}{mark}")
        if not ollama_available():
            print(f"             le modele {OLLAMA_MODEL} n'est PAS installe")
            print(f"             -> ollama pull {OLLAMA_MODEL}")
    except Exception:
        print(f"             serveur injoignable (Ollama n'est pas lance)")

    # --- Groq ---
    key = get_api_key()
    print(f"\n  Groq     : modele {GROQ_MODEL}")
    print(f"             cle {'presente' if key else 'ABSENTE'}")

    active = active_provider()
    print(f"\n  {'-'*58}")
    if active == "none":
        print(f"  AUCUN fournisseur disponible : les resumes ne seront pas")
        print(f"  generes. Le contenu sera tout de meme recupere et stocke.")
    else:
        print(f"  Fournisseur actif : {active}")
        if PROVIDER == "auto" and active == "ollama" and key:
            print(f"  Groq reste en secours si le local echoue.")

    if not run_test or active == "none":
        if active != "none":
            print(f"\n  Lancer avec --test pour produire un resume de controle.")
        return

    print(f"\n  Resume de controle en cours...")
    t0 = time.time()
    result = summarize(
        "SOCIETE GENERALE CI : SGCI _ Resultats du 1er semestre 2026", EXEMPLE
    )
    dt = time.time() - t0

    if not result:
        print(f"  ECHEC apres {dt:.0f} s : reponse invalide ou service indisponible.")
        return

    print(f"  Produit en {dt:.0f} s par {result.get('provider', '?')}\n")
    print(f"  Societes detectees : {result['companies'] or 'aucune'}")
    print(f"  Sentiment          : {result['sentiment']:+.2f}")
    if result.get("flagged"):
        print(f"  Societes ajoutees par le modele (ignorees) : {result['flagged']}")
    print()
    for champ in ("resume", "effet", "pourquoi"):
        print(f"  [{champ}] {result[champ]}")

    print(f"\n  A verifier : le resume cite-t-il SGBC ? Les chiffres sont-ils")
    print(f"  exacts (98,4 / 31,7 milliards) ? Le 'pourquoi' explique-t-il")
    print(f"  vraiment un mecanisme, sans tourner en rond ?")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true",
                        help="Produire un resume de controle")
    args = parser.parse_args()
    main(args.test)
