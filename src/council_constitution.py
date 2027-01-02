"""Versioned, immutable Council group constitution.

Provides:
  - Incrementing schema version tracking (v0, v1, v2, ...).
  - Atomic ledger + JSON file persistence with strict immutability.
  - Integrity verification via canonical SHA-256 hashes.
  - Read-only access for permission-profile enforcement.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = [
    "ConstitutionRecord",
    "load_constitution",
    "save_constitution",
    "verify_constitution_integrity",
    "create_constitution",
    "get_constitution_history",
    "CURRENT_CONSTITUTION_VERSION",
]

CURRENT_CONSTITUTION_VERSION = 0

_LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS constitution_ledger (
    version INTEGER PRIMARY KEY,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sha256_hash TEXT NOT NULL,
    parent_version INTEGER,
    changes_summary TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
)
"""

_SELECT_COLS = (
    "version, created_by, created_at, sha256_hash, parent_version, changes_summary, payload"
)


class ConstitutionRecord:
    """Immutable record representing a Council constitution version."""

    def __init__(
        self,
        version: int,
        created_by: str,
        created_at: str,
        sha256_hash: str,
        parent_version: Optional[int] = None,
        changes_summary: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ):
        self.version = version
        self.created_by = created_by
        self.created_at = created_at
        self.sha256_hash = sha256_hash
        self.parent_version = parent_version
        self.changes_summary = changes_summary
        self.payload = payload or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "sha256_hash": self.sha256_hash,
            "parent_version": self.parent_version,
            "changes_summary": self.changes_summary,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConstitutionRecord":
        return cls(
            version=data["version"],
            created_by=data["created_by"],
            created_at=data["created_at"],
            sha256_hash=data["sha256_hash"],
            parent_version=data.get("parent_version"),
            changes_summary=data.get("changes_summary"),
            payload=data.get("payload", {}),
        )

    def __repr__(self) -> str:
        return f"<ConstitutionRecord v{self.version} by {self.created_by}>"


def _ensure_constitutions_dir(db_path: Path) -> Path:
    """Ensure .council/constitutions directory exists relative to db_path.parent."""
    db_constitutions_dir = db_path.parent / ".council" / "constitutions"
    db_constitutions_dir.mkdir(parents=True, exist_ok=True)
    return db_constitutions_dir


def _compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_sha256_from_dict(d: Dict[str, Any]) -> str:
    canonical = json.dumps(d, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _compute_sha256(canonical)


def _derive_principal_from_auth(authorization: str) -> str:
    """Derive a deterministic principal identifier from a Bearer token."""
    if not authorization or not authorization.startswith("Bearer "):
        return "unknown"
    token = authorization.removeprefix("Bearer ").strip()
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    return f"auth:{token_hash}"


def _atomic_write_json(target: Path, data: Dict[str, Any]) -> None:
    """Atomically write JSON to target via temp file + os.replace in target.parent."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.stem}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _persist_in_tx(
    conn: sqlite3.Connection,
    record: ConstitutionRecord,
    db_constitutions_dir: Path,
) -> ConstitutionRecord:
    """Insert an immutable constitution version inside an active BEGIN IMMEDIATE tx."""
    existing = conn.execute(
        "SELECT 1 FROM constitution_ledger WHERE version = ?",
        (record.version,),
    ).fetchone()
    if existing is not None:
        raise ValueError(f"Constitution version {record.version} already exists and is immutable.")

    record_dict = record.to_dict()
    record_dict.pop("sha256_hash", None)
    sha256_hash = _compute_sha256_from_dict(record_dict)
    record.sha256_hash = sha256_hash
    record_dict["sha256_hash"] = sha256_hash

    version_file = db_constitutions_dir / f"constitution_v{record.version}.json"
    _atomic_write_json(version_file, record_dict)
    try:
        conn.execute(
            f"""
            INSERT INTO constitution_ledger
            ({_SELECT_COLS}, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                record.version,
                record.created_by,
                record.created_at,
                record.sha256_hash,
                record.parent_version,
                record.changes_summary,
                json.dumps(record.payload, sort_keys=True),
            ),
        )
    except Exception:
        version_file.unlink(missing_ok=True)
        raise
    return record


