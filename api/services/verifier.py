"""Règles de vérification : complétude du dossier et cohérence entre pièces."""
import re
import unicodedata
from datetime import date

from api.models.schemas import (
    Anomalie,
    DocumentExtraction,
    DocumentType,
    FieldEvidence,
    VerificationResult,
)

_REQUIRED_TYPES = {
    DocumentType.FORMULAIRE,
    DocumentType.IDENTITE,
    DocumentType.RELEVE,
    DocumentType.DOMICILE,
}

_NAME_FIELDS = ("nom", "prenom")


def verify(extractions: list[DocumentExtraction]) -> VerificationResult:
    anomalies: list[Anomalie] = []

    anomalies.extend(_check_completeness(extractions))
    anomalies.extend(_check_consistency(extractions))
    anomalies.extend(_check_grounding(extractions))

    is_complete = not any(a.code.startswith("MISSING_") for a in anomalies)
    is_consistent = not any(a.code.startswith("MISMATCH_") for a in anomalies)

    return VerificationResult(
        anomalies=anomalies,
        is_complete=is_complete,
        is_consistent=is_consistent,
    )


def _evidence(doc: DocumentExtraction | None, champ: str) -> list[FieldEvidence]:
    """Provenance du champ `champ` dans la pièce `doc` (vide si non calculée)."""
    if doc is None:
        return []
    return [ev for ev in doc.evidence if ev.champ == champ]


def _first_page(evidence: list[FieldEvidence]) -> int | None:
    return next((ev.page for ev in evidence if ev.page is not None), None)


def _check_grounding(extractions: list[DocumentExtraction]) -> list[Anomalie]:
    """Signale (niveau info) les valeurs extraites introuvables dans le texte source.

    Niveau `info` en J1 : n'influence pas le score de confiance tant que le taux de
    faux positifs n'a pas été mesuré sur le jeu d'évaluation bout en bout.
    """
    anomalies: list[Anomalie] = []
    for doc in extractions:
        for ev in doc.evidence:
            if not ev.found:
                anomalies.append(Anomalie(
                    code="CHAMP_NON_LOCALISE",
                    message=(
                        f"Valeur extraite '{ev.valeur}' ({ev.champ}) introuvable "
                        f"dans le texte de {doc.filename}"
                    ),
                    severity="info",
                    piece=doc.filename,
                    champ=ev.champ,
                    evidence=[ev],
                ))
    return anomalies


def _check_completeness(extractions: list[DocumentExtraction]) -> list[Anomalie]:
    present = {e.doc_type for e in extractions}
    missing = _REQUIRED_TYPES - present
    return [
        Anomalie(
            code=f"MISSING_{t.value.upper()}",
            message=f"Pièce obligatoire absente : {t.value}",
            severity="error",
        )
        for t in missing
    ]


def _check_consistency(extractions: list[DocumentExtraction]) -> list[Anomalie]:
    anomalies: list[Anomalie] = []
    by_type = {e.doc_type: e for e in extractions}

    docs_with_identity = [
        e for e in extractions
        if e.doc_type in (DocumentType.FORMULAIRE, DocumentType.IDENTITE, DocumentType.RELEVE)
    ]

    anomalies.extend(_cross_check_names(docs_with_identity))
    anomalies.extend(_check_dates(by_type))
    anomalies.extend(_check_address(by_type))

    return anomalies


def _normalize(value: str | None) -> str:
    """Majuscules, sans accents ; tirets et espaces multiples ramenés à un espace.

    Évite les faux MISMATCH sur des variantes d'écriture d'un même nom (Sène / SENE,
    Awa-Marie / Awa Marie), fréquentes entre pièces et après OCR.
    """
    if not value:
        return ""
    nfkd = unicodedata.normalize("NFKD", value)
    no_accents = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[\s\-]+", " ", no_accents).strip().upper()


