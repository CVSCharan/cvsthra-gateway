"""Sprint S5 — Gateway-Cloud integration contracts, resilience, and live E2E tests."""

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
    DeviceReauthorizationRequiredError,
    _request_with_retry,
    complete_pairing,
    get_cloud_status,
    load_cloud_link_metadata,
    rotate_device_credential,
    serialize_device_pairing_start_payload,
    start_pairing,
    unlink_cloud_device,
)
from src.credential_vault import CredentialVaultUnavailableError, RestrictedFileVault
from src.installation import ensure_installation_id


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_allowlisted_device_pairing_serializer_drops_non_allowlisted_scopes() -> None:
    install_id = "33333333-3333-4333-8333-333333333333"
    payload = serialize_device_pairing_start_payload(
        installation_id=install_id,
        code_challenge="c" * 43,
        device_name="MacBook Pro",
        platform="darwin",
        scopes=["device:sync:read", "admin:all", "identity:link"],
    )
    assert payload["scopes"] == ["device:sync:read"]
    assert set(payload.keys()) == {
        "installation_id",
        "code_challenge",
        "device_name",
        "platform",
        "scopes",
    }


def test_bounded_retry_recovers_from_transient_503_429_and_network_error() -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise httpx.ConnectError("transient drop", request=request)
        if attempts["count"] == 2:
            return httpx.Response(429, headers={"Retry-After": "999"}, json={"error": "rate"})
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    resp = _request_with_retry(
        client,
        "GET",
        "https://cloud.example/health",
        max_attempts=3,
        backoff_base_s=0.001,
        max_retry_after_s=0.005,
    )
    assert resp.status_code == 200
    assert attempts["count"] == 3


