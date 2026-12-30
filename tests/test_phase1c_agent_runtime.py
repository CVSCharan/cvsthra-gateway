"""Phase 1C Sprint 2 (1C-02): Core Local Agent Runtime & Security Boundary tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import agent_runtime, db, gateway
from src.config import Settings


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    (repo_dir / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def test_state_machine_idempotency_and_concurrent_claims(tmp_path: Path) -> None:
    """Enforce deterministic transitions, idempotency_key dedupe, and single-winner claim."""
    db_path = tmp_path / "runtime.db"
    ws = tmp_path / "ws"
    ws.mkdir()
    policy = agent_runtime.RuntimePolicy(workspace_root=str(ws))

    t1 = agent_runtime.create_task(
        db_path,
        workspace_id="ws-1",
        objective="Implement feature with sk-or-v1-secret1234567890",
        policy=policy,
        idempotency_key="idem-rt-1",
    )
    t2 = agent_runtime.create_task(
        db_path,
        workspace_id="ws-1",
        objective="Duplicate submission",
        policy=policy,
        idempotency_key="idem-rt-1",
    )
    assert t1.id == t2.id
    assert "sk-or-v1-secret1234567890" not in t1.objective
    assert "[REDACTED]" in t1.objective

    # Invalid transition queued -> completed rejected
    with pytest.raises(agent_runtime.InvalidStateTransitionError):
        agent_runtime.transition_task(db_path, t1.id, "completed")

    # Concurrent claim_task_run: exactly one worker wins
    winners: list[str] = []
    failures: list[Exception] = []
    lock = threading.Lock()

    def _claim(worker: str) -> None:
        try:
            run = agent_runtime.claim_task_run(db_path, t1.id, worker_owner=worker)
            with lock:
                winners.append(run.worker_owner or "")
        except agent_runtime.InvalidStateTransitionError as exc:
            with lock:
                failures.append(exc)

    th1 = threading.Thread(target=_claim, args=("w-1",))
    th2 = threading.Thread(target=_claim, args=("w-2",))
    th1.start()
    th2.start()
    th1.join(timeout=5)
    th2.join(timeout=5)
    assert len(winners) == 1
    assert len(failures) == 1


def test_security_boundaries_paths_symlinks_env_redaction_and_approvals(tmp_path: Path) -> None:
    """Block traversal/symlink escapes, strip secrets from env, redact events, gate approvals."""
    ws = tmp_path / "approved_ws"
    ws.mkdir()
    outside = tmp_path / "outside_secret"
    outside.write_text("sensitive", encoding="utf-8")

    # Valid path inside workspace
    inside = agent_runtime.validate_workspace_path(ws, "src/main.py")
    assert str(inside).startswith(str(ws.resolve()))

    # Traversal blocked
    with pytest.raises(agent_runtime.RuntimeSecurityError):
        agent_runtime.validate_workspace_path(ws, "../outside_secret")

    # Symlink escaping workspace blocked
    if hasattr(os, "symlink"):
        escape_link = ws / "escape"
        escape_link.symlink_to(outside)
        with pytest.raises(agent_runtime.RuntimeSecurityError):
            agent_runtime.validate_workspace_path(ws, "escape")

    # Subprocess env strips credentials
    dirty_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp",
        "OPENROUTER_API_KEY": "sk-or-v1-secret",
        "GATEWAY_API_KEY": "cvsthra_gw_secret",
        "CVSTHRA_DEV_TOKEN": "cvsthra_dev_abc",
        "GITHUB_TOKEN": "dummy",
        "SAFE_VAR": "ok",
    }
    clean_env = agent_runtime.build_sanitized_subprocess_env(dirty_env)
    assert clean_env["PATH"] == "/usr/bin:/bin"
    assert clean_env["SAFE_VAR"] == "ok"
    for secret_key in (
        "OPENROUTER_API_KEY",
        "GATEWAY_API_KEY",
        "CVSTHRA_DEV_TOKEN",
        "GITHUB_TOKEN",
    ):
        assert secret_key not in clean_env

    # Approval gate fail-closed
    db_path = tmp_path / "appr.db"
    policy = agent_runtime.RuntimePolicy(workspace_root=str(ws), max_events=20)
    task = agent_runtime.create_task(db_path, workspace_id="w", objective="Edit", policy=policy)
    with pytest.raises(agent_runtime.RuntimeSecurityError):
        agent_runtime.require_approved_action(db_path, task.id, "workspace_write")

    apr = agent_runtime.request_approval(
        db_path,
        task_id=task.id,
        run_id=None,
        action_type="workspace_write",
        action_summary="Write with Bearer secret_token_123456",
        requested_by="agent-1",
    )
    assert "secret_token_123456" not in apr.action_summary
    decided = agent_runtime.decide_approval(
        db_path, apr.id, decision="approved", decided_by="owner"
    )
    assert decided.status == "approved"
    agent_runtime.require_approved_action(db_path, task.id, "workspace_write")

    # Bounded event retention
    with db.get_connection(db_path) as conn:
        for idx in range(30):
            agent_runtime._append_event_in_tx(
                conn,
                task_id=task.id,
                run_id=None,
                event_type="step",
                payload={"idx": idx, "api_key": "sk-or-v1-shouldnotleak"},
                max_events=20,
            )
        conn.commit()
    events = agent_runtime.list_task_events(db_path, task.id, limit=100)
    assert len(events) == 20
    assert all("sk-or-v1-shouldnotleak" not in json.dumps(e.payload) for e in events)


def test_worktree_checkpoint_cancellation_pid_reuse_and_orphan_recovery(tmp_path: Path) -> None:
    """Verify worktree+checkpoint, PID-reuse-safe cancellation, and boot orphan recovery."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    db_path = tmp_path / "wt.db"
    policy = agent_runtime.RuntimePolicy(workspace_root=str(repo))

    task = agent_runtime.create_task(
        db_path, workspace_id="repo", objective="Worktree task", policy=policy
    )
    run = agent_runtime.claim_task_run(
        db_path, task.id, worker_owner="w-1", lease_seconds=60.0, now=100.0
    )
    prepared = agent_runtime.prepare_run_workspace(db_path, run.id)
    assert prepared.status == "running"
    assert prepared.worktree_path is not None and Path(prepared.worktree_path).exists()
    assert prepared.checkpoint_ref is not None

    # Simulate PID attached; reused PID (pid_verifier=False) must NOT be signaled on cancel
    with db.get_connection(db_path) as conn:
        conn.execute(
            "UPDATE agent_runs SET pid = 99999, process_started_at = 100.0 WHERE id = ?",
            (run.id,),
        )
        conn.commit()

    killed: list[tuple[int, int]] = []
    cancelled = agent_runtime.cancel_task_and_runs(
        db_path,
        task.id,
        pid_verifier=lambda _pid, _ts: False,
        killer=lambda pid, sig: killed.append((pid, sig)),
    )
    assert cancelled.status == "cancelled"
    assert killed == []

    # Verified owned PID IS signaled with SIGTERM
    task2 = agent_runtime.create_task(
        db_path, workspace_id="repo", objective="Killable task", policy=policy
    )
    run2 = agent_runtime.claim_task_run(
        db_path, task2.id, worker_owner="w-2", lease_seconds=60.0, now=100.0
    )
    with db.get_connection(db_path) as conn:
        conn.execute(
            "UPDATE agent_runs SET status = 'running', pid = 88888, process_started_at = 100.0 "
            "WHERE id = ?",
            (run2.id,),
        )
        conn.execute("UPDATE agent_tasks SET status = 'running' WHERE id = ?", (task2.id,))
        conn.commit()

    agent_runtime.cancel_task_and_runs(
        db_path,
        task2.id,
        pid_verifier=lambda _pid, _ts: True,
        killer=lambda pid, sig: killed.append((pid, sig)),
    )
    assert killed == [(88888, signal.SIGTERM)]

    # Orphan recovery on boot (expired lease)
    task3 = agent_runtime.create_task(
        db_path, workspace_id="repo", objective="Orphan task", policy=policy
    )
    agent_runtime.claim_task_run(
        db_path, task3.id, worker_owner="w-3", lease_seconds=10.0, now=100.0
    )
    recovered = agent_runtime.recover_orphaned_runs(db_path, now=200.0)
    assert task3.id in recovered
    t3_after = agent_runtime.get_task(db_path, task3.id)
    assert t3_after is not None and t3_after.status == "interrupted"


