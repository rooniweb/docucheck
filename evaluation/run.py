"""Harnais d'évaluation de la couche vérification + décision.

Usage :
    python -m evaluation.run                                  # rapport Markdown sur stdout
    python -m evaluation.run --json resultats.json            # + export JSON
    python -m evaluation.run --cases evaluation/cases/x.json

Le harnais construit des extractions simulées à partir d'un fichier de cas, exécute
`verifier.verify` puis `decision.decide`, et compare au résultat attendu. Il est
déterministe et ne requiert ni Docling ni LLM : il mesure la logique métier seule.
L'évaluation bout en bout (PDF → Docling → LLM → décision) est prévue (jalon J2).
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from api.models.schemas import CandidatFields, DocumentExtraction, DocumentType
from api.services.decision import decide
from api.services.verifier import verify

DEFAULT_CASES = Path(__file__).parent / "cases" / "regles_v1.json"
_FILENAMES = {
    DocumentType.FORMULAIRE: "formulaire.pdf",
    DocumentType.IDENTITE: "cni.pdf",
    DocumentType.RELEVE: "releve.pdf",
    DocumentType.DOMICILE: "quittance.pdf",
}
# Les anomalies `info` (ex. CHAMP_NON_LOCALISE) ne sont pas évaluées ici
_SCORED_SEVERITIES = {"error", "warning"}


@dataclass
class CaseResult:
    id: str
    description: str
    expected_decision: str
    predicted_decision: str
    expected_review: bool
    predicted_review: bool
    confidence: float
    expected_anomalies: list[str]
    predicted_anomalies: list[str]
    decision_ok: bool = False
    review_ok: bool = False
    anomalies_ok: bool = False


@dataclass
class EvalReport:
    dataset: str
    n_cases: int
    decision_accuracy: float
    routing_accuracy: float
    anomaly_precision: float
    anomaly_recall: float
    anomaly_f1: float
    exact_match_rate: float
    false_auto_accept: int
    false_auto_accept_ids: list[str]
    cases: list[CaseResult] = field(default_factory=list)


def build_extractions(base: dict[str, dict], pieces: dict[str, Any]) -> list[DocumentExtraction]:
    """Applique les surcharges d'un cas à la base. `null` pour une pièce = pièce absente."""
    extractions: list[DocumentExtraction] = []
    for type_value, base_fields in base.items():
        doc_type = DocumentType(type_value)
        override = pieces.get(type_value, {})
        if override is None:
            continue
        fields = CandidatFields.model_validate({**base_fields, **override})
        extractions.append(DocumentExtraction(
            doc_type=doc_type, filename=_FILENAMES.get(doc_type, f"{type_value}.pdf"),
            fields=fields, raw_response="{}",
        ))
    return extractions


def _safe_div(num: float, den: float) -> float:
    return round(num / den, 4) if den else 0.0


def evaluate(dataset: dict[str, Any]) -> EvalReport:
    results: list[CaseResult] = []
    tp = fp = fn = 0
    false_auto: list[str] = []

    for case in dataset["cases"]:
        extractions = build_extractions(dataset["base"], case.get("pieces", {}))
        verification = verify(extractions)
        result = decide(verification)
        expected = case["expected"]

        predicted_codes = sorted({
            a.code for a in verification.anomalies if a.severity in _SCORED_SEVERITIES
        })
        expected_codes = sorted(set(expected["anomalies"]))
        tp += len(set(predicted_codes) & set(expected_codes))
        fp += len(set(predicted_codes) - set(expected_codes))
        fn += len(set(expected_codes) - set(predicted_codes))

        cr = CaseResult(
            id=case["id"], description=case["description"],
            expected_decision=expected["decision"], predicted_decision=result.decision.value,
            expected_review=expected["needs_human_review"],
            predicted_review=result.needs_human_review,
            confidence=result.confidence,
            expected_anomalies=expected_codes, predicted_anomalies=predicted_codes,
        )
        cr.decision_ok = cr.expected_decision == cr.predicted_decision
        cr.review_ok = cr.expected_review == cr.predicted_review
        cr.anomalies_ok = expected_codes == predicted_codes
        # Risque métier principal : un dossier non conforme accepté sans regard humain
        if (cr.expected_decision != "conforme" and cr.predicted_decision == "conforme"
                and not cr.predicted_review):
            false_auto.append(cr.id)
        results.append(cr)

    n = len(results)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    f1 = _safe_div(2 * precision * recall, precision + recall)
    return EvalReport(
        dataset=dataset.get("nom", "?"),
        n_cases=n,
        decision_accuracy=_safe_div(sum(r.decision_ok for r in results), n),
        routing_accuracy=_safe_div(sum(r.review_ok for r in results), n),
        anomaly_precision=precision,
        anomaly_recall=recall,
        anomaly_f1=f1,
        exact_match_rate=_safe_div(
            sum(r.decision_ok and r.review_ok and r.anomalies_ok for r in results), n
        ),
        false_auto_accept=len(false_auto),
        false_auto_accept_ids=false_auto,
        cases=results,
    )


def to_markdown(report: EvalReport) -> str:
    def ok(flag: bool) -> str:
        return "ok" if flag else "**KO**"

    lines = [
        f"## Évaluation `{report.dataset}` — couche vérification + décision",
        "",
        f"{report.n_cases} cas synthétiques. Extractions simulées : Docling et LLM non évalués.",
        "",
        "| Métrique | Valeur |",
        "|---|---|",
        f"| Exactitude de la décision | {report.decision_accuracy:.2%} |",
        f"| Exactitude du routage (revue humaine) | {report.routing_accuracy:.2%} |",
        f"| Précision anomalies (error+warning) | {report.anomaly_precision:.2%} |",
        f"| Rappel anomalies (error+warning) | {report.anomaly_recall:.2%} |",
        f"| F1 anomalies | {report.anomaly_f1:.2%} |",
        f"| Cas entièrement corrects | {report.exact_match_rate:.2%} |",
        f"| Acceptations automatiques à tort | {report.false_auto_accept} "
        f"{report.false_auto_accept_ids or ''} |",
        "",
        "| Cas | Décision (attendue → obtenue) | Revue | Anomalies obtenues | Conf. |",
        "|---|---|---|---|---|",
    ]
    for c in report.cases:
        lines.append(
            f"| {c.id} | {c.expected_decision} → {c.predicted_decision} {ok(c.decision_ok)} "
            f"| {ok(c.review_ok)} | {', '.join(c.predicted_anomalies) or '—'} "
            f"{ok(c.anomalies_ok)} | {c.confidence:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--json", type=Path, default=None, help="Chemin d'export JSON")
    args = parser.parse_args(argv)

    dataset = json.loads(args.cases.read_text(encoding="utf-8"))
    report = evaluate(dataset)
    sys.stdout.write(to_markdown(report))
    if args.json:
        args.json.write_text(json.dumps(asdict(report), ensure_ascii=False, indent=2),
                             encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
