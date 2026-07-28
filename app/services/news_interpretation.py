"""Interpretation pedagogique des publications boursieres.

Les communiqués de la BRVM suivent des formats très codifiés. Chaque type
a un effet de marché connu, qu'on peut expliquer sans rien inventer.

Le classement est DETERMINISTE (regles sur le titre) : aucun modèle de
langage n'intervient, donc aucune hallucination possible. Quand un titre
ne correspond à aucun format connu, on le dit.

Chaque interprétation comporte trois parties :
    quoi   — ce que la publication est, en langage simple
    effet  — l'effet typique sur le cours, et pourquoi
    action — ce que ça implique concrètement pour un investisseur
"""

from __future__ import annotations

import re
from dataclasses import dataclass


def tone_of(score: float) -> str:
    """Traduit un score d'effet attendu en qualificatif lisible."""
    if score >= 0.3:
        return "positif"
    if score <= -0.3:
        return "negatif"
    if abs(score) < 0.15:
        return "neutre"
    return "a surveiller"


@dataclass(frozen=True)
class Interpretation:
    code: str          # identifiant du type
    label: str         # nom lisible
    direction: float   # effet typique attendu : -1 (negatif) a +1 (positif)
    quoi: str
    effet: str
    action: str

    @property
    def tone(self) -> str:
        return tone_of(self.direction)


