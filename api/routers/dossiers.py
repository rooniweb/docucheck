import hashlib
import logging
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel

from api.core.config import settings
from api.deps import get_store
from api.models.schemas import (
    AuditTrail,
    DossierReport,
    DossierStatus,
    DossierSubmit,
    DossierSummary,
)
from api.services.pipeline import UpstreamError, process_dossier
from api.services.store import DossierStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dossiers", tags=["dossiers"])

DOSSIER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]")
SYSTEM_ACTOR = "system:pipeline"


class DossierDetail(BaseModel):
    summary: DossierSummary
    report: DossierReport | None = None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_filename(name: str | None, index: int) -> str:
    base = Path(name or "").name  # retire tout composant de chemin (../, /etc/...)
    base = _SAFE_CHARS.sub("_", base).lstrip(".")
    return base or f"piece_{index}.pdf"


async def _run_pipeline(payload: DossierSubmit, store: DossierStore, source: str) -> DossierReport:
    dossier_id = payload.dossier_id
    store.create(dossier_id)
    store.append_event(dossier_id, SYSTEM_ACTOR, "dossier.recu", {
        "source": source,
        "pieces": [
            {"fichier": Path(p).name, "sha256": _sha256_file(Path(p))} for p in payload.files
        ],
    })

    def record(action: str, details: dict) -> None:
        store.append_event(dossier_id, SYSTEM_ACTOR, action, details)

    try:
        report = await process_dossier(payload, record=record)
    except UpstreamError as exc:
        store.set_status(dossier_id, DossierStatus.ERREUR)
        store.append_event(dossier_id, SYSTEM_ACTOR, "pipeline.erreur",
                           {"service": exc.service, "type": type(exc.cause).__name__})
        logger.warning("Service amont indisponible pour %s: %s", dossier_id, exc)
        raise HTTPException(
            status_code=502, detail=f"Service amont indisponible : {exc.service}"
        ) from exc
    except Exception as exc:
        store.set_status(dossier_id, DossierStatus.ERREUR)
        store.append_event(dossier_id, SYSTEM_ACTOR, "pipeline.erreur",
                           {"service": "interne", "type": type(exc).__name__})
        logger.exception("Erreur interne sur le dossier %s", dossier_id)
        raise HTTPException(status_code=500, detail="Erreur interne du pipeline") from exc

    if report.needs_human_review:
        status = DossierStatus.EN_ATTENTE_REVUE
        action = "revue.mise_en_file"
    else:
        status = DossierStatus.TRAITE_AUTO
        action = "decision.automatique"
    store.save_report(report, status)
    store.append_event(dossier_id, SYSTEM_ACTOR, action, {
        "decision": report.decision.value,
        "confidence": report.confidence,
        "threshold": report.confidence_threshold,
    })
    return report


def _ensure_new(store: DossierStore, dossier_id: str) -> None:
    if store.exists(dossier_id):
        raise HTTPException(status_code=409, detail=f"Le dossier {dossier_id} existe déjà")


@router.post("/submit", response_model=DossierReport)
async def submit_dossier(payload: DossierSubmit, store: DossierStore = Depends(get_store)):
    """Traite un dossier dont les fichiers sont déjà présents sous le répertoire de données."""
    data_root = Path(settings.data_dir).resolve()
    for f in payload.files:
        resolved = Path(f).resolve()
        if not resolved.is_relative_to(data_root):
            raise HTTPException(status_code=400,
                                detail="Les fichiers doivent se trouver sous le répertoire de données")
        if not resolved.is_file():
            raise HTTPException(status_code=400, detail=f"Fichier introuvable : {Path(f).name}")
    if not payload.files:
        raise HTTPException(status_code=400, detail="Aucun fichier fourni")
    _ensure_new(store, payload.dossier_id)
    return await _run_pipeline(payload, store, source="submit")


@router.post("/upload", response_model=DossierReport)
async def upload_dossier(
    files: list[UploadFile] = File(...),
    dossier_id: str | None = Form(default=None),
    store: DossierStore = Depends(get_store),
):
    """Reçoit les fichiers PDF par multipart/form-data, les sauvegarde, puis traite le dossier."""
    dossier_id = dossier_id or uuid.uuid4().hex
    if not DOSSIER_ID_PATTERN.match(dossier_id):
        raise HTTPException(status_code=422,
                            detail="dossier_id invalide (attendu : [A-Za-z0-9_-], 64 car. max)")
    if not 1 <= len(files) <= settings.max_files_per_dossier:
        raise HTTPException(
            status_code=422,
            detail=f"Nombre de fichiers attendu : 1 à {settings.max_files_per_dossier}",
        )
    _ensure_new(store, dossier_id)

    max_bytes = settings.max_upload_mb * 1024 * 1024
    contents: list[tuple[str, bytes]] = []
    used: set[str] = set()
    for i, upload in enumerate(files):
        data = await upload.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(status_code=413,
                                detail=f"Fichier trop volumineux (max {settings.max_upload_mb} Mo)")
        if not data.startswith(b"%PDF-"):
            raise HTTPException(status_code=415, detail="Seuls les fichiers PDF sont acceptés")
        name = _safe_filename(upload.filename, i)
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        if name in used:
            name = f"{i}_{name}"
        used.add(name)
        contents.append((name, data))

    dossier_dir = Path(settings.data_dir) / "uploads" / dossier_id
    dossier_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: list[str] = []
    for name, data in contents:
        dest = dossier_dir / name
        dest.write_bytes(data)
        saved_paths.append(str(dest))

    payload = DossierSubmit(dossier_id=dossier_id, files=saved_paths)
    return await _run_pipeline(payload, store, source="upload")


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("", response_model=list[DossierSummary])
async def list_dossiers(
    status: DossierStatus | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    store: DossierStore = Depends(get_store),
):
    """Liste les dossiers (filtrable par statut)."""
    return store.list_dossiers(status=status, limit=limit, offset=offset)


@router.get("/{dossier_id}", response_model=DossierDetail)
async def get_dossier(dossier_id: str, store: DossierStore = Depends(get_store)):
    summary = store.get_summary(dossier_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Dossier inconnu")
    return DossierDetail(summary=summary, report=store.get_report(dossier_id))


@router.get("/{dossier_id}/audit", response_model=AuditTrail)
async def get_audit_trail(dossier_id: str, store: DossierStore = Depends(get_store)):
    """Piste d'audit complète d'un dossier + vérification d'intégrité de la chaîne."""
    if not store.exists(dossier_id):
        raise HTTPException(status_code=404, detail="Dossier inconnu")
    return AuditTrail(
        dossier_id=dossier_id,
        chain_valid=store.verify_chain(dossier_id),
        events=store.list_events(dossier_id),
    )
