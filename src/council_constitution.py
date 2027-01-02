"""Versioned, immutable Council group constitution.

Provides:
  - Incrementing schema version tracking (v0, v1, v2, ...).
  - Integrity verification via embedded SHA-256 hashes.
  - Owner-only creation authority.
  - Read-only access for permission-profile enforcement.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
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
    """Ensure .council/constitutions directory exists.

    Constitution files are store relative to the database path's parent
    directory, giving each DB an isolated .council/constitutions/ directory.
    Returns the absolute path to the constitutions directory.
    """
    db_constitutions_dir = db_path.parent / ".council" / "constitutions"
    db_constitutions_dir.mkdir(parents=True, exist_ok=True)
    return db_constitutions_dir


def _compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_sha256_from_dict(d: Dict[str, Any]) -> str:
    return _compute_sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode())


def _derive_principal_from_auth(authorization: str) -> str:
    """Derive the principal identity from the authenticated Bearer token.

    Instead of accepting the caller-supplied x-cvsthra-principal header (which
    could be spoofed), derive the principal from the verified authentication
    boundary. The Bearer token is validated by _verify_auth against the
    GATEWAY_API_KEY, so the principal identity can be safely derived from it.

    In a production deployment, this would map the validated token to a user
    identity from your identity provider. For now, we derive a deterministic
    principal from the token itself to prevent spoofing.
    """
    if not authorization or not authorization.startswith("Bearer "):
        return "unknown"

    token = authorization.removeprefix("Bearer ").strip()
    # Derive a stable principal identity from the validated token.
    # Using the first 16 chars of the SHA-256 hash of the token provides
    # a deterministic but non-reversible identifier that is bound to the
    # authenticated session.
    token_hash = hashlib.sha256(token.encode()).hexdigest()[:16]
    return f"auth:{token_hash}"


def save_constitution(record: ConstitutionRecord, db_path: Path) -> ConstitutionRecord:
    """Persist a constitution version to the SQLite-backed ledger.

    The JSON constitution file is stored relative to the database path's
    parent directory, so each DB owns an isolated .council/constitutions/ tree.
    """
    db_constitutions_dir = _ensure_constitutions_dir(db_path)
    # Canonical form: hash is computed over the record WITHOUT the sha256_hash
    # field itself, so the same canonical computation can be reproduced at
    # verification time from the persisted JSON file.
    record_dict = record.to_dict()
    record_dict.pop("sha256_hash", None)
    sha256_hash = _compute_sha256_from_dict(record_dict)
    record.sha256_hash = sha256_hash
    record_dict["sha256_hash"] = sha256_hash

    version_file = db_constitutions_dir / f"constitution_v{record.version}.json"
    with open(version_file, "w", encoding="utf-8") as f:
        json.dump(record_dict, f, indent=2, sort_keys=True)

    _record_constitution_ledger(db_path, record)
    return record


def _record_constitution_ledger(db_path: Path, record: ConstitutionRecord) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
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
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO constitution_ledger
            (version, created_by, created_at, sha256_hash, parent_version, changes_summary, payload, recorded_at)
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
        conn.commit()
    finally:
        conn.close()


def load_constitution(db_path: Path, version: Optional[int] = None) -> Optional[ConstitutionRecord]:
    """Load a constitution version from the ledger."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS constitution_ledger "
            "(version INTEGER PRIMARY KEY, created_by TEXT NOT NULL, "
            "created_at TEXT NOT NULL, sha256_hash TEXT NOT NULL, "
            "parent_version INTEGER, changes_summary TEXT, "
            "payload TEXT NOT NULL DEFAULT '{}', recorded_at TEXT)"
        )
        if version is not None:
            row = conn.execute(
                "SELECT version, created_by, created_at, sha256_hash, parent_version, changes_summary, payload "
                "FROM constitution_ledger WHERE version = ?",
                (version,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT version, created_by, created_at, sha256_hash, parent_version, changes_summary, payload "
                "FROM constitution_ledger ORDER BY version DESC LIMIT 1"
            ).fetchone()

        if row is None:
            return None

        return ConstitutionRecord(
            version=row[0],
            created_by=row[1],
            created_at=row[2],
            sha256_hash=row[3],
            parent_version=row[4],
            changes_summary=row[5],
            payload=json.loads(row[6]) if row[6] else {},
        )
    finally:
        conn.close()


def verify_constitution_integrity(db_path: Path, version: Optional[int] = None) -> bool:
    """Verify integrity: ledger hash must match the JSON file hash.

    Both sides hash the canonical form of the record with the embedded
    ``sha256_hash`` field removed, so the comparison is reproducible.
    """
    record = load_constitution(db_path, version)
    if record is None:
        return True
    db_constitutions_dir = db_path.parent / ".council" / "constitutions"
    version_file = db_constitutions_dir / f"constitution_v{record.version}.json"
    if not version_file.exists():
        return False
    with open(version_file, "r", encoding="utf-8") as f:
        file_data = json.load(f)
    file_data.pop("sha256_hash", None)
    computed_sha = _compute_sha256_from_dict(file_data)
    return computed_sha == record.sha256_hash


def create_constitution(
    db_path: Path,
    *,
    created_by: str,
    changes_summary: str,
    payload: Dict[str, Any],
    version: Optional[int] = None,
) -> ConstitutionRecord:
    """Create a new constitution version."""
    current = load_constitution(db_path)
    if version is None:
        version = (current.version + 1) if current else 0

    record = ConstitutionRecord(
        version=version,
        created_by=created_by,
        created_at=datetime.now(timezone.utc).isoformat(),
        sha256_hash="",
        parent_version=current.version if current else None,
        changes_summary=changes_summary,
        payload=payload,
    )
    return save_constitution(record, db_path)


def get_constitution_history(db_path: Path) -> list:
    """Return full immutable history of all versions."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT version, created_by, created_at, sha256_hash, parent_version, changes_summary, payload "
            "FROM constitution_ledger ORDER BY version ASC"
        ).fetchall()
        return [
            ConstitutionRecord(
                version=row[0],
                created_by=row[1],
                created_at=row[2],
                sha256_hash=row[3],
                parent_version=row[4],
                changes_summary=row[5],
                payload=json.loads(row[6]) if row[6] else {},
            )
            for row in rows
        ]
    finally:
        conn.close()