# ---------------------------------------------------------------------------
# Taxonomie : (regex sur le titre, interpretation)
# L'ordre compte : les regles les plus specifiques d'abord.
# ---------------------------------------------------------------------------
RULES: list[tuple[re.Pattern, Interpretation]] = [
    (
        re.compile(r"offre publique|OPA|OPR|retrait obligatoire", re.I),
        Interpretation(
            "OFFRE_PUBLIQUE", "Offre publique", 0.8,
            "Un acquéreur propose de racheter les actions, souvent à un prix "
            "supérieur au cours du marché.",
            "Le cours converge généralement vite vers le prix de l'offre. "
            "C'est l'un des rares événements qui provoque un saut immédiat et "
            "durable.",
            "Événement majeur. Lire les conditions : prix proposé, durée, "
            "seuil de réussite.",
        ),
    ),
    (
        re.compile(r"suspension.*cotation|cotation.*suspend", re.I),
        Interpretation(
            "SUSPENSION", "Suspension de cotation", -0.4,
            "Les échanges sur le titre sont temporairement arrêtés par le "
            "régulateur.",
            "Une suspension précède presque toujours une annonce importante. "
            "À la reprise, le cours s'ajuste souvent brutalement, dans un sens "
            "ou dans l'autre.",
            "Impossible de vendre pendant la suspension. Attendre l'annonce "
            "avant toute décision.",
        ),
    ),
    (
        re.compile(r"augmentation de capital|actions nouvelles|admission à la cote", re.I),
        Interpretation(
            "DILUTION", "Émission d'actions nouvelles", -0.5,
            "La société crée de nouvelles actions, généralement pour lever de "
            "l'argent.",
            "C'est une dilution : le gâteau est découpé en plus de parts, donc "
            "chaque action représente une part plus petite de l'entreprise. "
            "L'effet est souvent négatif à court terme.",
            "Regarder à quoi sert l'argent levé. Financer une croissance "
            "rentable justifie la dilution ; combler des pertes est plus "
            "inquiétant.",
        ),
    ),
    (
        re.compile(r"paiement de dividende|mise en paiement|dividende", re.I),
        Interpretation(
            "DIVIDENDE", "Paiement de dividende", 0.4,
            "La société distribue une partie de ses bénéfices à ses "
            "actionnaires.",
            "Le jour du détachement, le cours baisse mécaniquement d'environ "
            "le montant du dividende. Ce n'est PAS une mauvaise nouvelle : "
            "la valeur est simplement passée de l'action à votre poche. "
            "Sur la BRVM, les rendements atteignent souvent 6 à 10 %.",
            "Pour toucher le dividende, il faut détenir l'action avant la date "
            "de détachement. Ne pas confondre la baisse technique du jour "
            "avec une chute du titre.",
        ),
    ),
    (
        re.compile(r"assembl[ée]e g[ée]n[ée]rale extraordinaire|AGE\b", re.I),
        Interpretation(
            "AG_EXTRAORDINAIRE", "Assemblée générale extraordinaire", -0.2,
            "Une réunion exceptionnelle des actionnaires, convoquée pour des "
            "décisions qui sortent de l'ordinaire.",
            "Une AGE traite de sujets lourds : augmentation de capital, fusion, "
            "changement de statuts. L'effet dépend entièrement de l'ordre du "
            "jour, mais l'incertitude pèse souvent sur le cours.",
            "Lire l'ordre du jour dans le document. C'est là que se trouve "
            "l'information qui compte.",
        ),
    ),
    (
        re.compile(r"assembl[ée]e g[ée]n[ée]rale|convocation|AGO\b", re.I),
        Interpretation(
            "AG_ORDINAIRE", "Assemblée générale ordinaire", 0.0,
            "La réunion annuelle obligatoire des actionnaires : approbation "
            "des comptes, renouvellement des dirigeants.",
            "Événement de routine, sans effet notable sur le cours en "
            "lui-même. Mais c'est l'AG qui vote le dividende de l'exercice.",
            "Surveiller la résolution portant sur l'affectation du résultat : "
            "elle annonce le dividende à venir.",
        ),
    ),
    (
        re.compile(r"franchissement de seuil|d[ée]claration de participation", re.I),
        Interpretation(
            "SEUIL", "Franchissement de seuil", 0.2,
            "Un actionnaire a acheté ou vendu assez d'actions pour dépasser un "
            "palier légal de détention.",
            "Un investisseur qui monte au capital signale sa confiance ; un "
            "désengagement peut inquiéter. L'effet dépend du sens et de "
            "l'identité de l'acteur.",
            "Regarder qui achète ou vend, et dans quel sens.",
        ),
    ),
    (
        re.compile(r"contrat de liquidit[ée]", re.I),
        Interpretation(
            "LIQUIDITE", "Contrat de liquidité", 0.0,
            "Un intermédiaire s'engage à animer le marché du titre en achetant "
            "et vendant régulièrement.",
            "Publication purement technique, sans effet sur la valeur. Elle "
            "indique en revanche que la société se soucie de la négociabilité "
            "de son action.",
            "Aucune action à prendre. Utile à savoir sur un marché où "
            "l'illiquidité est le principal risque.",
        ),
    ),
    (
        re.compile(r"rapport annuel|[ée]tats financiers annuels|comptes annuels", re.I),
        Interpretation(
            "RAPPORT_ANNUEL", "Rapport annuel", 0.1,
            "Le document complet sur l'exercice écoulé : comptes, stratégie, "
            "gouvernance.",
            "Effet limité, car l'essentiel des chiffres a déjà été publié "
            "trimestre après trimestre. Le document apporte surtout du "
            "contexte et des perspectives.",
            "Bonne lecture de fond si le titre vous intéresse durablement. "
            "Regarder l'évolution du résultat net et de l'endettement.",
        ),
    ),
    (
        re.compile(r"rapport d.activit[ée]s|r[ée]sultats|chiffre d.affaires|"
                   r"semestriel|trimestre|trimestriel", re.I),
        Interpretation(
            "RESULTATS", "Publication de résultats", 0.3,
            "La société publie ses performances financières sur la période "
            "écoulée.",
            "Le cours réagit à l'ÉCART entre les résultats et ce que le marché "
            "attendait, pas au niveau absolu. De bons résultats déjà anticipés "
            "peuvent faire baisser le titre ; des résultats moyens mais "
            "meilleurs que craint peuvent le faire monter.",
            "Comparer au même trimestre de l'année précédente. Une progression "
            "du résultat net et une dette maîtrisée sont les deux repères les "
            "plus simples.",
        ),
    ),
    (
        re.compile(r"communiqu[ée] de presse", re.I),
        Interpretation(
            "COMMUNIQUE", "Communiqué de presse", 0.0,
            "Une annonce libre de la société, sans format imposé.",
            "Le contenu peut aller de l'anodin au décisif : nomination, "
            "contrat majeur, incident. Impossible de conclure sans lire.",
            "Ouvrir le document. C'est le seul type de publication dont on ne "
            "peut rien déduire du titre seul.",
        ),
    ),
]

