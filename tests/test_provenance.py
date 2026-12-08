"""Tests de la provenance des champs (rattachement à l'extrait source Docling)."""
from datetime import date

from api.models.schemas import (
    CandidatFields,
    DoclingElement,
    DocumentExtraction,
    DocumentType,
    ParsedDocument,
)
from api.services.provenance import locate_evidence, normalize_text
from api.services.verifier import verify


def _doc(elements: list[tuple[int, str]], raw_text: str = "") -> ParsedDocument:
    return ParsedDocument(
        filename="cni.pdf",
        doc_type=DocumentType.IDENTITE,
        raw_text=raw_text or "\n".join(t for _, t in elements),
        elements=[DoclingElement(page=p, bbox=[0, 0, 10, 10], text=t) for p, t in elements],
    )


def test_normalize_text_ignore_casse_et_accents():
    assert normalize_text("  SÈNE,  Aïssatou ") == "sene aissatou"


def test_valeur_localisee_avec_page_et_extrait():
    doc = _doc([(1, "RÉPUBLIQUE"), (2, "Nom : DIALLO"), (2, "Né le 14/05/1998 à Labé")])
    fields = CandidatFields(nom="Diallo", date_naissance=date(1998, 5, 14))
    evidence = {ev.champ: ev for ev in locate_evidence(doc, fields)}

    assert evidence["nom"].found and evidence["nom"].page == 2
    assert evidence["nom"].extrait == "Nom : DIALLO"
    assert evidence["date_naissance"].found
    assert "14/05/1998" in evidence["date_naissance"].extrait


def test_valeur_absente_du_texte_signalee():
    doc = _doc([(1, "Nom : DIALLO")])
    evidence = locate_evidence(doc, CandidatFields(nom="Diallo", prenom="Ousmane"))
    by_champ = {ev.champ: ev for ev in evidence}
    assert by_champ["nom"].found
    assert not by_champ["prenom"].found
    assert by_champ["prenom"].page is None


def test_repli_sur_texte_brut_sans_elements():
    doc = ParsedDocument(filename="f.pdf", raw_text="Moyenne générale : 14,5\n")
    (ev,) = locate_evidence(doc, CandidatFields(moyenne=14.5))
    assert ev.found and ev.page is None and "14,5" in ev.extrait


def test_champs_nuls_ignores():
    doc = _doc([(1, "x")])
    assert locate_evidence(doc, CandidatFields()) == []


def test_verifier_attache_la_provenance_aux_anomalies():
    form_doc = ParsedDocument(
        filename="formulaire.pdf", doc_type=DocumentType.FORMULAIRE, raw_text="",
        elements=[DoclingElement(page=1, text="Nom : Diallo")],
    )
    cni_doc = ParsedDocument(
        filename="cni.pdf", doc_type=DocumentType.IDENTITE, raw_text="",
        elements=[DoclingElement(page=1, text="NOM BARRY")],
    )
    exts = []
    for parsed, nom in ((form_doc, "Diallo"), (cni_doc, "Barry")):
        fields = CandidatFields(nom=nom)
        exts.append(DocumentExtraction(
            doc_type=parsed.doc_type, filename=parsed.filename, fields=fields,
            raw_response="{}", evidence=locate_evidence(parsed, fields),
        ))

    result = verify(exts)
    mismatch = next(a for a in result.anomalies if a.code == "MISMATCH_NOM")
    assert {ev.piece for ev in mismatch.evidence} == {"formulaire.pdf", "cni.pdf"}
    assert mismatch.page == 1


def test_champ_non_localise_produit_une_anomalie_info():
    parsed = _doc([(1, "Nom : DIALLO")])
    fields = CandidatFields(nom="Diallo", prenom="Inventé")
    ext = DocumentExtraction(
        doc_type=DocumentType.IDENTITE, filename="cni.pdf", fields=fields,
        raw_response="{}", evidence=locate_evidence(parsed, fields),
    )
    result = verify([ext])
    infos = [a for a in result.anomalies if a.code == "CHAMP_NON_LOCALISE"]
    assert len(infos) == 1 and infos[0].severity == "info" and infos[0].champ == "prenom"
