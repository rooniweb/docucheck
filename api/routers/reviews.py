"""File de validation humaine (human-in-the-loop) des dossiers sous le seuil de confiance."""
from fastapi import APIRouter, Depends, HTTPException, Query

from api.deps import get_store
from api.models.schemas import DossierStatus, DossierSummary, ReviewDecisionRequest
from api.services.store import DossierNotFound, DossierStore, InvalidTransition

router = APIRouter(prefix="/reviews", tags=["revue humaine"])


@router.get("", response_model=list[DossierSummary])
async def list_pending_reviews(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    store: DossierStore = Depends(get_store),
):
    """Dossiers en attente de revue, les moins confiants en premier."""
    return store.list_dossiers(status=DossierStatus.EN_ATTENTE_REVUE, limit=limit, offset=offset)


@router.post("/{dossier_id}/decision", response_model=DossierSummary)
async def submit_review_decision(
    dossier_id: str,
    body: ReviewDecisionRequest,
    store: DossierStore = Depends(get_store),
):
    """Enregistre la décision finale d'un valideur.

    Un commentaire est obligatoire lorsque le valideur contredit la décision automatique,
    afin que chaque dérogation soit justifiée dans la piste d'audit.
    """
    summary = store.get_summary(dossier_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Dossier inconnu")
    if summary.status != DossierStatus.EN_ATTENTE_REVUE:
        raise HTTPException(status_code=409,
                            detail=f"Dossier non révisable (statut : {summary.status.value})")

    override = body.decision != summary.decision_auto
    if override and not (body.comment and body.comment.strip()):
        raise HTTPException(
            status_code=422,
            detail="Commentaire obligatoire quand la décision diffère de la décision automatique",
        )

    try:
        updated = store.resolve_review(dossier_id, body.reviewer, body.decision)
    except DossierNotFound as exc:
        raise HTTPException(status_code=404, detail="Dossier inconnu") from exc
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail="Dossier déjà révisé") from exc

    store.append_event(dossier_id, f"reviewer:{body.reviewer}", "revue.decision", {
        "decision_auto": summary.decision_auto.value if summary.decision_auto else None,
        "decision_finale": body.decision.value,
        "confidence": summary.confidence,
        "derogation": override,
        "commentaire": body.comment,
    })
    return updated
