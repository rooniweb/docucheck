"""Persistance des dossiers traités et de la piste d'audit (SQLite, append-only).

La piste d'audit est chaînée par hash (SHA-256) dossier par dossier : chaque événement
contient le hash de l'événement précédent. Toute modification ou suppression a posteriori
d'un événement casse la chaîne, ce que `verify_chain` détecte (tamper-evidence, pas
tamper-proof : un accès en écriture à la base reste à protéger au niveau infrastructure).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from api.models.schemas import (
    AuditEvent,
    DossierDecision,
    DossierReport,
    DossierStatus,
    DossierSummary,
)

GENESIS_HASH = "0" * 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dossiers (
    dossier_id       TEXT PRIMARY KEY,
    status           TEXT NOT NULL,
    decision_auto    TEXT,
    confidence       REAL,
    decision_finale  TEXT,
    reviewer         TEXT,
    candidat_nom     TEXT,
    report_json      TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dossiers_status ON dossiers(status);

CREATE TABLE IF NOT EXISTS audit_events (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    dossier_id  TEXT NOT NULL,
    timestamp   TEXT NOT NULL,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    details     TEXT NOT NULL,
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_dossier ON audit_events(dossier_id, seq);
"""


class DossierNotFound(Exception):
    pass


class InvalidTransition(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _event_hash(prev_hash: str, dossier_id: str, timestamp: str, actor: str,
                action: str, details_json: str) -> str:
    payload = "|".join([prev_hash, dossier_id, timestamp, actor, action, details_json])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class DossierStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ── Dossiers ────────────────────────────────────────────────────────────

    def exists(self, dossier_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM dossiers WHERE dossier_id = ?", (dossier_id,)
            ).fetchone()
        return row is not None

    def create(self, dossier_id: str) -> None:
        """Enregistre la réception d'un dossier (statut RECU jusqu'au rapport)."""
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO dossiers (dossier_id, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (dossier_id, DossierStatus.RECU.value, now, now),
            )
            self._conn.commit()

    def save_report(self, report: DossierReport, status: DossierStatus) -> None:
        now = _now()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE dossiers SET status = ?, decision_auto = ?, confidence = ?, "
                "candidat_nom = ?, report_json = ?, updated_at = ? WHERE dossier_id = ?",
                (status.value, report.decision.value, report.confidence, report.candidat_nom,
                 report.model_dump_json(), now, report.dossier_id),
            )
            if cur.rowcount == 0:
                raise DossierNotFound(report.dossier_id)
            self._conn.commit()

    def set_status(self, dossier_id: str, status: DossierStatus) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE dossiers SET status = ?, updated_at = ? WHERE dossier_id = ?",
                (status.value, _now(), dossier_id),
            )
            self._conn.commit()

    def get_report(self, dossier_id: str) -> DossierReport | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT report_json FROM dossiers WHERE dossier_id = ?", (dossier_id,)
            ).fetchone()
        if row is None or row["report_json"] is None:
            return None
        return DossierReport.model_validate_json(row["report_json"])

    def get_summary(self, dossier_id: str) -> DossierSummary | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM dossiers WHERE dossier_id = ?", (dossier_id,)
            ).fetchone()
        return _row_to_summary(row) if row else None

    def list_dossiers(self, status: DossierStatus | None = None,
                      limit: int = 50, offset: int = 0) -> list[DossierSummary]:
        query = "SELECT * FROM dossiers"
        params: list[Any] = []
        if status is not None:
            query += " WHERE status = ?"
            params.append(status.value)
        # File de revue : les moins confiants d'abord, puis les plus anciens
        query += " ORDER BY confidence IS NULL, confidence ASC, created_at ASC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [_row_to_summary(r) for r in rows]

    def resolve_review(self, dossier_id: str, reviewer: str,
                       decision: DossierDecision) -> DossierSummary:
        """Passe un dossier EN_ATTENTE_REVUE à REVU (transition atomique)."""
        now = _now()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE dossiers SET status = ?, decision_finale = ?, reviewer = ?, updated_at = ? "
                "WHERE dossier_id = ? AND status = ?",
                (DossierStatus.REVU.value, decision.value, reviewer, now, dossier_id,
                 DossierStatus.EN_ATTENTE_REVUE.value),
            )
            self._conn.commit()
            updated = cur.rowcount
        if updated == 0:
            if not self.exists(dossier_id):
                raise DossierNotFound(dossier_id)
            raise InvalidTransition(dossier_id)
        summary = self.get_summary(dossier_id)
        assert summary is not None
        return summary

    # ── Piste d'audit ───────────────────────────────────────────────────────

    def append_event(self, dossier_id: str, actor: str, action: str,
                     details: dict[str, Any] | None = None) -> AuditEvent:
        details_json = json.dumps(details or {}, ensure_ascii=False, sort_keys=True, default=str)
        timestamp = _now()
        with self._lock:
            last = self._conn.execute(
                "SELECT hash FROM audit_events WHERE dossier_id = ? ORDER BY seq DESC LIMIT 1",
                (dossier_id,),
            ).fetchone()
            prev_hash = last["hash"] if last else GENESIS_HASH
            h = _event_hash(prev_hash, dossier_id, timestamp, actor, action, details_json)
            cur = self._conn.execute(
                "INSERT INTO audit_events (dossier_id, timestamp, actor, action, details, "
                "prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (dossier_id, timestamp, actor, action, details_json, prev_hash, h),
            )
            self._conn.commit()
            seq = cur.lastrowid
        return AuditEvent(
            seq=seq, dossier_id=dossier_id, timestamp=datetime.fromisoformat(timestamp),
            actor=actor, action=action, details=json.loads(details_json),
            prev_hash=prev_hash, hash=h,
        )

    def list_events(self, dossier_id: str) -> list[AuditEvent]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_events WHERE dossier_id = ? ORDER BY seq ASC", (dossier_id,)
            ).fetchall()
        return [
            AuditEvent(
                seq=r["seq"], dossier_id=r["dossier_id"],
                timestamp=datetime.fromisoformat(r["timestamp"]), actor=r["actor"],
                action=r["action"], details=json.loads(r["details"]),
                prev_hash=r["prev_hash"], hash=r["hash"],
            )
            for r in rows
        ]

    def verify_chain(self, dossier_id: str) -> bool:
        """Recalcule la chaîne de hash d'un dossier ; False si un événement a été altéré."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_events WHERE dossier_id = ? ORDER BY seq ASC", (dossier_id,)
            ).fetchall()
        prev = GENESIS_HASH
        for r in rows:
            if r["prev_hash"] != prev:
                return False
            expected = _event_hash(prev, r["dossier_id"], r["timestamp"], r["actor"],
                                   r["action"], r["details"])
            if expected != r["hash"]:
                return False
            prev = r["hash"]
        return True


def _row_to_summary(row: sqlite3.Row) -> DossierSummary:
    return DossierSummary(
        dossier_id=row["dossier_id"],
        status=DossierStatus(row["status"]),
        decision_auto=DossierDecision(row["decision_auto"]) if row["decision_auto"] else None,
        confidence=row["confidence"],
        decision_finale=DossierDecision(row["decision_finale"]) if row["decision_finale"] else None,
        reviewer=row["reviewer"],
        candidat_nom=row["candidat_nom"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )
