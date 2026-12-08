"""Tests du stockage des dossiers et de la piste d'audit chaînée."""
import pytest

from api.models.schemas import (
    DossierDecision,
    DossierReport,
    DossierStatus,
    VerificationResult,
)
from api.services.store import DossierNotFound, DossierStore, InvalidTransition


@pytest.fixture
def store(tmp_path):
    s = DossierStore(tmp_path / "test.db")
    yield s
    s.close()


def _report(dossier_id: str, confidence: float, needs_review: bool) -> DossierReport:
    return DossierReport(
        dossier_id=dossier_id, decision=DossierDecision.A_VERIFIER, confidence=confidence,
        needs_human_review=needs_review, anomalies=[], extractions=[],
        verification=VerificationResult(),
    )


def test_cycle_de_vie_dossier(store):
    store.create("D1")
    assert store.get_summary("D1").status == DossierStatus.RECU
    store.save_report(_report("D1", 0.5, True), DossierStatus.EN_ATTENTE_REVUE)

    summary = store.get_summary("D1")
    assert summary.status == DossierStatus.EN_ATTENTE_REVUE
    assert summary.decision_auto == DossierDecision.A_VERIFIER
    assert store.get_report("D1").confidence == 0.5

    resolved = store.resolve_review("D1", "agent.scolarite", DossierDecision.CONFORME)
    assert resolved.status == DossierStatus.REVU
    assert resolved.decision_finale == DossierDecision.CONFORME
    assert resolved.reviewer == "agent.scolarite"


def test_revue_impossible_hors_file(store):
    store.create("D1")
    store.save_report(_report("D1", 0.9, False), DossierStatus.TRAITE_AUTO)
    with pytest.raises(InvalidTransition):
        store.resolve_review("D1", "x", DossierDecision.CONFORME)
    with pytest.raises(DossierNotFound):
        store.resolve_review("inconnu", "x", DossierDecision.CONFORME)


def test_file_triee_par_confiance_croissante(store):
    for did, conf in (("A", 0.65), ("B", 0.25), ("C", 0.5)):
        store.create(did)
        store.save_report(_report(did, conf, True), DossierStatus.EN_ATTENTE_REVUE)
    store.create("D")
    store.save_report(_report("D", 0.9, False), DossierStatus.TRAITE_AUTO)

    pending = store.list_dossiers(status=DossierStatus.EN_ATTENTE_REVUE)
    assert [d.dossier_id for d in pending] == ["B", "C", "A"]


def test_chaine_audit_valide_puis_alteration_detectee(store):
    store.create("D1")
    e1 = store.append_event("D1", "system:pipeline", "dossier.recu", {"pieces": 4})
    e2 = store.append_event("D1", "reviewer:alice", "revue.decision", {"decision": "conforme"})
    assert e1.prev_hash == "0" * 64
    assert e2.prev_hash == e1.hash
    assert store.verify_chain("D1")

    # Altération directe en base d'un événement passé
    store._conn.execute(
        "UPDATE audit_events SET details = ? WHERE seq = ?", ('{"decision": "incomplet"}', e2.seq)
    )
    store._conn.commit()
    assert not store.verify_chain("D1")


def test_suppression_evenement_detectee(store):
    store.create("D1")
    first = store.append_event("D1", "system:pipeline", "a", {})
    store.append_event("D1", "system:pipeline", "b", {})
    store._conn.execute("DELETE FROM audit_events WHERE seq = ?", (first.seq,))
    store._conn.commit()
    assert not store.verify_chain("D1")


def test_chaines_independantes_par_dossier(store):
    store.append_event("D1", "s", "a", {})
    e = store.append_event("D2", "s", "a", {})
    assert e.prev_hash == "0" * 64
    assert store.verify_chain("D1") and store.verify_chain("D2")
