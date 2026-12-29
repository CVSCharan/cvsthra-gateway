"""Phase 1B.3 S4: Live Gateway-to-Cloud PostgreSQL 17 Sync Integration & Recovery E2E."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from src.cloud_link import (
    complete_pairing,
    load_cloud_link_metadata,
    start_pairing,
    unlink_cloud_device,
)
from src.credential_vault import RestrictedFileVault
from src.sync_outbox import (
    DurableSyncOutbox,
    OutboxCapacityError,
    SyncPrivacyViolationError,
)

_CLOUD_REPO = Path(
    os.getenv("CVSTHRA_CLOUD_DIR") or (Path(__file__).resolve().parents[2] / "cvsthra-cloud")
)
_HAS_CLOUD_SIBLING = (_CLOUD_REPO / "src" / "api" / "app.ts").exists() and shutil.which("bun")
_HAS_PG_BINS = all(
    Path(f"/opt/homebrew/bin/{b}").exists() or shutil.which(b) for b in ("initdb", "pg_ctl", "psql")
)
_REQUIRE_PG_E2E = os.getenv("CVSTHRA_REQUIRE_PG_E2E") == "1"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_s4_live_gateway_to_cloud_postgres_sync_e2e(tmp_path: Path) -> None:
    """Full-stack S4 E2E: Gateway DurableSyncOutbox -> Cloud Hono -> PostgresSyncStore -> PG17."""
    if not (_HAS_CLOUD_SIBLING and _HAS_PG_BINS):
        msg = "Requires sibling cvsthra-cloud (or CVSTHRA_CLOUD_DIR), bun, and PostgreSQL binaries"
        if _REQUIRE_PG_E2E:
            pytest.fail(f"CVSTHRA_REQUIRE_PG_E2E=1 set but prerequisites missing: {msg}")
        pytest.skip(msg)

    pg_tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="cvsthra-s4-pg-")
    pg_dir = Path(pg_tmp.name) / "pgdata"
    sock_dir = Path(pg_tmp.name)
    pg_port = _free_port()
    http_port = _free_port()
    base_url = f"http://127.0.0.1:{http_port}"

    initdb = shutil.which("initdb") or "/opt/homebrew/bin/initdb"
    pg_ctl = shutil.which("pg_ctl") or "/opt/homebrew/bin/pg_ctl"

    subprocess.run(
        [initdb, "-D", str(pg_dir), "-A", "trust", "-U", "postgres", "--encoding=UTF8"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            pg_ctl,
            "-D",
            str(pg_dir),
            "-l",
            str(sock_dir / "pg.log"),
            "-o",
            f"-k {sock_dir} -p {pg_port}",
            "start",
        ],
        check=True,
        capture_output=True,
    )

    server_script = f"""
import {{ randomBytes }} from "node:crypto";
import {{ readFileSync }} from "node:fs";
import {{ join }} from "node:path";
import {{ Pool }} from "pg";
import {{ createApp }} from "./src/api/app";
import {{ loadConfig }} from "./src/config";
import {{ PostgresDeviceStore }} from "./src/db/deviceStore";
import {{ InMemoryRepository }} from "./src/db/repository";
import {{ PostgresSyncStore }} from "./src/db/syncStore";
import {{ createAccessToken }} from "./src/security/auth";