def save_constitution(record: ConstitutionRecord, db_path: Path) -> ConstitutionRecord:
    """Persist an immutable constitution version to the SQLite ledger and JSON store."""
    db_constitutions_dir = _ensure_constitutions_dir(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(_LEDGER_DDL)
            _persist_in_tx(conn, record, db_constitutions_dir)
            conn.commit()
            return record
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def _row_to_record(row: tuple[Any, ...]) -> ConstitutionRecord:
    return ConstitutionRecord(
        version=int(row[0]),
        created_by=str(row[1]),
        created_at=str(row[2]),
        sha256_hash=str(row[3]),
        parent_version=row[4],
        changes_summary=row[5],
        payload=json.loads(row[6]) if row[6] else {},
    )


def load_constitution(db_path: Path, version: Optional[int] = None) -> Optional[ConstitutionRecord]:
    """Load a constitution version from the ledger."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute(_LEDGER_DDL)
        if version is not None:
            row = conn.execute(
                f"SELECT {_SELECT_COLS} FROM constitution_ledger WHERE version = ?",
                (version,),
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT {_SELECT_COLS} FROM constitution_ledger ORDER BY version DESC LIMIT 1"
            ).fetchone()
        return _row_to_record(row) if row is not None else None
    finally:
        conn.close()


def verify_constitution_integrity(db_path: Path, version: Optional[int] = None) -> bool:
    """Verify integrity: ledger record must match the persisted JSON file and canonical hash."""
    record = load_constitution(db_path, version)
    if record is None:
        return True
    db_constitutions_dir = db_path.parent / ".council" / "constitutions"
    version_file = db_constitutions_dir / f"constitution_v{record.version}.json"
    if not version_file.exists():
        return False
    try:
        with open(version_file, "r", encoding="utf-8") as f:
            file_data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(file_data, dict):
        return False
    if file_data.get("sha256_hash") != record.sha256_hash:
        return False
    if (
        file_data.get("version") != record.version
        or file_data.get("created_by") != record.created_by
    ):
        return False
    canonical_data = dict(file_data)
    canonical_data.pop("sha256_hash", None)
    try:
        computed_sha = _compute_sha256_from_dict(canonical_data)
    except (TypeError, ValueError):
        return False
    return computed_sha == record.sha256_hash


def create_constitution(
    db_path: Path,
    *,
    created_by: str,
    changes_summary: str,
    payload: Dict[str, Any],
    version: Optional[int] = None,
) -> ConstitutionRecord:
    """Atomically allocate the next version (or validate explicit version) and persist."""
    db_constitutions_dir = _ensure_constitutions_dir(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(_LEDGER_DDL)
            max_row = conn.execute("SELECT MAX(version) FROM constitution_ledger").fetchone()
            current_max = int(max_row[0]) if max_row and max_row[0] is not None else None
            target_version = (
                version
                if version is not None
                else (current_max + 1 if current_max is not None else 0)
            )
            record = ConstitutionRecord(
                version=target_version,
                created_by=created_by,
                created_at=datetime.now(timezone.utc).isoformat(),
                sha256_hash="",
                parent_version=current_max,
                changes_summary=changes_summary,
                payload=payload,
            )
            _persist_in_tx(conn, record, db_constitutions_dir)
            conn.commit()
            return record
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def get_constitution_history(db_path: Path) -> list[ConstitutionRecord]:
    """Return full immutable history of all versions."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute(_LEDGER_DDL)
        rows = conn.execute(
            f"SELECT {_SELECT_COLS} FROM constitution_ledger ORDER BY version ASC"
        ).fetchall()
        return [_row_to_record(row) for row in rows]
    finally:
        conn.close()
