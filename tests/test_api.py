"""Tests d'intégration de l'API : upload, file de revue humaine, piste d'audit.

Docling Serve et la passerelle LLM sont simulés (aucun service externe requis).
"""
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from api.core.config import settings
from api.deps import get_store
from api.main import app
from api.models.schemas import (
    CandidatFields,
    DoclingElement,
    DocumentExtraction,
    DocumentType,
    ParsedDocument,
)
from api.services import docling_client, extractor
from api.services.store import DossierStore

PDF = b"%PDF-1.4\n% fichier factice\n"

_TYPES = {
    "formulaire": DocumentType.FORMULAIRE,
    "cni": DocumentType.IDENTITE,
    "releve": DocumentType.RELEVE,
    "quittance": DocumentType.DOMICILE,
}

# Champs "renvoyés par le LLM" par pièce — le nom de la CNI est surchargeable par test
FIELDS = {
    "formulaire": {"nom": "Diallo", "prenom": "Awa", "date_naissance": date(2001, 2, 3),
                   "adresse": "5 rue des Manguiers Dakar"},
    "cni": {"nom": "Diallo", "prenom": "Awa", "date_naissance": date(2001, 2, 3)},
    "releve": {"nom": "Diallo", "prenom": "Awa", "annee_obtention": 2020},
    "quittance": {"nom": "Diallo", "prenom": "Awa", "adresse": "5 rue des Manguiers Dakar"},
}


def _key(filename: str) -> str:
    return Path(filename).stem.split("_")[-1]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    store = DossierStore(tmp_path / "test.db")
    app.dependency_overrides[get_store] = lambda: store
    fields = {k: dict(v) for k, v in FIELDS.items()}

    async def fake_parse(path):
        key = _key(str(path))
        text = "\n".join(f"{k}: {v.strftime('%d/%m/%Y') if isinstance(v, date) else v}"
                         for k, v in fields[key].items())
        return ParsedDocument(
            filename=Path(path).name, doc_type=_TYPES[key], raw_text=text,
            elements=[DoclingElement(page=1, text=line) for line in text.splitlines()],
            parse_latency_ms=1.0,
        )

    async def fake_extract(parsed):
        key = _key(parsed.filename)
        return DocumentExtraction(
            doc_type=parsed.doc_type, filename=parsed.filename,
            fields=CandidatFields(**fields[key]), raw_response="{}", model_used="fake/model",
        )

    monkeypatch.setattr(docling_client, "parse_document", fake_parse)
    monkeypatch.setattr(extractor, "extract_fields", fake_extract)
    with TestClient(app) as c:
        c.fields = fields  # permet aux tests de modifier la "sortie LLM"
        yield c
    app.dependency_overrides.clear()
    store.close()


def _files(names=("formulaire", "cni", "releve", "quittance")):
    return [("files", (f"{n}.pdf", PDF, "application/pdf")) for n in names]


def test_dossier_conforme_traite_automatiquement(client):
    r = client.post("/dossiers/upload", files=_files(), data={"dossier_id": "D01"})
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["decision"] == "conforme" and not report["needs_human_review"]
    # Provenance : chaque champ extrait est rattaché à son extrait source
    ev = report["extractions"][0]["evidence"]
    assert ev and all(e["found"] and e["page"] == 1 for e in ev)

    detail = client.get("/dossiers/D01").json()
    assert detail["summary"]["status"] == "traite_auto"
    assert client.get("/reviews").json() == []

    audit = client.get("/dossiers/D01/audit").json()
    actions = [e["action"] for e in audit["events"]]
    assert actions[0] == "dossier.recu" and actions[-1] == "decision.automatique"
    assert actions.count("pipeline.extraction") == 4
    assert audit["chain_valid"]


