"""Phase 1B.3 S3 tests: Durable SQLite outbox, privacy, retries, conflicts & crash recovery."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest

from src.cloud_link import CloudLinkMetadata, _metadata_path, _vault_account
from src.sync_outbox import (
    DurableSyncOutbox,
    OutboxCapacityError,
    SyncPrivacyViolationError,
)


class _TestVault:
    backend_name = "test_memory"

    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    def set_secret(self, account: str, secret: str) -> None:
        self._store[account] = secret

    def get_secret(self, account: str) -> str | None:
        return self._store.get(account)

    def delete_secret(self, account: str) -> bool:
        return self._store.pop(account, None) is not None


def _setup_linked_gateway(tmp_path: Path) -> tuple[Path, _TestVault, str]:
    data_dir = tmp_path / "gw"
    data_dir.mkdir(parents=True, exist_ok=True)
    install_id = str(uuid.uuid4())
    vault = _TestVault()
    token = "cvsthra_dev_test_token_123456"
    vault.set_secret(_vault_account(install_id), token)
    meta = CloudLinkMetadata(
        cloud_url="https://cloud.example.test",
        cloud_device_id=str(uuid.uuid4()),
        installation_id=install_id,
        token_prefix=token[:16],
        scopes=["device:sync:read", "device:sync:write"],
        expires_at="2027-01-01T00:00:00Z",
        linked_at="2026-12-29T00:00:00Z",
        reauthorization_required=False,
    )
    _metadata_path(data_dir).write_text(json.dumps(meta.__dict__), encoding="utf-8")
    return data_dir, vault, token


def test_privacy_allowlist_rejects_secrets_before_enqueue(tmp_path: Path) -> None:
    outbox = DurableSyncOutbox(tmp_path / "outbox.db")
    with pytest.raises(SyncPrivacyViolationError):
        outbox.enqueue(
            resource_type="routing_profile",
            resource_id="default",
            operation="PUT",
            raw_domain_input={
                "id": "default",
                "policy_mode": "free_first",
                "paid_fallback_permitted": False,
                "strict_budget": True,
                "api_key": "sk-or-v1-leaked",
            },
        )
    with pytest.raises(SyncPrivacyViolationError):
        outbox.enqueue(
            resource_type="project",
            resource_id="p1",
            operation="PUT",
            raw_domain_input={"id": "p1", "name": "Demo", "unexpected": "meta"},
        )
    assert outbox.list_items() == []


def test_outbox_capacity_and_crash_recovery(tmp_path: Path) -> None:
    outbox = DurableSyncOutbox(tmp_path / "outbox.db", max_pending_items=2)
    item1 = outbox.enqueue(
        resource_type="project",
        resource_id="p1",
        operation="PUT",
        raw_domain_input={"id": "p1", "name": "Alpha"},
    )
    outbox.enqueue(
        resource_type="project",
        resource_id="p2",
        operation="PUT",
        raw_domain_input={"id": "p2", "name": "Beta"},
    )
    with pytest.raises(OutboxCapacityError):
        outbox.enqueue(
            resource_type="project",
            resource_id="p3",
            operation="PUT",
            raw_domain_input={"id": "p3", "name": "Gamma"},
        )

    # Simulate crash while item1 is inflight, then restart recovery
    claimed = outbox._claim_next_due(now=item1.next_attempt_at + 1.0)
    assert claimed is not None and claimed.status == "inflight"
    recovered = outbox.recover_inflight()
    assert recovered == 1
    pending_items = outbox.list_items(status="pending")
    assert pending_items[0].id == item1.id


def test_flush_delivery_per_resource_ordering_and_if_match(tmp_path: Path) -> None:
    data_dir, vault, _ = _setup_linked_gateway(tmp_path)
    outbox = DurableSyncOutbox(data_dir / "outbox.db")

    outbox.enqueue(
        resource_type="routing_profile",
        resource_id="default",
        operation="PUT",
        raw_domain_input={
            "id": "default",
            "policy_mode": "free_first",
            "paid_fallback_permitted": False,
            "strict_budget": True,
        },
        idempotency_key="idem-put-1",
    )
    outbox.enqueue(
        resource_type="routing_profile",
        resource_id="default",
        operation="DELETE",
        idempotency_key="idem-del-2",
    )

    seen_calls: list[tuple[str, str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_calls.append(
            (
                request.method,
                request.headers.get("if-match"),
                request.headers.get("idempotency-key"),
            )
        )
        if request.method == "PUT":
            return httpx.Response(201, json={"revision": 1, "deleted_at": None})
        return httpx.Response(200, json={"revision": 2, "deleted_at": "2026-12-29T00:00:00Z"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = outbox.flush_once(data_dir=data_dir, vault=vault, client=client)
    assert res == {"delivered": 2, "retried": 0, "conflicts": 0, "reauth": 0, "failed": 0}
    assert seen_calls == [
        ("PUT", None, "idem-put-1"),
        ("DELETE", '"1"', "idem-del-2"),
    ]
    assert outbox.get_resource_revision("routing_profile", "default") == 2


def test_flush_retry_backoff_conflict_and_401_reauth(tmp_path: Path) -> None:
    data_dir, vault, _ = _setup_linked_gateway(tmp_path)
    outbox = DurableSyncOutbox(
        data_dir / "outbox.db",
        max_attempts=2,
        base_backoff_s=0.1,
    )

    outbox.enqueue(
        resource_type="project",
        resource_id="p-retry",
        operation="PUT",
        raw_domain_input={"id": "p-retry", "name": "Retry"},
    )
    outbox.enqueue(
        resource_type="project",
        resource_id="p-conflict",
        operation="PUT",
        raw_domain_input={"id": "p-conflict", "name": "Conflict"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/p-retry"):
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(412, json={"error": "precondition failed"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res1 = outbox.flush_once(data_dir=data_dir, vault=vault, client=client)
    assert res1 == {"delivered": 0, "retried": 1, "conflicts": 1, "reauth": 0, "failed": 0}

    # Second attempt hits max_attempts=2 -> terminal_failed
    res2 = outbox.flush_once(data_dir=data_dir, vault=vault, client=client, now=9999999999.0)
    assert res2["retried"] == 1
    assert len(outbox.list_items(status="terminal_failed")) == 1
    assert len(outbox.list_items(status="conflict")) == 1

    # 401 marks reauth_required and updates cloud_link.json
    outbox.enqueue(
        resource_type="project",
        resource_id="p-401",
        operation="PUT",
        raw_domain_input={"id": "p-401", "name": "Reauth"},
    )
    client_401 = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(401, json={"error": "revoked"}))
    )
    res3 = outbox.flush_once(data_dir=data_dir, vault=vault, client=client_401)
    assert res3["reauth"] == 1
    assert len(outbox.list_items(status="reauth_required")) == 1
    meta = json.loads(_metadata_path(data_dir).read_text(encoding="utf-8"))
    assert meta["reauthorization_required"] is True
