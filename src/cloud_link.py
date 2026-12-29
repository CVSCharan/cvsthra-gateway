"""Cloud PKCE pairing, linking, status, rotation, and offline-safe unlinking."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from src.credential_vault import CredentialVault, select_credential_vault
from src.installation import ensure_installation_id

ALLOWED_DEVICE_SCOPES: tuple[str, ...] = (
    "device:sync:read",
    "device:sync:write",
    "device:usage:report",
)


class DeviceReauthorizationRequiredError(RuntimeError):
    """Raised when a device credential is revoked, expired, or stranded after rotation."""


@dataclass(frozen=True)
class CloudLinkMetadata:
    cloud_url: str
    cloud_device_id: str
    installation_id: str
    token_prefix: str
    scopes: list[str]
    expires_at: str
    linked_at: str
    reauthorization_required: bool = False


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 S256 (code_verifier, code_challenge)."""
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _vault_account(installation_id: str) -> str:
    return f"cloud-device-token:{installation_id}"


def _metadata_path(data_dir: Path) -> Path:
    return data_dir / "cloud_link.json"


def serialize_device_pairing_start_payload(
    *,
    installation_id: str,
    code_challenge: str,
    device_name: str,
    platform: str,
    scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Explicit allowlisted serializer for /api/devices/pairing/start (never raw config/keys)."""
    payload: dict[str, Any] = {
        "installation_id": str(uuid.UUID(installation_id)),
        "code_challenge": str(code_challenge),
        "device_name": str(device_name)[:120],
        "platform": platform if platform in ("darwin", "linux", "win32", "unknown") else "unknown",
    }
    if scopes is not None:
        allowed = set(ALLOWED_DEVICE_SCOPES)
        payload["scopes"] = [s for s in scopes if s in allowed]
    return payload


def _parse_retry_after(resp: httpx.Response, *, max_retry_after_s: float = 2.0) -> float | None:
    raw = resp.headers.get("retry-after", "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    return max(0.0, min(val, max_retry_after_s))


def _request_with_retry(
    http: httpx.Client,
    method: str,
    url: str,
    *,
    max_attempts: int = 3,
    backoff_base_s: float = 0.05,
    retry_on_transport_error: bool = True,
    retry_on_statuses: tuple[int, ...] = (429, 502, 503, 504),
    max_retry_after_s: float = 2.0,
    **kwargs: Any,
) -> httpx.Response:
    """Execute HTTP request with bounded retries/backoff on safe retryable failures.

    Non-idempotent or single-use mutations (pairing/exchange, self/rotate) must set
    `retry_on_transport_error=False` and `retry_on_statuses=()` to prevent blind replay
    after an ambiguous server commit or reverse-proxy 502/504.
    """
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            resp = http.request(method, url, **kwargs)
            if resp.status_code in retry_on_statuses and attempt < max_attempts - 1:
                delay = _parse_retry_after(resp, max_retry_after_s=max_retry_after_s)
                if delay is None:
                    delay = backoff_base_s * (2**attempt)
                time.sleep(delay)
                continue
            return resp
        except httpx.TransportError as exc:
            last_exc = exc
            if retry_on_transport_error and attempt < max_attempts - 1:
                time.sleep(backoff_base_s * (2**attempt))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def load_cloud_link_metadata(data_dir: Path) -> CloudLinkMetadata | None:
    path = _metadata_path(data_dir)
    if path.is_symlink():
        raise ValueError(f"Refusing symlinked cloud_link.json: {path}")
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return CloudLinkMetadata(
        cloud_url=raw["cloud_url"],
        cloud_device_id=raw["cloud_device_id"],
        installation_id=raw["installation_id"],
        token_prefix=raw["token_prefix"],
        scopes=list(raw.get("scopes", [])),
        expires_at=raw["expires_at"],
        linked_at=raw["linked_at"],
        reauthorization_required=bool(raw.get("reauthorization_required", False)),
    )


def save_cloud_link_metadata(data_dir: Path, meta: CloudLinkMetadata) -> None:
    path = _metadata_path(data_dir)
    if path.is_symlink():
        raise ValueError(f"Refusing symlinked cloud_link.json: {path}")
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "cloud_url": meta.cloud_url,
                    "cloud_device_id": meta.cloud_device_id,
                    "installation_id": meta.installation_id,
                    "token_prefix": meta.token_prefix,
                    "scopes": meta.scopes,
                    "expires_at": meta.expires_at,
                    "linked_at": meta.linked_at,
                    "reauthorization_required": meta.reauthorization_required,
                },
                indent=2,
            )
            + "\n"
        )
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _normalize_platform() -> str:
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform in ("win32", "cygwin"):
        return "win32"
    return "unknown"


def start_pairing(
    *,
    cloud_url: str,
    data_dir: Path,
    device_name: str = "CVSTHRA Gateway",
    scopes: list[str] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Initiate PKCE pairing with Cloud and return pairing_token + code_verifier."""
    installation_id = ensure_installation_id(data_dir)
    code_verifier, code_challenge = generate_pkce_pair()
    base = cloud_url.rstrip("/")
    payload = serialize_device_pairing_start_payload(
        installation_id=installation_id,
        code_challenge=code_challenge,
        device_name=device_name,
        platform=_normalize_platform(),
        scopes=scopes,
    )
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = _request_with_retry(http, "POST", f"{base}/api/devices/pairing/start", json=payload)
        resp.raise_for_status()
        body = resp.json()
        return {
            "installation_id": installation_id,
            "code_verifier": code_verifier,
            "pairing_token": body["pairing_token"],
            "expires_at": body["expires_at"],
            "scopes": body.get("scopes", []),
        }
    finally:
        if client is None:
            http.close()


def complete_pairing(
    *,
    cloud_url: str,
    data_dir: Path,
    pairing_code: str,
    code_verifier: str,
    device_name: str = "CVSTHRA Gateway",
    vault: CredentialVault | None = None,
    client: httpx.Client | None = None,
) -> CloudLinkMetadata:
    """Exchange pairing_code + PKCE code_verifier and persist token in OS vault."""
    installation_id = ensure_installation_id(data_dir)
    active_vault = vault or select_credential_vault(data_dir)
    base = cloud_url.rstrip("/")
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = _request_with_retry(
            http,
            "POST",
            f"{base}/api/devices/pairing/exchange",
            retry_on_transport_error=False,
            retry_on_statuses=(),
            json={
                "pairing_code": pairing_code,
                "code_verifier": code_verifier,
                "installation_id": installation_id,
                "device_name": str(device_name)[:120],
                "platform": _normalize_platform(),
            },
        )
        resp.raise_for_status()
        data = resp.json()
        active_vault.set_secret(_vault_account(installation_id), data["device_token"])
        meta = CloudLinkMetadata(
            cloud_url=base,
            cloud_device_id=data["device_id"],
            installation_id=installation_id,
            token_prefix=data["token_prefix"],
            scopes=list(data.get("scopes", [])),
            expires_at=data["expires_at"],
            linked_at=datetime.now(timezone.utc).isoformat(),
        )
        save_cloud_link_metadata(data_dir, meta)
        return meta
    finally:
        if client is None:
            http.close()


def _mark_reauthorization_required(data_dir: Path, meta: CloudLinkMetadata) -> None:
    save_cloud_link_metadata(
        data_dir,
        CloudLinkMetadata(
            cloud_url=meta.cloud_url,
            cloud_device_id=meta.cloud_device_id,
            installation_id=meta.installation_id,
            token_prefix=meta.token_prefix,
            scopes=meta.scopes,
            expires_at=meta.expires_at,
            linked_at=meta.linked_at,
            reauthorization_required=True,
        ),
    )


def rotate_device_credential(
    *,
    data_dir: Path,
    vault: CredentialVault | None = None,
    client: httpx.Client | None = None,
    idempotency_key: str | None = None,
) -> CloudLinkMetadata:
    """Rotate the linked Cloud device credential atomically using Idempotency-Key."""
    meta = load_cloud_link_metadata(data_dir)
    if meta is None:
        raise RuntimeError("Gateway is not linked to CVSTHRA Cloud.")
    active_vault = vault or select_credential_vault(data_dir)
    token = active_vault.get_secret(_vault_account(meta.installation_id))
    if not token:
        _mark_reauthorization_required(data_dir, meta)
        raise DeviceReauthorizationRequiredError(
            "Device token missing from credential vault; run `cvsthra cloud link`."
        )
    idem = idempotency_key or str(uuid.uuid4())
    # Write-ahead intent marker: if the process is killed (SIGKILL/power loss) after
    # Cloud commits rotation but before local vault + metadata persistence finish,
    # restart immediately surfaces reauthorization_required=True.
    _mark_reauthorization_required(data_dir, meta)
    http = client or httpx.Client(timeout=15.0)
    try:
        try:
            resp = _request_with_retry(
                http,
                "POST",
                f"{meta.cloud_url}/api/devices/self/rotate",
                retry_on_transport_error=False,
                retry_on_statuses=(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": idem,
                },
            )
        except httpx.TransportError as exc:
            _mark_reauthorization_required(data_dir, meta)
            raise DeviceReauthorizationRequiredError(
                "Network interrupted during credential rotation; server state may have rotated. "
                "Re-link cleanly with `cvsthra cloud link`."
            ) from exc
        if resp.status_code in (401, 409, 502, 503, 504):
            _mark_reauthorization_required(data_dir, meta)
            raise DeviceReauthorizationRequiredError(
                "Device credential was revoked, expired, or rotated in an ambiguous attempt; "
                "re-link cleanly with `cvsthra cloud link`."
            )
        resp.raise_for_status()
        data = resp.json()
        try:
            active_vault.set_secret(_vault_account(meta.installation_id), data["device_token"])
        except Exception:
            _mark_reauthorization_required(data_dir, meta)
            raise
        updated = CloudLinkMetadata(
            cloud_url=meta.cloud_url,
            cloud_device_id=data["device_id"],
            installation_id=meta.installation_id,
            token_prefix=data["token_prefix"],
            scopes=list(data.get("scopes", [])),
            expires_at=data["expires_at"],
            linked_at=meta.linked_at,
            reauthorization_required=False,
        )
        save_cloud_link_metadata(data_dir, updated)
        return updated
    finally:
        if client is None:
            http.close()


def unlink_cloud_device(
    *,
    data_dir: Path,
    local_only: bool = False,
    vault: CredentialVault | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Unlink Cloud registration while preserving local installation_id, SQLite, and provider keys.

    Distinguishes server-confirmed revocation (`remote_revoked=True`) from offline local-only
    unlinking (`remote_revoked=False`). Refuses to claim remote revocation succeeded if Cloud
    is unreachable unless `local_only=True`.
    """
    installation_id = ensure_installation_id(data_dir)
    meta = load_cloud_link_metadata(data_dir)
    active_vault = vault or select_credential_vault(data_dir)
    token = active_vault.get_secret(_vault_account(installation_id))
    remote_revoked = False

    if meta and token and not local_only:
        http = client or httpx.Client(timeout=15.0)
        try:
            resp = _request_with_retry(
                http,
                "POST",
                f"{meta.cloud_url}/api/devices/self/unlink",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code in (200, 401, 404):
                remote_revoked = resp.status_code == 200
            else:
                resp.raise_for_status()
        finally:
            if client is None:
                http.close()

    active_vault.delete_secret(_vault_account(installation_id))
    _metadata_path(data_dir).unlink(missing_ok=True)
    return {
        "installation_id": installation_id,
        "unlinked": True,
        "remote_revoked": remote_revoked,
        "local_only": local_only,
    }


def get_cloud_status(
    *,
    data_dir: Path,
    verify_remote: bool = False,
    vault: CredentialVault | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Return local installation + Cloud link status without failing offline."""
    installation_id = ensure_installation_id(data_dir)
    meta = load_cloud_link_metadata(data_dir)
    result: dict[str, Any] = {
        "installation_id": installation_id,
        "linked": meta is not None,
        "reauthorization_required": meta.reauthorization_required if meta else False,
        "cloud_url": meta.cloud_url if meta else None,
        "cloud_device_id": meta.cloud_device_id if meta else None,
        "token_prefix": meta.token_prefix if meta else None,
        "scopes": meta.scopes if meta else [],
        "expires_at": meta.expires_at if meta else None,
        "remote_status": (
            "reauthorization_required"
            if (meta and meta.reauthorization_required)
            else "not_checked"
        ),
    }
    if meta and verify_remote:
        active_vault = vault or select_credential_vault(data_dir)
        token = active_vault.get_secret(_vault_account(installation_id))
        if not token:
            result["remote_status"] = "missing_local_credential"
            return result
        http = client or httpx.Client(timeout=10.0)
        try:
            resp = _request_with_retry(
                http,
                "GET",
                f"{meta.cloud_url}/api/devices/self",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code == 200:
                result["remote_status"] = "active"
            elif resp.status_code == 401:
                result["remote_status"] = "revoked_or_expired"
            else:
                result["remote_status"] = f"http_{resp.status_code}"
        except httpx.HTTPError:
            result["remote_status"] = "unreachable_offline"
        finally:
            if client is None:
                http.close()
    return result
