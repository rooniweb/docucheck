"""Tests du client Docling Serve : requête envoyée et lecture de la réponse.

La fixture `fixtures/docling_serve_releve.json` reproduit le format de réponse de
`POST /v1/convert/file` (to_formats = json + text). Son `json_content` a été construit avec
l'API officielle docling-core (2.110, schéma DoclingDocument 1.13.0) à partir d'un relevé
de notes fictif ; ce n'est pas une capture d'un serveur Docling réel.
"""
import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from api.core.config import settings
from api.models.schemas import CandidatFields, DocumentType, DossierSubmit
from api.services import docling_client
from api.services.pipeline import UpstreamError, process_dossier
from api.services.provenance import locate_evidence

FIXTURE = Path(__file__).parent / "fixtures" / "docling_serve_releve.json"


@pytest.fixture
def response() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _element(parsed, text):
    return next(el for el in parsed.elements if el.text == text)


def test_reponse_docling_convertie_en_document(response):
    parsed = docling_client.parse_response(response, filename="releve.pdf", latency_ms=12.5)

    assert parsed.filename == "releve.pdf" and parsed.parse_latency_ms == 12.5
    assert parsed.doc_type == DocumentType.RELEVE
    assert parsed.raw_text.startswith("Relevé de notes")
    assert len(parsed.tables) == 1

    # Textes : page et bbox ramenée en haut à gauche (page A4 de 842 pt de haut)
    nom = _element(parsed, "Nom : DIOP")
    assert nom.page == 1 and nom.bbox == [72.0, 122.0, 220.0, 136.0]
    assert _element(parsed, "Mention : Bien").page == 2

    # Cellules de tableau : page du tableau, bbox de la cellule
    annee = _element(parsed, "2022")
    assert annee.page == 1 and annee.bbox == [72.0, 257.0, 250.0, 272.0]


def test_provenance_sur_reponse_docling(response):
    """Les valeurs d'un relevé (texte et tableau) sont rattachées à leur page et leur bbox."""
    parsed = docling_client.parse_response(response, filename="releve.pdf")
    fields = CandidatFields(
        nom="Diop", prenom="Awa", date_naissance=date(2001, 2, 3),
        annee_obtention=2022, moyenne=14.5,
    )
    evidence = {ev.champ: ev for ev in locate_evidence(parsed, fields)}

    assert all(ev.found and ev.page == 1 and ev.bbox for ev in evidence.values())
    assert evidence["moyenne"].extrait == "14,50"
    assert evidence["annee_obtention"].extrait == "2022"


def test_bbox_origine_haut_gauche_conservee_et_hauteur_inconnue():
    pages = {"1": {"size": {"width": 595.0, "height": 842.0}, "page_no": 1}}
    top_left = {"l": 10, "t": 20, "r": 30, "b": 40, "coord_origin": "TOPLEFT"}
    bottom_left = {"l": 10, "t": 40, "r": 30, "b": 20, "coord_origin": "BOTTOMLEFT"}

    assert docling_client._bbox_top_left(top_left, 1, pages) == [10.0, 20.0, 30.0, 40.0]
    assert docling_client._bbox_top_left(bottom_left, 1, pages) == [10.0, 802.0, 30.0, 822.0]
    # Page inconnue : pas de bbox dans un repère ambigu
    assert docling_client._bbox_top_left(bottom_left, 2, pages) is None


def test_texte_de_repli_markdown_puis_elements(response):
    response["document"]["text_content"] = None
    response["document"]["md_content"] = "# Relevé de notes"
    assert docling_client.parse_response(response, "r.pdf").raw_text == "# Relevé de notes"

    response["document"]["md_content"] = None
    raw = docling_client.parse_response(response, "r.pdf").raw_text
    assert "Nom : DIOP" in raw and "14,50" in raw


@pytest.mark.parametrize("status", ["failure", "skipped"])
def test_conversion_echouee_leve_une_erreur(response, status):
    response["status"] = status
    with pytest.raises(docling_client.DoclingConversionError):
        docling_client.parse_response(response, "r.pdf")


async def test_requete_envoyee_a_docling_serve(response, tmp_path, monkeypatch):
    pdf = tmp_path / "releve.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% fichier factice\n")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.read()
        return httpx.Response(200, json=response)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(settings, "docling_base_url", "http://docling:5001")

    parsed = await docling_client.parse_document(pdf)

    assert seen["url"] == "http://docling:5001/v1/convert/file"
    body = seen["body"]
    # Une option par champ multipart ; les deux formats de sortie sont demandés
    for name, value in [("to_formats", "json"), ("to_formats", "text"),
                        ("do_ocr", "true"), ("table_mode", "accurate")]:
        assert f'name="{name}"\r\n\r\n{value}\r\n'.encode() in body
    assert b'name="files"; filename="releve.pdf"' in body
    assert parsed.filename == "releve.pdf" and parsed.doc_type == DocumentType.RELEVE


async def test_echec_de_conversion_devient_erreur_amont(monkeypatch):
    async def failing_parse(path):
        raise docling_client.DoclingConversionError("conversion Docling : statut failure")

    monkeypatch.setattr(docling_client, "parse_document", failing_parse)
    with pytest.raises(UpstreamError) as exc_info:
        await process_dossier(DossierSubmit(dossier_id="D50", files=["releve.pdf"]))
    assert exc_info.value.service == "docling"