const adminPool = new Pool({{
  connectionString: "postgres://postgres@127.0.0.1:{pg_port}/postgres",
}});
await adminPool.query(`
  CREATE ROLE orp_app LOGIN PASSWORD 'orp_app_s4_pw'
    NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
`);
for (const file of [
  "0000_initial.sql",
  "0001_revoked_tokens.sql",
  "0002_force_rls.sql",
  "0003_budget_reservations.sql",
  "0004_demo_daily_pool.sql",
  "0005_conversational_workspace.sql",
  "0006_identity_and_collaboration.sql",
  "0007_device_identity.sql",
  "0008_sync_envelopes.sql",
]) {{
  await adminPool.query(readFileSync(join(process.cwd(), "drizzle", file), "utf-8"));
}}
const userA = "11111111-1111-4111-8111-111111111111";
const userB = "22222222-2222-4222-8222-222222222222";
await adminPool.query(
  "INSERT INTO users (id, email, role) VALUES " +
    "($1, 's4-a@example.com', 'member'), ($2, 's4-b@example.com', 'member')",
  [userA, userB],
);
const appPool = new Pool({{
  connectionString: "postgres://orp_app:orp_app_s4_pw@127.0.0.1:{pg_port}/postgres",
}});
const config = loadConfig({{
  JWT_SECRET: "test-jwt-secret-with-at-least-32-bytes",
  ORP_MASTER_KEY: randomBytes(32).toString("base64url"),
  IP_HASH_SALT: "test-salt",
  FRONTEND_URL: "http://localhost:5173",
}});
const app = createApp({{
  repo: new InMemoryRepository(),
  config,
  deviceStore: new PostgresDeviceStore(appPool),
  syncStore: new PostgresSyncStore(appPool),
}});
const tokenA = await createAccessToken({{
  userId: userA, email: "s4-a@example.com", role: "member", jwtSecret: config.jwtSecret,
}});
const tokenB = await createAccessToken({{
  userId: userB, email: "s4-b@example.com", role: "member", jwtSecret: config.jwtSecret,
}});
Bun.serve({{ port: {http_port}, hostname: "127.0.0.1", fetch: app.fetch }});
console.log(JSON.stringify({{ ready: true, tokenA, tokenB }}));
"""
    proc = subprocess.Popen(
        ["bun", "-e", server_script],
        cwd=str(_CLOUD_REPO),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        assert ready_line, f"Cloud PG server failed: {proc.stderr.read() if proc.stderr else ''}"
        tokens = json.loads(ready_line)
        token_a = tokens["tokenA"]
        token_b = tokens["tokenB"]

        for _ in range(20):
            try:
                if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)

        gw_dir = tmp_path / "gw"
        vault = RestrictedFileVault(gw_dir)
        outbox = DurableSyncOutbox(
            gw_dir / "outbox.db",
            replay_safety_horizon_s=100.0,
            max_retry_age_s=10000.0,
        )

        # 1. Pair Gateway with User A
        started = start_pairing(cloud_url=base_url, data_dir=gw_dir, device_name="S4Mac")
        app_a = httpx.post(
            f"{base_url}/api/devices/pairing/approve",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"pairing_token": started["pairing_token"]},
            timeout=5.0,
        )
        assert app_a.status_code == 200
        meta_a = complete_pairing(
            cloud_url=base_url,
            data_dir=gw_dir,
            pairing_code=app_a.json()["pairing_code"],
            code_verifier=started["code_verifier"],
            device_name="S4Mac",
            vault=vault,
        )

        # 2. Enqueue Create -> Update -> Delete and flush to live PG17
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
            cloud_device_id=meta_a.cloud_device_id,
            installation_id=meta_a.installation_id,
            now=1000.0,
        )
        outbox.enqueue(
            resource_type="routing_profile",
            resource_id="default",
            operation="PUT",
            raw_domain_input={
                "id": "default",
                "policy_mode": "free_only",
                "paid_fallback_permitted": False,
                "strict_budget": True,
            },
            cloud_device_id=meta_a.cloud_device_id,
            installation_id=meta_a.installation_id,
            now=1000.0,
        )
        outbox.enqueue(
            resource_type="routing_profile",
            resource_id="default",
            operation="DELETE",
            cloud_device_id=meta_a.cloud_device_id,
            installation_id=meta_a.installation_id,
            now=1000.0,
        )
        res = outbox.flush_once(data_dir=gw_dir, vault=vault, now=1001.0)
        assert res == {"delivered": 3, "retried": 0, "conflicts": 0, "reauth": 0, "failed": 0}
        assert outbox.get_resource_revision("routing_profile", "default") == 3

        # 3. Cross-tenant RLS isolation: User B gets 404
        b_get = httpx.get(
            f"{base_url}/api/sync/routing_profile/default",
            headers={"Authorization": f"Bearer {token_b}"},
            timeout=5.0,
        )
        assert b_get.status_code == 404

        # 4. Concurrent update on Cloud creates revision 4 -> Gateway stale rev 3 hits 412 conflict
        a_upd = httpx.put(
            f"{base_url}/api/sync/routing_profile/default",
            headers={
                "Authorization": f"Bearer {token_a}",
                "Idempotency-Key": "cloud-direct-rev4",
                "If-Match": '"3"',
            },
            json={
                "origin": "cloud",
                "payload": {
                    "id": "default",
                    "policy_mode": "free_first",
                    "paid_fallback_permitted": False,
                    "strict_budget": True,
                },
            },
            timeout=5.0,
        )
        assert a_upd.status_code == 200
        outbox.enqueue(
            resource_type="routing_profile",
            resource_id="default",
            operation="PUT",
            raw_domain_input={
                "id": "default",
                "policy_mode": "free_only",
                "paid_fallback_permitted": False,
                "strict_budget": True,
            },
            cloud_device_id=meta_a.cloud_device_id,
            installation_id=meta_a.installation_id,
            now=1002.0,
        )
        res_conf = outbox.flush_once(data_dir=gw_dir, vault=vault, now=1003.0)
        assert res_conf["conflicts"] == 1
        assert outbox.list_items(status="conflict")[-1].last_error == "http_412"

        # 5. Account switch: queue under User A, unlink & pair as User B -> User A item rejected
        outbox.enqueue(
            resource_type="project",
            resource_id="p-a-only",
            operation="PUT",
            raw_domain_input={"id": "p-a-only", "name": "UserAOnly"},
            cloud_device_id=meta_a.cloud_device_id,
            installation_id=meta_a.installation_id,
            now=1004.0,
        )
        unlink_cloud_device(data_dir=gw_dir, vault=vault, local_only=True)

        started_b = start_pairing(cloud_url=base_url, data_dir=gw_dir, device_name="S4MacB")
        app_b = httpx.post(
            f"{base_url}/api/devices/pairing/approve",
            headers={"Authorization": f"Bearer {token_b}"},
            json={"pairing_token": started_b["pairing_token"]},
            timeout=5.0,
        )
        assert app_b.status_code == 200
        meta_b = complete_pairing(
            cloud_url=base_url,
            data_dir=gw_dir,
            pairing_code=app_b.json()["pairing_code"],
            code_verifier=started_b["code_verifier"],
            device_name="S4MacB",
            vault=vault,
        )

        res_switch = outbox.flush_once(data_dir=gw_dir, vault=vault, now=1005.0)
        assert res_switch["failed"] == 1
        assert (
            outbox.list_items(status="terminal_failed")[-1].last_error
            == "account_or_device_mismatch"
        )

        # 6. Revoke Device B -> Gateway marks queued mutation reauth_required (401)
        rev_b = httpx.post(
            f"{base_url}/api/devices/{meta_b.cloud_device_id}/revoke",
            headers={"Authorization": f"Bearer {token_b}"},
            timeout=5.0,
        )
        assert rev_b.status_code == 200
        outbox.enqueue(
            resource_type="project",
            resource_id="p-b-revoked",
            operation="PUT",
            raw_domain_input={"id": "p-b-revoked", "name": "Revoked"},
            cloud_device_id=meta_b.cloud_device_id,
            installation_id=meta_b.installation_id,
            now=1006.0,
        )
        res_rev = outbox.flush_once(data_dir=gw_dir, vault=vault, now=1007.0)
        assert res_rev["reauth"] == 1
        loaded_meta = load_cloud_link_metadata(gw_dir)
        assert loaded_meta is not None and loaded_meta.reauthorization_required is True

        # 7. Worker lease fencing with reused worker_id (stale lease_token cannot overwrite)
        fence_box_1 = DurableSyncOutbox(gw_dir / "fence.db", lease_ttl_s=10.0, worker_id="w-same")
        fence_item = fence_box_1.enqueue(
            resource_type="project",
            resource_id="p-fence",
            operation="PUT",
            raw_domain_input={"id": "p-fence", "name": "Fence"},
            now=2000.0,
        )
        claim1 = fence_box_1._claim_next_due(now=2001.0)
        assert claim1 is not None and claim1.lease_token is not None

        # Simulate worker restart with identical worker_id="w-same" after lease expiry
        fence_box_2 = DurableSyncOutbox(gw_dir / "fence.db", lease_ttl_s=10.0, worker_id="w-same")
        claim2 = fence_box_2._claim_next_due(now=2020.0)
        assert claim2 is not None and claim2.lease_token != claim1.lease_token

        # Stale worker attempt using claim1's lease_token must be ignored
        fence_box_1._mark_delivered(claim1, revision=1, deleted_at=None, now=2021.0)
        still_inflight = fence_box_2.list_items(status="inflight")
        assert len(still_inflight) == 1 and still_inflight[0].id == fence_item.id

        # 8. Forbidden payload & queue exhaustion fail-closed
        with pytest.raises(SyncPrivacyViolationError):
            fence_box_2.enqueue(
                resource_type="project",
                resource_id="p-sec",
                operation="PUT",
                raw_domain_input={"id": "p-sec", "name": "Bad", "api_key": "sk-test"},
            )
        cap_box = DurableSyncOutbox(gw_dir / "cap.db", max_pending_items=1)
        cap_box.enqueue(
            resource_type="project",
            resource_id="p-c1",
            operation="PUT",
            raw_domain_input={"id": "p-c1", "name": "One"},
        )
        with pytest.raises(OutboxCapacityError):
            cap_box.enqueue(
                resource_type="project",
                resource_id="p-c2",
                operation="PUT",
                raw_domain_input={"id": "p-c2", "name": "Two"},
            )

        # 9. Gateway crash & restart recovery + live delivery to PG
        crash_box = DurableSyncOutbox(
            gw_dir / "crash_recover.db", lease_ttl_s=10.0, worker_id="w-c1"
        )
        crash_item = crash_box.enqueue(
            resource_type="project",
            resource_id="p-crash",
            operation="PUT",
            raw_domain_input={"id": "p-crash", "name": "CrashRecover"},
            cloud_device_id=meta_a.cloud_device_id,
            installation_id=meta_a.installation_id,
            now=3000.0,
        )
        stranded = crash_box._claim_next_due(now=3001.0)
        assert stranded is not None and stranded.status == "inflight"

        # Re-open DB as new restarted Gateway process after lease expiry & re-pair User A
        unlink_cloud_device(data_dir=gw_dir, vault=vault, local_only=True)
        started_a2 = start_pairing(cloud_url=base_url, data_dir=gw_dir, device_name="S4MacA2")
        app_a2 = httpx.post(
            f"{base_url}/api/devices/pairing/approve",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"pairing_token": started_a2["pairing_token"]},
            timeout=5.0,
        )
        meta_a2 = complete_pairing(
            cloud_url=base_url,
            data_dir=gw_dir,
            pairing_code=app_a2.json()["pairing_code"],
            code_verifier=started_a2["code_verifier"],
            device_name="S4MacA2",
            vault=vault,
        )
        restarted_box = DurableSyncOutbox(
            gw_dir / "crash_recover.db",
            replay_safety_horizon_s=100.0,
            max_retry_age_s=10000.0,
        )
        assert restarted_box.recover_inflight(now=3020.0) == 1
        # Enqueue fresh item for A2 & test lost response + expiry reconciliation
        lost_item = restarted_box.enqueue(
            resource_type="project",
            resource_id="p-lost-pg",
            operation="PUT",
            raw_domain_input={"id": "p-lost-pg", "name": "LostRespPG"},
            idempotency_key="idem-s4-lost-pg-1",
            cloud_device_id=meta_a2.cloud_device_id,
            installation_id=meta_a2.installation_id,
            now=3020.0,
        )
        # Flush to Cloud PG (delivers recovered crash_item + lost_item), then simulate lost response
        assert restarted_box.flush_once(data_dir=gw_dir, vault=vault, now=3021.0)["delivered"] == 2
        with restarted_box._connect() as conn:
            conn.execute(
                "UPDATE sync_outbox SET status = 'pending', attempt_count = 1, "
                "next_attempt_at = 3022.0 WHERE id = ?",
                (lost_item.id,),
            )
            conn.execute(
                "DELETE FROM sync_resource_state "
                "WHERE resource_type = 'project' AND resource_id = 'p-lost-pg'"
            )
            conn.commit()
        # Advance past 100s horizon -> GET reconciliation detects idem-s4-lost-pg-1 committed on PG
        rec_res = restarted_box.flush_once(data_dir=gw_dir, vault=vault, now=3200.0)
        assert rec_res["delivered"] == 1
        assert restarted_box.get_resource_revision("project", "p-lost-pg") == 1
        assert crash_item.id != lost_item.id
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        subprocess.run(
            [pg_ctl, "-D", str(pg_dir), "stop", "-m", "immediate"],
            capture_output=True,
            check=False,
        )
        pg_tmp.cleanup()