# Mots-cles pour les actualites de marche (texte libre, moins codifie)
MARKET_KEYWORDS: list[tuple[re.Pattern, str, float]] = [
    (re.compile(r"\bcacao\b", re.I),
     "Le cacao pèse lourd dans l'économie ivoirienne : ses variations "
     "influencent la consommation intérieure et donc l'ensemble de la cote.", 0.0),
    (re.compile(r"p[ée]trole|brent|carburant|raffinerie", re.I),
     "Le pétrole affecte directement les marges des distributeurs cotés "
     "(TOTAL CI et SN, VIVO ENERGY) et le coût du transport pour tous.", 0.0),
    (re.compile(r"caoutchouc|h[ée]v[ée]a", re.I),
     "Le caoutchouc détermine les revenus de SOGB et SAPH.", 0.0),
    (re.compile(r"BCEAO|taux directeur|politique mon[ée]taire", re.I),
     "Les décisions de la BCEAO influencent les marges bancaires. Le secteur "
     "financier représente près de la moitié de la cote BRVM.", 0.0),
    (re.compile(r"inflation|prix [àa] la consommation", re.I),
     "L'inflation érode le pouvoir d'achat et pousse la banque centrale à "
     "relever ses taux, ce qui pèse généralement sur les actions.", -0.2),
    (re.compile(r"FMI|Banque mondiale|dette publique|eurobond", re.I),
     "Le financement des États de la zone influence les taux régionaux et la "
     "confiance des investisseurs étrangers.", 0.0),
    (re.compile(r"coup d.[ée]tat|s[ée]curit[ée]|attaque|instabilit[ée]", re.I),
     "L'instabilité politique ou sécuritaire fait fuir les capitaux étrangers "
     "et pèse sur l'ensemble du marché régional.", -0.4),
]

UNKNOWN = Interpretation(
    "AUTRE", "Publication non classée", 0.0,
    "Le format de cette publication ne correspond à aucun type connu.",
    "Aucun effet ne peut être déduit du titre seul.",
    "Ouvrir le document pour juger.",
)


def classify(title: str, is_communique: bool) -> Interpretation:
    """Determine le type d'une publication a partir de son titre."""
    for pattern, interp in RULES:
        if pattern.search(title):
            return interp
    if is_communique:
        return UNKNOWN
    return Interpretation(
        "ACTUALITE", "Actualité de marché", 0.0,
        "Une information économique générale, sans lien direct avec une "
        "société cotée.",
        "Pas d'effet mécanique sur un titre précis. Ce type d'information "
        "façonne le contexte dans lequel évolue le marché.",
        "Lire pour comprendre l'environnement, pas pour agir sur un titre.",
    )


def market_context(title: str, summary: str | None) -> list[str]:
    """Eclairages complementaires pour les actualites de marche."""
    text = f"{title} {summary or ''}"
    return [note for pattern, note, _ in MARKET_KEYWORDS if pattern.search(text)]


def explain(title: str, summary: str | None, is_communique: bool) -> dict:
    """Interpretation complete d'une publication, prete a afficher."""
    interp = classify(title, is_communique)
    notes = market_context(title, summary)

    score = interp.direction
    for pattern, _, weight in MARKET_KEYWORDS:
        if weight and pattern.search(f"{title} {summary or ''}"):
            score = max(-1.0, min(1.0, score + weight))

    return {
        "code": interp.code,
        "label": interp.label,
        "tone": tone_of(score),
        "score": round(score, 2),
        "quoi": interp.quoi,
        "effet": interp.effet,
        "action": interp.action,
        "contexte": notes,
    }
