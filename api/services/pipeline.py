"""Orchestration du pipeline complet pour un dossier."""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from api.core.config import settings
from api.models.schemas import DocumentExtraction, DocumentType, DossierReport, DossierSubmit
from api.services import decision, docling_client, extractor, verifier
from api.services.provenance import locate_evidence

# Callback d'audit : (action, details) -> None. Branché sur le DossierStore par l'API.
AuditRecorder = Callable[[str, dict[str, Any]], None]


class UpstreamError(Exception):
    """Échec d'un service amont (Docling Serve ou passerelle LLM)."""

    def __init__(self, service: str, cause: Exception):
        super().__init__(f"{service}: {type(cause).__name__}")
        self.service = service
        self.cause = cause


def _noop(action: str, details: dict[str, Any]) -> None:
    return None


async def process_dossier(
    payload: DossierSubmit,
    record: AuditRecorder | None = None,
) -> DossierReport:
    record = record or _noop
    start_total = time.perf_counter()

    # 1. Parsing Docling (parallélisable — asyncio.gather si besoin)
    parsed_docs = []
    total_docling_ms = 0.0
    total_pages = 0
    for file_path in payload.files:
        try:
            parsed = await docling_client.parse_document(file_path)
        except (httpx.HTTPError, docling_client.DoclingConversionError) as exc:
            raise UpstreamError("docling", exc) from exc
        parsed_docs.append(parsed)
        total_docling_ms += parsed.parse_latency_ms
        total_pages += max(1, len({e.page for e in parsed.elements}))
        record("pipeline.parsing", {
            "piece": parsed.filename,
            "doc_type": parsed.doc_type.value,
            "elements": len(parsed.elements),
            "latency_ms": round(parsed.parse_latency_ms, 1),
        })

    # 2. Extraction LLM + provenance de chaque champ
    extractions: list[DocumentExtraction] = []
    total_llm_ms = 0.0
    total_cost = 0.0
    total_tokens = 0
    models_used: set[str] = set()

    for parsed in parsed_docs:
        try:
            extraction = await extractor.extract_fields(parsed)
        except httpx.HTTPError as exc:
            raise UpstreamError("llm", exc) from exc
        extraction.evidence = locate_evidence(parsed, extraction.fields)
        extractions.append(extraction)
        total_llm_ms += extraction.extraction_latency_ms
        total_cost += extraction.cost_usd
        total_tokens += extraction.prompt_tokens + extraction.completion_tokens
        if extraction.model_used:
            models_used.add(extraction.model_used)
        record("pipeline.extraction", {
            "piece": extraction.filename,
            "model": extraction.model_used,
            "prompt_tokens": extraction.prompt_tokens,
            "completion_tokens": extraction.completion_tokens,
            "cost_usd": extraction.cost_usd,
            "latency_ms": round(extraction.extraction_latency_ms, 1),
            # Empreinte de la réponse brute : prouve ce que le modèle a renvoyé sans la dupliquer
            "raw_response_sha256": hashlib.sha256(
                extraction.raw_response.encode("utf-8")
            ).hexdigest(),
            "champs_localises": sum(1 for ev in extraction.evidence if ev.found),
            "champs_non_localises": sum(1 for ev in extraction.evidence if not ev.found),
        })

    # 3. Vérification
    verification = verifier.verify(extractions)
    record("pipeline.verification", {
        "is_complete": verification.is_complete,
        "is_consistent": verification.is_consistent,
        "anomalies": [a.code for a in verification.anomalies],
    })

    # 4. Décision pondérée + routage
    result = decision.decide(verification)
    record("pipeline.decision", {
        "decision": result.decision.value,
        "confidence": result.confidence,
        "threshold": settings.confidence_threshold,
        "needs_human_review": result.needs_human_review,
        "score_details": result.score_details,
    })

    total_ms = (time.perf_counter() - start_total) * 1000

    # Nom du candidat pour le rapport (priorité : formulaire > identité > premier doc)
    candidat_nom = _resolve_name(extractions)

    return DossierReport(
        dossier_id=payload.dossier_id,
        candidat_nom=candidat_nom,
        decision=result.decision,
        confidence=result.confidence,
        needs_human_review=result.needs_human_review,
        anomalies=verification.anomalies,
        extractions=extractions,
        verification=verification,
        confidence_threshold=settings.confidence_threshold,
        created_at=datetime.now(UTC),
        total_latency_ms=round(total_ms, 1),
        docling_latency_ms=round(total_docling_ms, 1),
        llm_latency_ms=round(total_llm_ms, 1),
        total_cost_usd=round(total_cost, 8),
        total_tokens=total_tokens,
        models_used=sorted(models_used),
        pages_processed=total_pages,
    )


def _resolve_name(extractions: list[DocumentExtraction]) -> str | None:
    priority = [DocumentType.FORMULAIRE, DocumentType.IDENTITE, DocumentType.RELEVE]
    by_type = {e.doc_type: e for e in extractions}
    for t in priority:
        if t in by_type:
            f = by_type[t].fields
            if f.nom or f.prenom:
                return " ".join(filter(None, [f.prenom, f.nom]))
    return None
