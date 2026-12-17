"""Moteur de décision : classe le dossier et calcule un score de confiance.

Moteur de règles pondérées, local et déterministe : la décision et le score sont calculés
à partir des signaux booléens de la vérification (complétude, cohérence, erreurs,
avertissements). Aucun modèle ni service externe n'intervient à cette étape.
"""
from api.core.config import settings
from api.models.schemas import (
    DossierDecision,
    DossierDecisionResult,
    VerificationResult,
)

_WEIGHTS: dict[str, float] = {
    "complete": 0.40,
    "consistent": 0.35,
    "no_errors": 0.15,
    "no_warnings": 0.10,
}


def decide(verification: VerificationResult) -> DossierDecisionResult:
    """Produit une décision binaire + score de confiance [0, 1]."""
    errors = [a for a in verification.anomalies if a.severity == "error"]
    warnings = [a for a in verification.anomalies if a.severity == "warning"]

    signals: dict[str, bool] = {
        "complete": verification.is_complete,
        "consistent": verification.is_consistent,
        "no_errors": len(errors) == 0,
        "no_warnings": len(warnings) == 0,
    }

    score = sum(_WEIGHTS[k] for k, v in signals.items() if v)
    score = round(score, 4)

    if score >= settings.confidence_threshold and not errors:
        decision = DossierDecision.CONFORME
    elif not verification.is_complete:
        decision = DossierDecision.INCOMPLET
    else:
        decision = DossierDecision.A_VERIFIER

    # Revue humaine si la confiance est sous le seuil OU si la décision est « à vérifier » :
    # une erreur non bloquante pour le score (ex. année future) ne doit jamais être
    # acceptée sans regard humain.
    needs_human = score < settings.confidence_threshold or decision == DossierDecision.A_VERIFIER

    return DossierDecisionResult(
        decision=decision,
        confidence=score,
        needs_human_review=needs_human,
        score_details={k: float(v) for k, v in signals.items()},
    )
