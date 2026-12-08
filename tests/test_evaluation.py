"""Tests du harnais d'évaluation (calcul des métriques + garde-fou métier)."""
import json

from evaluation.run import DEFAULT_CASES, build_extractions, evaluate, main

_BASE = {
    "formulaire_inscription": {"nom": "Ba", "prenom": "Ali"},
    "piece_identite": {"nom": "Ba", "prenom": "Ali"},
    "releve_notes": {"nom": "Ba", "prenom": "Ali"},
    "justificatif_domicile": {"nom": "Ba", "prenom": "Ali"},
}


def test_build_extractions_surcharge_et_piece_absente():
    exts = build_extractions(_BASE, {"piece_identite": None, "releve_notes": {"nom": "Sy"}})
    by_type = {e.doc_type.value: e for e in exts}
    assert "piece_identite" not in by_type
    assert by_type["releve_notes"].fields.nom == "Sy"
    assert by_type["formulaire_inscription"].fields.nom == "Ba"


def test_metriques_calculees():
    dataset = {"nom": "mini", "base": _BASE, "cases": [
        {"id": "A", "description": "ok", "pieces": {},
         "expected": {"decision": "conforme", "needs_human_review": False, "anomalies": []}},
        # Attendu volontairement faux pour vérifier le comptage des erreurs
        {"id": "B", "description": "nom", "pieces": {"piece_identite": {"nom": "Sy"}},
         "expected": {"decision": "conforme", "needs_human_review": False, "anomalies": []}},
    ]}
    report = evaluate(dataset)
    assert report.n_cases == 2
    assert report.decision_accuracy == 0.5
    assert report.anomaly_precision == 0.0  # 1 faux positif (MISMATCH_NOM), 0 vrai positif
    assert report.false_auto_accept == 0


def test_acceptation_automatique_a_tort_detectee():
    dataset = {"nom": "mini", "base": _BASE, "cases": [
        {"id": "X", "description": "label non conforme mais dossier propre", "pieces": {},
         "expected": {"decision": "incomplet", "needs_human_review": True,
                      "anomalies": ["MISSING_PIECE_IDENTITE"]}},
    ]}
    report = evaluate(dataset)
    assert report.false_auto_accept_ids == ["X"]
    assert report.anomaly_recall == 0.0


def test_jeu_par_defaut_aucune_acceptation_automatique_a_tort(tmp_path, capsys):
    """Garde-fou : aucun dossier non conforme ne doit être accepté sans revue humaine."""
    out = tmp_path / "res.json"
    assert main(["--json", str(out)]) == 0
    assert "Exactitude de la décision" in capsys.readouterr().out
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["n_cases"] == len(json.loads(DEFAULT_CASES.read_text(encoding="utf-8"))["cases"])
    assert data["false_auto_accept"] == 0