def test_flux_revue_humaine_complet(client):
    client.fields["cni"]["nom"] = "Barry"
    r = client.post("/dossiers/upload", files=_files(), data={"dossier_id": "D03"})
    report = r.json()
    assert report["needs_human_review"]
    mismatch = next(a for a in report["anomalies"] if a["code"] == "MISMATCH_NOM")
    assert {e["piece"] for e in mismatch["evidence"]} == {"formulaire.pdf", "cni.pdf"}

    pending = client.get("/reviews").json()
    assert [d["dossier_id"] for d in pending] == ["D03"]

    # Dérogation sans justification refusée
    r = client.post("/reviews/D03/decision", json={"reviewer": "agent1", "decision": "conforme"})
    assert r.status_code == 422

    r = client.post("/reviews/D03/decision", json={
        "reviewer": "agent1", "decision": "conforme",
        "comment": "Nom d'usage vs nom de naissance, vérifié sur acte",
    })
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "revu" and r.json()["decision_finale"] == "conforme"
    assert client.get("/reviews").json() == []

    # Deuxième décision refusée : le dossier n'est plus dans la file
    r = client.post("/reviews/D03/decision",
                    json={"reviewer": "agent2", "decision": "a_verifier"})
    assert r.status_code == 409

    audit = client.get("/dossiers/D03/audit").json()
    last = audit["events"][-1]
    assert last["actor"] == "reviewer:agent1" and last["action"] == "revue.decision"
    assert last["details"]["derogation"] is True
    assert audit["chain_valid"]


def test_confirmation_sans_commentaire_acceptee(client):
    client.fields["cni"]["nom"] = "Barry"
    client.post("/dossiers/upload", files=_files(), data={"dossier_id": "D10"})
    auto = client.get("/dossiers/D10").json()["summary"]["decision_auto"]
    r = client.post("/reviews/D10/decision", json={"reviewer": "agent1", "decision": auto})
    assert r.status_code == 200


def test_dossier_inconnu(client):
    assert client.get("/dossiers/nope").status_code == 404
    assert client.get("/dossiers/nope/audit").status_code == 404
    r = client.post("/reviews/nope/decision", json={"reviewer": "a", "decision": "conforme"})
    assert r.status_code == 404


def test_upload_refuse_non_pdf_et_id_invalide(client):
    r = client.post("/dossiers/upload",
                    files=[("files", ("x.pdf", b"MZ\x90binaire", "application/pdf"))])
    assert r.status_code == 415
    r = client.post("/dossiers/upload", files=_files(), data={"dossier_id": "../evil"})
    assert r.status_code == 422


def test_upload_refuse_fichier_trop_gros(client, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    r = client.post("/dossiers/upload", files=_files(("cni",)))
    assert r.status_code == 413


def test_nom_de_fichier_assaini(client, tmp_path):
    r = client.post("/dossiers/upload",
                    files=[("files", ("../../etc/cni.pdf", PDF, "application/pdf"))],
                    data={"dossier_id": "D20"})
    assert r.status_code == 200, r.text
    assert (tmp_path / "uploads" / "D20" / "cni.pdf").is_file()
    assert not (tmp_path.parent / "etc").exists()


def test_identifiant_en_double_refuse(client):
    assert client.post("/dossiers/upload", files=_files(), data={"dossier_id": "D1"}).status_code == 200
    r = client.post("/dossiers/upload", files=_files(), data={"dossier_id": "D1"})
    assert r.status_code == 409


def test_submit_refuse_chemin_hors_repertoire_donnees(client):
    r = client.post("/dossiers/submit", json={"dossier_id": "D30", "files": ["/etc/passwd"]})
    assert r.status_code == 400


def test_submit_fichiers_sous_data_dir(client, tmp_path):
    paths = []
    for n in ("formulaire", "cni", "releve", "quittance"):
        p = tmp_path / "inbox" / f"{n}.pdf"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(PDF)
        paths.append(str(p))
    r = client.post("/dossiers/submit", json={"dossier_id": "D31", "files": paths})
    assert r.status_code == 200, r.text


def test_service_amont_indisponible_renvoie_502_et_trace(client, monkeypatch):
    async def failing_parse(path):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(docling_client, "parse_document", failing_parse)
    r = client.post("/dossiers/upload", files=_files(), data={"dossier_id": "D40"})
    assert r.status_code == 502
    assert "refused" not in r.text  # pas de fuite du détail technique

    assert client.get("/dossiers/D40").json()["summary"]["status"] == "erreur"
    audit = client.get("/dossiers/D40/audit").json()
    assert audit["events"][-1]["action"] == "pipeline.erreur"
    assert audit["events"][-1]["details"]["service"] == "docling"