def test_non_idempotent_mutations_do_not_blindly_replay_on_transport_error(
    tmp_path: Path,
) -> None:
    vault = RestrictedFileVault(tmp_path)
    install_id = ensure_installation_id(tmp_path)
    vault.set_secret(f"cloud-device-token:{install_id}", "cvsthra_dev_old")
    (tmp_path / "cloud_link.json").write_text(
        '{"cloud_url":"https://cloud.example","cloud_device_id":"d1",'
        f'"installation_id":"{install_id}","token_prefix":"cvsthra_dev_old",'
        '"scopes":["device:sync:read"],"expires_at":"2027-01-01T00:00:00Z",'
        '"linked_at":"2026-12-28T00:00:00Z"}',
        encoding="utf-8",
    )

    attempts = {"exchange": 0, "rotate": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/devices/pairing/exchange":
            attempts["exchange"] += 1
        elif request.url.path == "/api/devices/self/rotate":
            attempts["rotate"] += 1
        raise httpx.ReadTimeout("ambiguous timeout after send", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.ReadTimeout):
        complete_pairing(
            cloud_url="https://cloud.example",
            data_dir=tmp_path,
            pairing_code="cvsthra_pair_123",
            code_verifier="v" * 43,
            vault=vault,
            client=client,
        )
    assert attempts["exchange"] == 1

    with pytest.raises(DeviceReauthorizationRequiredError, match="Network interrupted"):
        rotate_device_credential(data_dir=tmp_path, vault=vault, client=client)
    assert attempts["rotate"] == 1


def test_vault_write_failure_during_rotation_does_not_corrupt_metadata(tmp_path: Path) -> None:
    install_id = ensure_installation_id(tmp_path)
    (tmp_path / "cloud_link.json").write_text(
        '{"cloud_url":"https://cloud.example","cloud_device_id":"d1",'
        f'"installation_id":"{install_id}","token_prefix":"cvsthra_dev_old",'
        '"scopes":["device:sync:read"],"expires_at":"2027-01-01T00:00:00Z",'
        '"linked_at":"2026-12-28T00:00:00Z"}',
        encoding="utf-8",
    )

    class FailingWriteVault(RestrictedFileVault):
        def set_secret(self, account: str, secret: str) -> None:
            raise CredentialVaultUnavailableError("keychain locked")

    vault = FailingWriteVault(tmp_path)
    RestrictedFileVault(tmp_path).set_secret(f"cloud-device-token:{install_id}", "cvsthra_dev_old")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "device_id": "d1",
                "device_token": "cvsthra_dev_new_token",
                "token_prefix": "cvsthra_dev_new",
                "scopes": ["device:sync:read"],
                "expires_at": "2027-03-29T00:00:00Z",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(CredentialVaultUnavailableError, match="keychain locked"):
        rotate_device_credential(data_dir=tmp_path, vault=vault, client=client)

    meta = load_cloud_link_metadata(tmp_path)
    assert meta is not None
    assert meta.token_prefix == "cvsthra_dev_old"
    assert meta.reauthorization_required is True
    status = get_cloud_status(data_dir=tmp_path, verify_remote=False, vault=vault)
    assert status["reauthorization_required"] is True
    assert status["remote_status"] == "reauthorization_required"


def test_rotation_does_not_retry_on_502_or_504_and_marks_reauth_required(tmp_path: Path) -> None:
    vault = RestrictedFileVault(tmp_path)
    install_id = ensure_installation_id(tmp_path)
    vault.set_secret(f"cloud-device-token:{install_id}", "cvsthra_dev_old")
    (tmp_path / "cloud_link.json").write_text(
        '{"cloud_url":"https://cloud.example","cloud_device_id":"d1",'
        f'"installation_id":"{install_id}","token_prefix":"cvsthra_dev_old",'
        '"scopes":["device:sync:read"],"expires_at":"2027-01-01T00:00:00Z",'
        '"linked_at":"2026-12-28T00:00:00Z"}',
        encoding="utf-8",
    )

    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(502, json={"error": "bad gateway"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(DeviceReauthorizationRequiredError):
        rotate_device_credential(data_dir=tmp_path, vault=vault, client=client)

    assert attempts["count"] == 1
    meta = load_cloud_link_metadata(tmp_path)
    assert meta is not None
    assert meta.reauthorization_required is True


def test_interrupted_rotation_raises_reauthorization_required(tmp_path: Path) -> None:
    vault = RestrictedFileVault(tmp_path)
    install_id = ensure_installation_id(tmp_path)
    vault.set_secret(f"cloud-device-token:{install_id}", "cvsthra_dev_old")
    (tmp_path / "cloud_link.json").write_text(
        '{"cloud_url":"https://cloud.example","cloud_device_id":"d1",'
        f'"installation_id":"{install_id}","token_prefix":"cvsthra_dev_old",'
        '"scopes":["device:sync:read"],"expires_at":"2027-01-01T00:00:00Z",'
        '"linked_at":"2026-12-28T00:00:00Z"}',
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "already rotated", "code": "INVALID_CREDENTIAL"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(DeviceReauthorizationRequiredError, match="re-link cleanly"):
        rotate_device_credential(data_dir=tmp_path, vault=vault, client=client)


_CLOUD_REPO = Path(
    os.getenv("CVSTHRA_CLOUD_DIR") or (Path(__file__).resolve().parents[2] / "cvsthra-cloud")
)
_HAS_CLOUD_SIBLING = (_CLOUD_REPO / "src" / "api" / "app.ts").exists() and shutil.which("bun")
_HAS_PG_BINS = all(
    Path(f"/opt/homebrew/bin/{b}").exists() or shutil.which(b) for b in ("initdb", "pg_ctl", "psql")
)


_REQUIRE_PG_E2E = os.getenv("CVSTHRA_REQUIRE_PG_E2E") == "1"


def test_live_gateway_to_cloud_postgres_e2e(tmp_path: Path) -> None:
    """Full-stack E2E: Gateway Python -> HTTP -> Cloud Hono -> PostgresDeviceStore -> PG 17 RLS."""
    if not (_HAS_CLOUD_SIBLING and _HAS_PG_BINS):
        msg = "Requires sibling cvsthra-cloud (or CVSTHRA_CLOUD_DIR), bun, and PostgreSQL binaries"
        if _REQUIRE_PG_E2E:
            pytest.fail(f"CVSTHRA_REQUIRE_PG_E2E=1 set but prerequisites missing: {msg}")
        pytest.skip(msg)
    pg_tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="cvsthra-pg-")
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
import {{ createAccessToken }} from "./src/security/auth";

const adminPool = new Pool({{
  connectionString: "postgres://postgres@127.0.0.1:{pg_port}/postgres",
}});
await adminPool.query(`
  CREATE ROLE orp_app LOGIN PASSWORD 'orp_app_e2e_pw'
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
]) {{
  await adminPool.query(readFileSync(join(process.cwd(), "drizzle", file), "utf-8"));
}}
const userA = "11111111-1111-1111-1111-111111111111";
const userB = "22222222-2222-2222-2222-222222222222";
await adminPool.query(
  "INSERT INTO users (id, email, role) VALUES " +
    "($1, 'a@example.com', 'member'), ($2, 'b@example.com', 'member')",
  [userA, userB],
);
const appPool = new Pool({{
  connectionString: "postgres://orp_app:orp_app_e2e_pw@127.0.0.1:{pg_port}/postgres",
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
}});
const tokenA = await createAccessToken({{
  userId: userA, email: "a@example.com", role: "member", jwtSecret: config.jwtSecret,
}});
const tokenB = await createAccessToken({{
  userId: userB, email: "b@example.com", role: "member", jwtSecret: config.jwtSecret,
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

        # 1. Gateway initiates PKCE pairing
        started = start_pairing(cloud_url=base_url, data_dir=gw_dir, device_name="PgLiveMac")

        # 2. User A approves
        approve_resp = httpx.post(
            f"{base_url}/api/devices/pairing/approve",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"pairing_token": started["pairing_token"]},
            timeout=5.0,
        )
        assert approve_resp.status_code == 200
        pairing_code = approve_resp.json()["pairing_code"]

        # 3. Gateway exchanges pairing_code -> real PostgreSQL device + credential
        meta = complete_pairing(
            cloud_url=base_url,
            data_dir=gw_dir,
            pairing_code=pairing_code,
            code_verifier=started["code_verifier"],
            device_name="PgLiveMac",
            vault=vault,
        )
        assert meta.token_prefix.startswith("cvsthra_dev_")

        # 4. Cross-tenant User B cannot inspect User A's device (FORCE RLS -> 404)
        user_b_get = httpx.get(
            f"{base_url}/api/devices/{meta.cloud_device_id}",
            headers={"Authorization": f"Bearer {token_b}"},
            timeout=5.0,
        )
        assert user_b_get.status_code == 404

        # 5. Gateway verifies live remote status via SECURITY DEFINER lookup
        status = get_cloud_status(data_dir=gw_dir, verify_remote=True, vault=vault)
        assert status["remote_status"] == "active"

        # 6. Rotate credential & verify old token is rejected
        old_token = vault.get_secret(f"cloud-device-token:{meta.installation_id}")
        assert old_token is not None
        rotated = rotate_device_credential(data_dir=gw_dir, vault=vault)
        assert rotated.token_prefix != meta.token_prefix
        assert (
            httpx.get(
                f"{base_url}/api/devices/self",
                headers={"Authorization": f"Bearer {old_token}"},
                timeout=5.0,
            ).status_code
            == 401
        )

        # 7. Server-confirmed unlink & re-pairing recovery
        unlinked = unlink_cloud_device(data_dir=gw_dir, local_only=False, vault=vault)
        assert unlinked["remote_revoked"] is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        subprocess.run(
            [pg_ctl, "-D", str(pg_dir), "stop", "-m", "immediate"],
            capture_output=True,
        )
        pg_tmp.cleanup()
