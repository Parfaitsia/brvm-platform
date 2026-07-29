"""Recuperation du contenu des articles et communiques.

Deux formats :
- Article Sika : page HTML. Le corps utile se situe entre le titre <h1>
  et la mention "Publie le JJ/MM/AA". Le reste est de la navigation.
- Communique : fichier PDF. Extraction via pypdf.

Les articles marques (P) sont reserves aux abonnes : leur URL bascule
vers /premium/ et le contenu n'est pas accessible. On le signale
explicitement plutot que de produire un resume tronque.
"""

from __future__ import annotations

import io
import re

import httpx
from bs4 import BeautifulSoup

from app.core.logging import get_logger

logger = get_logger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}

END_MARKER = re.compile(r"Publi[ée]\s+le\s+\d{2}/\d{2}/\d{2}")
NOISE = re.compile(
    r"^(voir aussi|actualites relatives|soyez le premier|pour poster|"
    r"copyright|we are social|tweet)",
    re.I,
)
MIN_CONTENT = 200      # en deca, l'extraction a echoue ou l'article est tronque
MAX_CONTENT = 12_000   # au-dela, on tronque : inutile pour un resume


class ContentUnavailable(RuntimeError):
    """Le contenu ne peut pas etre recupere (premium, scan, erreur reseau)."""


def extract_article(html: str) -> str:
    """Extrait le corps d'un article Sika."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "form"]):
        tag.decompose()

    h1 = soup.find("h1")
    if h1 is None:
        raise ContentUnavailable("titre introuvable dans la page")

    parts: list[str] = []
    for el in h1.find_all_next(["p", "h2", "h3"]):
        text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if not text:
            continue
        # La mention "Publie le ..." clot le corps de l'article
        if END_MARKER.search(text):
            break
        if NOISE.match(text):
            continue
        if len(text) < 25 and el.name == "p":
            continue  # legendes, mentions courtes
        parts.append(text)

    body = "\n\n".join(parts).strip()
    if len(body) < MIN_CONTENT:
        raise ContentUnavailable(
            "contenu trop court : article premium ou extraction en echec"
        )
    return body[:MAX_CONTENT]


def extract_pdf(data: bytes) -> str:
    """Extrait le texte d'un communique PDF."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ContentUnavailable(
            "pypdf non installe (pip install pypdf)"
        ) from exc

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [p.extract_text() or "" for p in reader.pages[:12]]
    except Exception as exc:  # noqa: BLE001
        raise ContentUnavailable(f"PDF illisible : {exc}") from exc

    text = re.sub(r"\n{3,}", "\n\n", "\n".join(pages)).strip()
    if len(text) < MIN_CONTENT:
        raise ContentUnavailable(
            "PDF sans texte extractible : probablement un scan (OCR requis)"
        )
    return text[:MAX_CONTENT]


async def fetch_content(client: httpx.AsyncClient, url: str) -> str:
    """Recupere et extrait le contenu d'une publication."""
    if "/premium/" in url:
        raise ContentUnavailable("article reserve aux abonnes Sika")

    r = await client.get(url, timeout=40, follow_redirects=True)
    if r.status_code != 200:
        raise ContentUnavailable(f"HTTP {r.status_code}")

    # Une redirection vers /premium/ signale un article payant
    if "/premium/" in str(r.url):
        raise ContentUnavailable("article reserve aux abonnes Sika")

    ctype = r.headers.get("content-type", "")
    if "pdf" in ctype.lower() or url.lower().endswith(".pdf"):
        return extract_pdf(r.content)
    return extract_article(r.text)