def _cross_check_names(docs: list[DocumentExtraction]) -> list[Anomalie]:
    """Vérifie que nom + prénom sont identiques sur toutes les pièces qui les portent."""
    anomalies: list[Anomalie] = []
    reference: DocumentExtraction | None = None

    for doc in docs:
        if not (doc.fields.nom or doc.fields.prenom):
            continue
        if reference is None:
            reference = doc
            continue

        ref_nom = _normalize(reference.fields.nom)
        ref_prenom = _normalize(reference.fields.prenom)
        cur_nom = _normalize(doc.fields.nom)
        cur_prenom = _normalize(doc.fields.prenom)

        if ref_nom and cur_nom and ref_nom != cur_nom:
            anomalies.append(Anomalie(
                code="MISMATCH_NOM",
                message=(
                    f"Nom différent entre {reference.filename} ({reference.fields.nom}) "
                    f"et {doc.filename} ({doc.fields.nom})"
                ),
                severity="error",
                piece=doc.filename,
                champ="nom",
                page=_first_page(_evidence(doc, "nom")),
                evidence=_evidence(reference, "nom") + _evidence(doc, "nom"),
            ))
        if ref_prenom and cur_prenom and ref_prenom != cur_prenom:
            anomalies.append(Anomalie(
                code="MISMATCH_PRENOM",
                message=(
                    f"Prénom différent entre {reference.filename} ({reference.fields.prenom}) "
                    f"et {doc.filename} ({doc.fields.prenom})"
                ),
                severity="error",
                piece=doc.filename,
                champ="prenom",
                page=_first_page(_evidence(doc, "prenom")),
                evidence=_evidence(reference, "prenom") + _evidence(doc, "prenom"),
            ))

    return anomalies


def _check_dates(by_type: dict[DocumentType, DocumentExtraction]) -> list[Anomalie]:
    anomalies: list[Anomalie] = []
    today = date.today()

    formulaire = by_type.get(DocumentType.FORMULAIRE)
    identite = by_type.get(DocumentType.IDENTITE)
    releve = by_type.get(DocumentType.RELEVE)

    # Date de naissance cohérente entre formulaire et pièce d'identité
    if formulaire and identite:
        dob_f = formulaire.fields.date_naissance
        dob_i = identite.fields.date_naissance
        if dob_f and dob_i and dob_f != dob_i:
            anomalies.append(Anomalie(
                code="MISMATCH_DATE_NAISSANCE",
                message=f"Date de naissance différente : {dob_f} (formulaire) vs {dob_i} (identité)",
                severity="error",
                piece=identite.filename,
                champ="date_naissance",
                page=_first_page(_evidence(identite, "date_naissance")),
                evidence=(
                    _evidence(formulaire, "date_naissance")
                    + _evidence(identite, "date_naissance")
                ),
            ))

    # Année d'obtention du diplôme cohérente (pas dans le futur)
    if releve and releve.fields.annee_obtention:
        year = releve.fields.annee_obtention
        if year > today.year:
            anomalies.append(Anomalie(
                code="INVALID_ANNEE_DIPLOME",
                message=f"Année d'obtention {year} est dans le futur",
                severity="error",
                piece=releve.filename,
                champ="annee_obtention",
                page=_first_page(_evidence(releve, "annee_obtention")),
                evidence=_evidence(releve, "annee_obtention"),
            ))

    return anomalies


def _check_address(by_type: dict[DocumentType, DocumentExtraction]) -> list[Anomalie]:
    anomalies: list[Anomalie] = []
    formulaire = by_type.get(DocumentType.FORMULAIRE)
    domicile = by_type.get(DocumentType.DOMICILE)

    if formulaire and domicile:
        addr_f = _normalize(formulaire.fields.adresse)
        addr_d = _normalize(domicile.fields.adresse)
        # Vérification allégée : on contrôle juste que le code postal ou la ville coïncide
        if addr_f and addr_d:
            words_f = set(addr_f.split())
            words_d = set(addr_d.split())
            overlap = words_f & words_d
            if len(overlap) < 2:
                anomalies.append(Anomalie(
                    code="MISMATCH_ADRESSE",
                    message="Adresse peu cohérente entre le formulaire et le justificatif de domicile",
                    severity="warning",
                    piece=domicile.filename,
                    champ="adresse",
                    page=_first_page(_evidence(domicile, "adresse")),
                    evidence=_evidence(formulaire, "adresse") + _evidence(domicile, "adresse"),
                ))

    return anomalies
