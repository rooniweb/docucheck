"""Provenance des champs extraits : rattache chaque valeur à l'extrait source Docling.

Approche déterministe (sans LLM) : la valeur extraite est normalisée (casse, accents,
espaces) puis recherchée dans les éléments Docling (page + bbox), puis dans le texte brut.
Une valeur introuvable est signalée `found=False` : c'est un indice d'erreur d'OCR ou
d'hallucination du modèle, exposé au valideur humain.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date

from api.models.schemas import CandidatFields, FieldEvidence, ParsedDocument

_SNIPPET_MAX = 200


def normalize_text(value: str) -> str:
    """Minuscules, sans accents, ponctuation légère retirée, espaces compactés."""
    nfkd = unicodedata.normalize("NFKD", value)
    no_accents = "".join(c for c in nfkd if not unicodedata.combining(c))
    lowered = no_accents.casefold()
    lowered = re.sub(r"[,;:'’\"()]", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def _candidates(value: object) -> list[str]:
    """Représentations textuelles plausibles d'une valeur dans un document."""
    if isinstance(value, date):
        return [
            value.strftime("%d/%m/%Y"),
            value.strftime("%d-%m-%Y"),
            value.strftime("%d.%m.%Y"),
            value.isoformat(),
        ]
    if isinstance(value, float):
        txt = f"{value:g}"
        variants = {txt, txt.replace(".", ",")}
        if value.is_integer():
            variants |= {f"{value:.1f}", f"{value:.2f}", f"{value:.2f}".replace(".", ",")}
        return sorted(variants)
    return [str(value)]


def _snippet(text: str) -> str:
    text = text.strip()
    return text if len(text) <= _SNIPPET_MAX else text[: _SNIPPET_MAX - 1] + "…"


def locate_field(doc: ParsedDocument, champ: str, value: object) -> FieldEvidence:
    shown = value.isoformat() if isinstance(value, date) else str(value)
    needles = [normalize_text(c) for c in _candidates(value)]
    needles = [n for n in needles if n]

    for el in doc.elements:
        hay = normalize_text(el.text)
        if any(n in hay for n in needles):
            return FieldEvidence(
                champ=champ, valeur=shown, piece=doc.filename, found=True,
                page=el.page, bbox=el.bbox, extrait=_snippet(el.text),
            )

    # Repli : texte brut (sans position) — on renvoie la ligne qui contient la valeur
    for line in doc.raw_text.splitlines():
        hay = normalize_text(line)
        if hay and any(n in hay for n in needles):
            return FieldEvidence(
                champ=champ, valeur=shown, piece=doc.filename, found=True,
                extrait=_snippet(line),
            )

    return FieldEvidence(champ=champ, valeur=shown, piece=doc.filename, found=False)


def locate_evidence(doc: ParsedDocument, fields: CandidatFields) -> list[FieldEvidence]:
    """Retourne la provenance de chaque champ non nul extrait du document."""
    return [
        locate_field(doc, champ, value)
        for champ, value in fields.model_dump().items()
        if value is not None and value != ""
    ]
