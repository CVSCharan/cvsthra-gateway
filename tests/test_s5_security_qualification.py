"""Phase 1B.3 S5: Security qualification & residual reliability tests."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest

from src.cloud_link import CloudLinkMetadata, complete_pairing, start_pairing
from src.credential_vault import RestrictedFileVault
from src.sync_outbox import DurableSyncOutbox, SyncPrivacyViolationError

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


class _MemVault:
    backend_name = "mem"

    def __init__(self) -> None:
        self._d: dict[str, str] = {}

    def set_secret(self, account: str, secret: str) -> None:
        self._d[account] = secret

    def get_secret(self, account: str) -> str | None:
        return self._d.get(account)

    def delete_secret(self, account: str) -> bool:
        return self._d.pop(account, None) is not None


def _linked_dir(tmp_path: Path) -> tuple[Path, _MemVault, CloudLinkMetadata]:
    gw = tmp_path / "gw"
    gw.mkdir(parents=True, exist_ok=True)
    iid = str(uuid.uuid4())
    v = _MemVault()
    v.set_secret(f"cloud-device-token:{iid}", "cvsthra_dev_s5_token")
    meta = CloudLinkMetadata(
        cloud_url="https://cloud.example.test",
        cloud_device_id=str(uuid.uuid4()),
        installation_id=iid,
        token_prefix="cvsthra_dev_s5_t",
        scopes=["device:sync:read", "device:sync:write"],
        expires_at="2027-01-01T00:00:00Z",
        linked_at="2026-12-30T00:00:00Z",
    )
    (gw / "cloud_link.json").write_text(json.dumps(meta.__dict__), encoding="utf-8")
    return gw, v, meta


def test_clock_rollback_forces_reconciliation_and_rejects_false_ack(tmp_path: Path) -> None:
    """Clock rollback on ambiguous retry forces GET reconciliation; diverged -> conflict."""
    gw, vault, meta = _linked_dir(tmp_path)
    outbox = DurableSyncOutbox(gw / "outbox.db", replay_safety_horizon_s=82800.0)
    item = outbox.enqueue(
        resource_type="project",
        resource_id="p-rollback",
        operation="PUT",
        raw_domain_input={"id": "p-rollback", "name": "BeforeRollback"},
        idempotency_key="idem-rb-1",
        cloud_device_id=meta.cloud_device_id,
        installation_id=meta.installation_id,
        now=5000.0,
    )

    # First attempt fails with transport error at now=5001.0 (updates updated_at=5001.0)
    def _drop(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x")

    res1 = outbox.flush_once(
        data_dir=gw,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(_drop)),
        now=5001.0,
    )
    assert res1["retried"] == 1

    # Simulate system clock rolling backwards to 4000.0 (< updated_at=5001.0)
    # Wait: make item due by setting next_attempt_at=3999.0 as if backoff elapsed before rollback
    with outbox._connect() as conn:
        conn.execute("UPDATE sync_outbox SET next_attempt_at = 3999.0 WHERE id = ?", (item.id,))
        conn.commit()

    # Another device updated Cloud to revision 1 with a different idempotency_key
    methods: list[str] = []

    def diverged_handler(req: httpx.Request) -> httpx.Response:
        methods.append(req.method)
        return httpx.Response(
            200,
            json={"revision": 1, "idempotency_key": "other-device-key", "deleted_at": None},
        )

    res2 = outbox.flush_once(
        data_dir=gw,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(diverged_handler)),
        now=4000.0,
    )
    assert methods == ["GET"]
    assert res2["conflicts"] == 1
    assert (
        outbox.list_items(status="conflict")[0].last_error
        == "reconciliation_required:cloud_diverged"
    )


def test_retry_terminal_and_privacy_nested_secret_rejection(tmp_path: Path) -> None:
    gw, vault, meta = _linked_dir(tmp_path)
    outbox = DurableSyncOutbox(gw / "outbox.db", max_attempts=1)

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
                "raw_token": "secret-leak",
            },
        )

    item = outbox.enqueue(
        resource_type="project",
        resource_id="p-term",
        operation="PUT",
        raw_domain_input={"id": "p-term", "name": "Term"},
        cloud_device_id=meta.cloud_device_id,
        installation_id=meta.installation_id,
        now=1000.0,
    )
    res_fail = outbox.flush_once(
        data_dir=gw,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(503))),
        now=1001.0,
    )
    assert res_fail["retried"] == 1
    assert outbox.list_items(status="terminal_failed")[0].id == item.id

    assert outbox.retry_terminal(item.id, now=1002.0) is True
    requeued = outbox.list_items(status="pending")[0]
    assert requeued.reconcile_required is True
    assert requeued.idempotency_key == item.idempotency_key

    # Case A: Prior attempt committed on Cloud -> GET reconciliation marks delivered (no PUT!)
    seen_methods: list[str] = []

    def committed_handler(req: httpx.Request) -> httpx.Response:
        seen_methods.append(req.method)
        return httpx.Response(
            200,
            json={"revision": 1, "idempotency_key": item.idempotency_key, "deleted_at": None},
        )

    res_ok = outbox.flush_once(
        data_dir=gw,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(committed_handler)),
        now=1003.0,
    )
    assert res_ok["delivered"] == 1
    assert seen_methods == ["GET"]

    # Case B: Conflict item re-queued -> GET sees diverged Cloud -> stays conflict
    item_c = outbox.enqueue(
        resource_type="project",
        resource_id="p-term-conf",
        operation="PUT",
        raw_domain_input={"id": "p-term-conf", "name": "TermConf"},
        cloud_device_id=meta.cloud_device_id,
        installation_id=meta.installation_id,
        now=1004.0,
    )
    outbox.flush_once(
        data_dir=gw,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(412))),
        now=1005.0,
    )
    assert outbox.retry_terminal(item_c.id, now=1006.0) is True
    res_conf = outbox.flush_once(
        data_dir=gw,
        vault=vault,
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={"revision": 2, "idempotency_key": "other-dev", "deleted_at": None},
                )
            )
        ),
        now=1007.0,
    )
    assert res_conf["conflicts"] == 1


def test_s5_live_pg_idempotency_physical_expiry_and_cloud_restart(tmp_path: Path) -> None:
    """Verify physical PG sync_idempotency expiry + Cloud restart mid-sync against PG17."""
    if not (_HAS_CLOUD_SIBLING and _HAS_PG_BINS):
        msg = "Requires sibling cvsthra-cloud (or CVSTHRA_CLOUD_DIR), bun, and PostgreSQL binaries"
        if _REQUIRE_PG_E2E:
            pytest.fail(f"CVSTHRA_REQUIRE_PG_E2E=1 set but prerequisites missing: {msg}")
        pytest.skip(msg)

    pg_tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="cvsthra-s5-pg-")
    pg_dir = Path(pg_tmp.name) / "pgdata"
    sock_dir = Path(pg_tmp.name)
    pg_port = _free_port()
    http_port = _free_port()
    base_url = f"http://127.0.0.1:{http_port}"

    initdb = shutil.which("initdb") or "/opt/homebrew/bin/initdb"
    pg_ctl = shutil.which("pg_ctl") or "/opt/homebrew/bin/pg_ctl"
    psql = shutil.which("psql") or "/opt/homebrew/bin/psql"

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
if (process.env.INIT_DB === "1") {{
  await adminPool.query(`
    CREATE ROLE orp_app LOGIN PASSWORD 'orp_app_s5_pw'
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
  await adminPool.query(
    "INSERT INTO users (id, email, role) VALUES " +
      "('11111111-1111-4111-8111-111111111111', 's5@example.com', 'member')"
  );
}}
const appPool = new Pool({{
  connectionString: "postgres://orp_app:orp_app_s5_pw@127.0.0.1:{pg_port}/postgres",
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
  userId: "11111111-1111-4111-8111-111111111111",
  email: "s5@example.com",
  role: "member",
  jwtSecret: config.jwtSecret,
}});
Bun.serve({{ port: {http_port}, hostname: "127.0.0.1", fetch: app.fetch }});
console.log(JSON.stringify({{ ready: true, tokenA }}));
"""

    def start_cloud(*, init_db: bool) -> tuple[subprocess.Popen[str], str]:
        env = dict(os.environ)
        env["INIT_DB"] = "1" if init_db else "0"
        p = subprocess.Popen(
            ["bun", "-e", server_script],
            cwd=str(_CLOUD_REPO),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert p.stdout is not None
        line = p.stdout.readline().strip()
        assert line, f"Cloud failed: {p.stderr.read() if p.stderr else ''}"
        return p, str(json.loads(line)["tokenA"])

    proc, token_a = start_cloud(init_db=True)
    try:
        for _ in range(20):
            try:
                if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)

        gw_dir = tmp_path / "gw"
        vault = RestrictedFileVault(gw_dir)
        outbox = DurableSyncOutbox(
            gw_dir / "outbox.db", replay_safety_horizon_s=100.0, max_retry_age_s=10000.0
        )
        started = start_pairing(cloud_url=base_url, data_dir=gw_dir, device_name="S5Mac")
        app_resp = httpx.post(
            f"{base_url}/api/devices/pairing/approve",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"pairing_token": started["pairing_token"]},
            timeout=5.0,
        )
        assert app_resp.status_code == 200
        meta = complete_pairing(
            cloud_url=base_url,
            data_dir=gw_dir,
            pairing_code=app_resp.json()["pairing_code"],
            code_verifier=started["code_verifier"],
            device_name="S5Mac",
            vault=vault,
        )

        # 1. Deliver item, then physically expire its PG sync_idempotency row
        item = outbox.enqueue(
            resource_type="project",
            resource_id="p-s5",
            operation="PUT",
            raw_domain_input={"id": "p-s5", "name": "S5"},
            idempotency_key="idem-s5-exp-1",
            cloud_device_id=meta.cloud_device_id,
            installation_id=meta.installation_id,
            now=1000.0,
        )
        assert outbox.flush_once(data_dir=gw_dir, vault=vault, now=1001.0)["delivered"] == 1

        subprocess.run(
            [
                psql,
                "-h",
                "127.0.0.1",
                "-p",
                str(pg_port),
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-c",
                "UPDATE public.sync_idempotency SET expires_at = NOW() - INTERVAL '1 hour' "
                "WHERE idempotency_key = 'idem-s5-exp-1';",
            ],
            check=True,
            capture_output=True,
        )
        # Trigger physical prune on Cloud via another resource write
        outbox.enqueue(
            resource_type="project",
            resource_id="p-s5-prune",
            operation="PUT",
            raw_domain_input={"id": "p-s5-prune", "name": "Prune"},
            cloud_device_id=meta.cloud_device_id,
            installation_id=meta.installation_id,
            now=1002.0,
        )
        assert outbox.flush_once(data_dir=gw_dir, vault=vault, now=1003.0)["delivered"] == 1

        count_out = subprocess.run(
            [
                psql,
                "-h",
                "127.0.0.1",
                "-p",
                str(pg_port),
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-tAc",
                "SELECT COUNT(*) FROM public.sync_idempotency "
                "WHERE idempotency_key = 'idem-s5-exp-1';",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        assert count_out.stdout.strip() == "0"

        # Simulate lost response + replay beyond 100s horizon -> GET reconciles from sync_envelopes
        with outbox._connect() as conn:
            conn.execute(
                "UPDATE sync_outbox SET status = 'pending', attempt_count = 1, "
                "next_attempt_at = 1004.0 WHERE id = ?",
                (item.id,),
            )
            conn.execute(
                "DELETE FROM sync_resource_state "
                "WHERE resource_type = 'project' AND resource_id = 'p-s5'"
            )
            conn.commit()
        assert outbox.flush_once(data_dir=gw_dir, vault=vault, now=1200.0)["delivered"] == 1

        # 2. Cloud restart mid-sync: stop Cloud, flush fails -> restart Cloud -> flush succeeds
        proc.terminate()
        proc.wait(timeout=5)
        outbox.enqueue(
            resource_type="project",
            resource_id="p-s5-restart",
            operation="PUT",
            raw_domain_input={"id": "p-s5-restart", "name": "Restart"},
            cloud_device_id=meta.cloud_device_id,
            installation_id=meta.installation_id,
            now=1201.0,
        )
        assert outbox.flush_once(data_dir=gw_dir, vault=vault, now=1202.0)["retried"] == 1

        proc, _ = start_cloud(init_db=False)
        for _ in range(20):
            try:
                if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert outbox.flush_once(data_dir=gw_dir, vault=vault, now=1300.0)["delivered"] == 1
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


def test_legacy_sqlite_schema_migrates_reconcile_required_safely(tmp_path: Path) -> None:
    """Legacy pre-S3/S5 sync_outbox tables migrate idempotently without losing rows."""
    db_path = tmp_path / "legacy-outbox.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE sync_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                envelope_json TEXT NOT NULL,
                status TEXT NOT NULL,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL DEFAULT 0.0,
                last_error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            INSERT INTO sync_outbox (
                resource_type, resource_id, operation, idempotency_key,
                envelope_json, status, attempt_count, next_attempt_at,
                last_error, created_at, updated_at
            ) VALUES (
                'project', 'p-legacy', 'PUT', 'idem-legacy-1',
                '{"schema_version":"1.0","resource_type":"project"}',
                'pending', 0, 0.0, NULL, 100.0, 100.0
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Repeated startup must migrate cleanly and preserve existing rows
    outbox1 = DurableSyncOutbox(db_path)
    outbox2 = DurableSyncOutbox(db_path)

    with outbox2._connect() as check_conn:
        cols = {
            row["name"] for row in check_conn.execute("PRAGMA table_info(sync_outbox)").fetchall()
        }
    for expected_col in (
        "cloud_device_id",
        "installation_id",
        "worker_owner",
        "lease_token",
        "lease_expires_at",
        "reconcile_required",
    ):
        assert expected_col in cols

    pending = outbox1.list_items(status="pending")
    assert len(pending) == 1
    assert pending[0].resource_id == "p-legacy"
    assert pending[0].idempotency_key == "idem-legacy-1"
    assert pending[0].reconcile_required is False


def test_retry_terminal_get_failure_and_ambiguous_404_preserve_safety(tmp_path: Path) -> None:
    """retry_terminal() never blindly replays PUT when GET fails or returns ambiguous 404."""
    gw_dir, vault, _ = _linked_dir(tmp_path)
    outbox = DurableSyncOutbox(gw_dir / "outbox.db")

    # Case 1: GET transport failure (ConnectError) keeps pending + reconcile_required + same key
    item_err = outbox.enqueue(
        resource_type="project",
        resource_id="p-get-err",
        operation="PUT",
        raw_domain_input={"id": "p-get-err", "name": "Err"},
        idempotency_key="idem-get-err",
        now=100.0,
    )
    with outbox._connect() as conn:
        conn.execute(
            "UPDATE sync_outbox SET status = 'terminal_failed', attempt_count = 1 WHERE id = ?",
            (item_err.id,),
        )
        conn.commit()
    assert outbox.retry_terminal(item_err.id, now=101.0) is True

    methods_seen: list[str] = []

    def err_handler(request: httpx.Request) -> httpx.Response:
        methods_seen.append(request.method)
        raise httpx.ConnectError("cloud unreachable", request=request)

    summary_err = outbox.flush_once(
        data_dir=gw_dir,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(err_handler)),
        now=102.0,
    )
    assert summary_err["retried"] == 1
    assert methods_seen == ["GET"]
    after_err = outbox.list_items()[0]
    assert after_err.status == "pending"
    assert after_err.reconcile_required is True
    assert after_err.idempotency_key == "idem-get-err"

    # Case 2: GET 503 marks conflict without blind PUT
    methods_503: list[str] = []

    def handler_503(request: httpx.Request) -> httpx.Response:
        methods_503.append(request.method)
        return httpx.Response(503, json={"error": "unavailable"})

    summary_503 = outbox.flush_once(
        data_dir=gw_dir,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(handler_503)),
        now=200.0,
    )
    assert summary_503["conflicts"] == 1
    assert methods_503 == ["GET"]
    after_503 = [i for i in outbox.list_items() if i.id == item_err.id][0]
    assert after_503.status == "conflict"
    assert after_503.last_error == "reconcile_http_503"
    assert after_503.idempotency_key == "idem-get-err"

    # Case 3: Ambiguous GET 404 when rev > 0 marks conflict (reconcile_http_404) without PUT
    item_404 = outbox.enqueue(
        resource_type="project",
        resource_id="p-get-404",
        operation="PUT",
        raw_domain_input={"id": "p-get-404", "name": "Ambiguous"},
        idempotency_key="idem-get-404",
        now=201.0,
    )
    with outbox._connect() as conn:
        conn.execute(
            "UPDATE sync_outbox SET status = 'terminal_failed', attempt_count = 1 WHERE id = ?",
            (item_404.id,),
        )
        conn.execute(
            "INSERT INTO sync_resource_state "
            "(resource_type, resource_id, last_synced_revision, updated_at) "
            "VALUES ('project', 'p-get-404', 2, 200.0)"
        )
        conn.commit()
    assert outbox.retry_terminal(item_404.id, now=202.0) is True

    methods_404: list[str] = []

    def handler_404(request: httpx.Request) -> httpx.Response:
        methods_404.append(request.method)
        return httpx.Response(404, json={"error": "not_found"})

    summary_404 = outbox.flush_once(
        data_dir=gw_dir,
        vault=vault,
        client=httpx.Client(transport=httpx.MockTransport(handler_404)),
        now=203.0,
    )
    assert summary_404["conflicts"] == 1
    assert methods_404 == ["GET"]
    after_404 = [i for i in outbox.list_items() if i.id == item_404.id][0]
    assert after_404.status == "conflict"
    assert after_404.last_error == "reconcile_http_404"
    assert after_404.idempotency_key == "idem-get-404"


def test_concurrent_retry_terminal_and_flush_once_safety(tmp_path: Path) -> None:
    """Concurrent retry_terminal() + competing flush_once() workers never double-deliver."""
    gw_dir, vault, _ = _linked_dir(tmp_path)
    outbox_a = DurableSyncOutbox(gw_dir / "outbox.db", worker_id="worker-a")
    outbox_b = DurableSyncOutbox(gw_dir / "outbox.db", worker_id="worker-b")

    item_ids: list[int] = []
    for idx in range(6):
        item = outbox_a.enqueue(
            resource_type="project",
            resource_id=f"p-conc-{idx}",
            operation="PUT",
            raw_domain_input={"id": f"p-conc-{idx}", "name": f"Conc {idx}"},
            idempotency_key=f"idem-conc-{idx}",
            now=100.0 + idx,
        )
        item_ids.append(item.id)

    with outbox_a._connect() as conn:
        conn.execute("UPDATE sync_outbox SET status = 'terminal_failed', attempt_count = 1")
        conn.commit()

    lock = threading.Lock()
    put_resources: list[str] = []
    errors: list[Exception] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(404, json={"error": "not_found"})
        if request.method == "PUT":
            res_id = request.url.path.rsplit("/", 1)[-1]
            with lock:
                put_resources.append(res_id)
            return httpx.Response(200, json={"revision": 1, "deleted_at": None})
        return httpx.Response(405)

    client_a = httpx.Client(transport=httpx.MockTransport(handler))
    client_b = httpx.Client(transport=httpx.MockTransport(handler))

    def retry_worker() -> None:
        try:
            for item_id in item_ids:
                outbox_a.retry_terminal(item_id, now=200.0)
        except Exception as exc:
            errors.append(exc)

    def flush_worker(ob: DurableSyncOutbox, cl: httpx.Client) -> None:
        try:
            for step in range(4):
                ob.flush_once(data_dir=gw_dir, vault=vault, client=cl, now=205.0 + step)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=retry_worker),
        threading.Thread(target=flush_worker, args=(outbox_a, client_a)),
        threading.Thread(target=flush_worker, args=(outbox_b, client_b)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert not errors
    # Final catch-up flush for any items retried after earlier flush loops
    outbox_a.flush_once(data_dir=gw_dir, vault=vault, client=client_a, now=220.0)
    items = outbox_a.list_items()
    assert len(items) == 6
    assert all(i.status == "delivered" for i in items)
    assert sorted(put_resources) == [f"p-conc-{idx}" for idx in range(6)]
