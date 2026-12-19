"""Atomic budget reservation tests: concurrent admission respects the hard cap."""

from __future__ import annotations

import threading
from pathlib import Path

from src import db


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "gateway.db"
    db.init_db(path)
    return path


def test_reserve_blocks_when_spend_plus_amount_exceeds_cap(tmp_path: Path) -> None:
    path = _db(tmp_path)
    db.record_request(path, role="router/coding", model="m", cost_usd=9.5)
    rid = db.reserve_budget(path, amount_usd=0.6, soft_alert_usd=10.0, hard_cap_usd=10.0)
    assert rid is None
    ok = db.reserve_budget(path, amount_usd=0.4, soft_alert_usd=10.0, hard_cap_usd=10.0)
    assert ok is not None


def test_concurrent_reservations_never_exceed_cap(tmp_path: Path) -> None:
    path = _db(tmp_path)
    cap = 10.0
    per_request = 1.0
    winners: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(25)

    def worker() -> None:
        barrier.wait()
        rid = db.reserve_budget(path, amount_usd=per_request, soft_alert_usd=8.0, hard_cap_usd=cap)
        if rid is not None:
            with lock:
                winners.append(rid)

    threads = [threading.Thread(target=worker) for _ in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 25 threads race for a $10 cap at $1 each: exactly 10 may be admitted.
    assert len(winners) == 10
    with db.get_connection(path) as conn:
        total = conn.execute("SELECT SUM(reserved_usd) FROM budget_reservations").fetchone()[0]
    assert total == 10.0


def test_release_frees_capacity(tmp_path: Path) -> None:
    path = _db(tmp_path)
    rid = db.reserve_budget(path, amount_usd=10.0, soft_alert_usd=8.0, hard_cap_usd=10.0)
    assert rid is not None
    assert db.reserve_budget(path, amount_usd=1.0, soft_alert_usd=8.0, hard_cap_usd=10.0) is None
    db.release_budget_reservation(path, rid)
    after_release = db.reserve_budget(path, amount_usd=1.0, soft_alert_usd=8.0, hard_cap_usd=10.0)
    assert after_release is not None


def test_prune_removes_only_stale_reservations(tmp_path: Path) -> None:
    path = _db(tmp_path)
    fresh = db.reserve_budget(path, amount_usd=1.0, soft_alert_usd=8.0, hard_cap_usd=10.0)
    with db.get_connection(path) as conn:
        conn.execute(
            "INSERT INTO budget_reservations (id, month, reserved_usd, created_at) "
            "VALUES ('old', ?, 2.0, '2000-01-01T00:00:00+00:00')",
            (db.current_utc_month(),),
        )
    removed = db.prune_stale_budget_reservations(path)
    assert removed == 1
    with db.get_connection(path) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM budget_reservations").fetchall()]
    assert ids == [fresh]


def test_prune_tolerates_uninitialized_database(tmp_path: Path) -> None:
    assert db.prune_stale_budget_reservations(tmp_path / "empty.db") == 0
