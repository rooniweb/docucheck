"""Client HTTP pour Docling Serve (conteneur Docker, API REST v1).

Contrat utilisé : `POST /v1/convert/file` (multipart). Chaque option de conversion est un
champ de formulaire distinct ; on demande deux sorties :

- `json` : le DoclingDocument (`document.json_content`) — textes et cellules de tableaux
  avec leur provenance (page + bbox), nécessaires à la provenance des valeurs extraites ;
- `text` : le texte brut (`document.text_content`) envoyé au LLM et utilisé pour classer la pièce.
"""
import time
from pathlib import Path
from typing import Any

import httpx

from api.core.config import settings
from api.models.schemas import DoclingElement, DocumentType, ParsedDocument

# Options de conversion Docling Serve (une valeur par champ, champs répétés pour les listes)
_CONVERT_OPTIONS: dict[str, str | list[str]] = {
    "to_formats": ["json", "text"],
    "do_ocr": "true",
    "table_mode": "accurate",
    "image_export_mode": "placeholder",
}

_OK_STATUSES = {"success", "partial_success"}

_KEYWORD_MAP: dict[DocumentType, list[str]] = {
    DocumentType.FORMULAIRE: ["formulaire", "inscription", "candidature", "demande"],
    DocumentType.IDENTITE: ["carte nationale", "passeport", "identité", "cni", "cnib"],
    DocumentType.RELEVE: ["relevé", "notes", "baccalauréat", "diplôme", "moyenne", "bulletin"],
    DocumentType.DOMICILE: ["domicile", "résidence", "quittance", "loyer", "facture", "edf", "orange"],
}


class DoclingConversionError(Exception):
    """Docling Serve a répondu sans pouvoir convertir le document (statut `failure`, `skipped`…)."""


def _classify_type(text: str) -> DocumentType:
    text_lower = text.lower()
    scores: dict[DocumentType, int] = {t: 0 for t in DocumentType if t != DocumentType.INCONNU}
    for doc_type, keywords in _KEYWORD_MAP.items():
        scores[doc_type] = sum(1 for kw in keywords if kw in text_lower)
    best = max(scores, key=lambda t: scores[t])
    return best if scores[best] > 0 else DocumentType.INCONNU


async def parse_document(file_path: str | Path) -> ParsedDocument:
    """Envoie un PDF à Docling Serve et retourne le document structuré."""
    path = Path(file_path)
    start = time.perf_counter()

    async with httpx.AsyncClient(timeout=120) as client:
        with open(path, "rb") as f:
            resp = await client.post(
                f"{settings.docling_base_url}/v1/convert/file",
                files={"files": (path.name, f, "application/pdf")},
                data=_CONVERT_OPTIONS,
            )
        resp.raise_for_status()

    latency_ms = (time.perf_counter() - start) * 1000
    return parse_response(resp.json(), filename=path.name, latency_ms=latency_ms)


def parse_response(
    data: dict[str, Any], filename: str, latency_ms: float = 0.0
) -> ParsedDocument:
    """Convertit une réponse de Docling Serve (`/v1/convert/file`) en `ParsedDocument`."""
    status = data.get("status", "success")
    if status not in _OK_STATUSES:
        raise DoclingConversionError(f"conversion Docling : statut {status}")

    document = data.get("document") or {}
    content = document.get("json_content") or {}
    pages = content.get("pages") or {}

    elements = _text_elements(content, pages) + _table_cell_elements(content, pages)
    raw_text = (
        document.get("text_content")
        or document.get("md_content")
        or "\n".join(el.text for el in elements)
    )

    return ParsedDocument(
        filename=filename,
        doc_type=_classify_type(raw_text),
        raw_text=raw_text,
        elements=elements,
        tables=content.get("tables") or [],
        parse_latency_ms=latency_ms,
    )


def _first_prov(item: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
    """Page et bbox de la première provenance d'un élément DoclingDocument."""
    provs = item.get("prov") or [{}]
    return int(provs[0].get("page_no") or 1), provs[0].get("bbox")


def _bbox_top_left(
    box: dict[str, Any] | None, page: int, pages: dict[str, Any]
) -> list[float] | None:
    """Bbox Docling → `[l, t, r, b]` en points, origine en haut à gauche de la page.

    Docling exprime souvent les bbox des PDF avec une origine en bas à gauche : on les
    ramène en haut à gauche (convention des visionneuses) grâce à la hauteur de la page.
    Sans hauteur de page connue, la bbox est omise plutôt que renvoyée dans un repère ambigu.
    """
    if not box:
        return None
    left, top, right, bottom = (float(box.get(k, 0.0)) for k in ("l", "t", "r", "b"))
    if str(box.get("coord_origin", "TOPLEFT")).upper() == "BOTTOMLEFT":
        height = ((pages.get(str(page)) or {}).get("size") or {}).get("height")
        if height is None:
            return None
        top, bottom = float(height) - top, float(height) - bottom
    return [round(v, 2) for v in (left, top, right, bottom)]


def _text_elements(content: dict[str, Any], pages: dict[str, Any]) -> list[DoclingElement]:
    elements: list[DoclingElement] = []
    for item in content.get("texts") or []:
        text = (item.get("text") or "").strip()
        if not text:
            continue
        page, box = _first_prov(item)
        elements.append(
            DoclingElement(page=page, bbox=_bbox_top_left(box, page, pages), text=text)
        )
    return elements


def _table_cell_elements(content: dict[str, Any], pages: dict[str, Any]) -> list[DoclingElement]:
    """Une entrée par cellule non vide : les valeurs d'un relevé de notes sont souvent en tableau."""
    elements: list[DoclingElement] = []
    for table in content.get("tables") or []:
        page, _ = _first_prov(table)
        for cell in (table.get("data") or {}).get("table_cells") or []:
            text = (cell.get("text") or "").strip()
            if text:
                elements.append(DoclingElement(
                    page=page, bbox=_bbox_top_left(cell.get("bbox"), page, pages), text=text,
                ))
    return elements