def test_runtime_legacy_migration_and_authenticated_gateway_api(tmp_path: Path) -> None:
    """v0/v3 DBs migrate cleanly to Schema v5 and /api/runtime/* endpoints enforce auth."""
    db_path = tmp_path / "legacy-v3.db"
    with db.get_connection(db_path) as conn:
        db._apply_v1_schema(conn)
        db._apply_v2_schema(conn)
        db._apply_v3_schema(conn)
        conn.execute("PRAGMA user_version = 3")
        conn.commit()

    db.init_db(db_path)
    assert db.get_schema_version(db_path) == db.CURRENT_SCHEMA_VERSION == 5

    ws = tmp_path / "api_ws"
    ws.mkdir()
    cfg = Settings(db_path=db_path, gateway_api_key="rt-secret-key")
    orig_settings = gateway.settings
    gateway.settings = cfg
    try:
        client = TestClient(gateway.app)
        assert client.get("/api/runtime/tasks").status_code == 401
        assert client.post("/api/runtime/tasks", json={"objective": "x"}).status_code == 401

        headers = {"Authorization": "Bearer rt-secret-key"}
        created = client.post(
            "/api/runtime/tasks",
            headers=headers,
            json={"objective": "Run runtime task", "workspace_root": str(ws)},
        )
        assert created.status_code == 200
        tid = created.json()["id"]

        listed = client.get("/api/runtime/tasks", headers=headers)
        assert listed.status_code == 200 and len(listed.json()["tasks"]) == 1

        ev = client.get(f"/api/runtime/tasks/{tid}/events", headers=headers)
        assert ev.status_code == 200 and len(ev.json()["events"]) >= 1

        cancelled = client.post(f"/api/runtime/tasks/{tid}/cancel", headers=headers, json={})
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
    finally:
        gateway.settings = orig_settings
