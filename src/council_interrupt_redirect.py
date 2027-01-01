"""Human interrupt and redirect execution controls.

Provides:
  - Interrupt status tracking: distinguishes requested interruption from confirmed termination.
  - Redirect governance: controlled handoff to alternative agents/models.
  - Execution boundary enforcement with interrupt fencing.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, NamedTuple, Literal

import sqlite3

__all__ = [
    "InterruptStatus",
    "InterruptRequest",
    "InterruptRecord",
    "RedirectRecord",
    "confirm_interrupt",
    "is_interrupt_confirmed",
    "is_interrupt_requested",
    "record_redirect",
    "can_redirect",
]

InterruptStatus = Literal["requested", "confirmed", "denied", "expired"]


class InterruptRequest(NamedTuple):
    request_id: str
    requested_by: str
    requested_at: str
    reason: str
    confirmed: bool = False


class InterruptRecord:
    def __init__(
        self,
        request_id: str,
        task_id: str,
        run_id: str,
        status: str,
        requested_by: str,
        requested_at: str,
        confirmed_at: Optional[str],
        reason: str,
    ):
        self.request_id = request_id
        self.task_id = task_id
        self.run_id = run_id
        self.status = status
        self.requested_by = requested_by
        self.requested_at = requested_at
        self.confirmed_at = confirmed_at
        self.reason = reason


class RedirectRecord:
    def __init__(
        self,
        redirect_id: str,
        from_task_id: str,
        to_agent_id: str,
        to_model: str,
        reason: str,
        approved_by: str,
        approved_at: str,
    ):
        self.redirect_id = redirect_id
        self.from_task_id = from_task_id
        self.to_agent_id = to_agent_id
        self.to_model = to_model
        self.reason = reason
        self.approved_by = approved_by
        self.approved_at = approved_at


def _init_interrupt_redirect_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS interrupt_records (
            request_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            status TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            confirmed_at TEXT,
            reason TEXT NOT NULL
        )
    """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS redirect_records (
            redirect_id TEXT PRIMARY KEY,
            from_task_id TEXT NOT NULL,
            to_agent_id TEXT NOT NULL,
            to_model TEXT NOT NULL,
            reason TEXT NOT NULL,
            approved_by TEXT NOT NULL,
            approved_at TEXT NOT NULL
        )
    """
    )


def record_interrupt_request(
    db_path: Path,
    *,
    request_id: str,
    task_id: str,
    run_id: str,
    requested_by: str,
    reason: str,
) -> InterruptRequest:
    status = "requested"
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(str(db_path))
    try:
        _init_interrupt_redirect_tables(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO interrupt_records
            (request_id, task_id, run_id, status, requested_by, requested_at, confirmed_at, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (request_id, task_id, run_id, status, requested_by, now, None, reason),
        )
        conn.commit()
    finally:
        conn.close()
    return InterruptRequest(request_id=request_id, requested_by=requested_by, requested_at=now, reason=reason, confirmed=False)


def confirm_interrupt(db_path: Path, *, request_id: str, confirmed_by: str) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(str(db_path))
    try:
        _init_interrupt_redirect_tables(conn)
        cursor = conn.execute(
            "UPDATE interrupt_records SET status = 'confirmed', confirmed_at = ? WHERE request_id = ?",
            (now, request_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def is_interrupt_confirmed(db_path: Path, request_id: str) -> bool:
    conn = sqlite3.connect(str(db_path))
    try:
        _init_interrupt_redirect_tables(conn)
        row = conn.execute("SELECT status FROM interrupt_records WHERE request_id = ?", (request_id,)).fetchone()
        if row is None:
            return False
        return row[0] == "confirmed"
    finally:
        conn.close()


def is_interrupt_requested(db_path: Path, request_id: str) -> bool:
    conn = sqlite3.connect(str(db_path))
    try:
        _init_interrupt_redirect_tables(conn)
        row = conn.execute("SELECT status FROM interrupt_records WHERE request_id = ?", (request_id,)).fetchone()
        if row is None:
            return False
        return row[0] in ("requested", "confirmed")
    finally:
        conn.close()


def record_redirect(
    db_path: Path,
    *,
    redirect_id: str,
    from_task_id: str,
    to_agent_id: str,
    to_model: str,
    reason: str,
    approved_by: str,
) -> RedirectRecord:
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(str(db_path))
    try:
        _init_interrupt_redirect_tables(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO redirect_records
            (redirect_id, from_task_id, to_agent_id, to_model, reason, approved_by, approved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (redirect_id, from_task_id, to_agent_id, to_model, reason, approved_by, now),
        )
        conn.commit()
    finally:
        conn.close()
    return RedirectRecord(
        redirect_id=redirect_id,
        from_task_id=from_task_id,
        to_agent_id=to_agent_id,
        to_model=to_model,
        reason=reason,
        approved_by=approved_by,
        approved_at=now,
    )


def can_redirect(
    db_path: Path,
    *,
    agent_id: str,
    to_agent_id: str,
    allowed_providers: Optional[List[str]] = None,
) -> bool:
    from .council_permissions import load_permission_profile, is_provider_allowed, effective_permissions

    profile = load_permission_profile(db_path, agent_id)
    if profile is None:
        return False
    if allowed_providers:
        effective = effective_permissions(db_path, agent_id)
        for provider in allowed_providers:
            if not is_provider_allowed(effective, provider):
                return False
    return True
