"""Sprint S5 — Gateway-Cloud integration contracts, resilience, and live E2E tests."""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from src.cloud_link import (
    DeviceReauthorizationRequiredError,
    _request_with_retry,
    complete_pairing,
    get_cloud_status,
    rotate_device_credential,
    serialize_device_pairing_start_payload,
    start_pairing,
    unlink_cloud_device,
)
from src.credential_vault import RestrictedFileVault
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


def test_bounded_retry_recovers_from_transient_503_and_network_error() -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise httpx.ConnectError("transient drop", request=request)
        if attempts["count"] == 2:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    resp = _request_with_retry(
        client, "GET", "https://cloud.example/health", max_attempts=3, backoff_base_s=0.001
    )
    assert resp.status_code == 200
    assert attempts["count"] == 3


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


_CLOUD_REPO = Path(__file__).resolve().parents[2] / "cvsthra-cloud"
_HAS_CLOUD_SIBLING = (_CLOUD_REPO / "src" / "api" / "app.ts").exists() and shutil.which("bun")


@pytest.mark.skipif(not _HAS_CLOUD_SIBLING, reason="Requires sibling cvsthra-cloud + bun")
def test_live_gateway_to_cloud_http_lifecycle(tmp_path: Path) -> None:
    """Spin up a real cvsthra-cloud Hono HTTP server and run full Gateway PKCE lifecycle."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    server_script = f"""
import {{ randomBytes }} from "node:crypto";
import {{ createApp }} from "./src/api/app";
import {{ loadConfig }} from "./src/config";
import {{ InMemoryDeviceStore }} from "./src/db/deviceStore";
import {{ InMemoryRepository }} from "./src/db/repository";
import {{ createAccessToken }} from "./src/security/auth";

const config = loadConfig({{
  JWT_SECRET: "test-jwt-secret-with-at-least-32-bytes",
  ORP_MASTER_KEY: randomBytes(32).toString("base64url"),
  IP_HASH_SALT: "test-salt",
  FRONTEND_URL: "http://localhost:5173",
}});
const repo = new InMemoryRepository();
const deviceStore = new InMemoryDeviceStore();
const app = createApp({{ repo, config, deviceStore }});
const humanJwt = await createAccessToken({{
  userId: "11111111-1111-1111-1111-111111111111",
  email: "owner@example.com",
  role: "member",
  jwtSecret: config.jwtSecret,
}});
Bun.serve({{ port: {port}, hostname: "127.0.0.1", fetch: app.fetch }});
console.log(JSON.stringify({{ ready: true, humanJwt }}));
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
        assert ready_line, (
            f"Cloud server failed to start: {proc.stderr.read() if proc.stderr else ''}"
        )
        import json

        human_jwt = json.loads(ready_line)["humanJwt"]
        vault = RestrictedFileVault(tmp_path)

        # Wait briefly for socket readiness
        for _ in range(10):
            try:
                if httpx.get(f"{base_url}/health", timeout=1.0).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)

        # 1. Gateway starts pairing
        started = start_pairing(cloud_url=base_url, data_dir=tmp_path, device_name="LiveMac")

        # 2. Human user approves pairing in Cloud
        approve_resp = httpx.post(
            f"{base_url}/api/devices/pairing/approve",
            headers={"Authorization": f"Bearer {human_jwt}"},
            json={"pairing_token": started["pairing_token"]},
            timeout=5.0,
        )
        assert approve_resp.status_code == 200
        pairing_code = approve_resp.json()["pairing_code"]

        # 3. Gateway exchanges pairing_code + PKCE verifier for real opaque token
        meta = complete_pairing(
            cloud_url=base_url,
            data_dir=tmp_path,
            pairing_code=pairing_code,
            code_verifier=started["code_verifier"],
            device_name="LiveMac",
            vault=vault,
        )
        assert meta.token_prefix.startswith("cvsthra_dev_")

        # 4. Gateway verifies live remote status
        status = get_cloud_status(data_dir=tmp_path, verify_remote=True, vault=vault)
        assert status["linked"] is True
        assert status["remote_status"] == "active"

        # 5. Gateway rotates credential against live Cloud
        rotated = rotate_device_credential(data_dir=tmp_path, vault=vault)
        assert rotated.cloud_device_id == meta.cloud_device_id
        assert rotated.token_prefix != meta.token_prefix

        # 6. Gateway unlinks with server-confirmed revocation
        unlinked = unlink_cloud_device(data_dir=tmp_path, local_only=False, vault=vault)
        assert unlinked["unlinked"] is True
        assert unlinked["remote_revoked"] is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)
