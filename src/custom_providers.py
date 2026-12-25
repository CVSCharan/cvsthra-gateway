"""Custom OpenAI/Anthropic-compatible AI provider registry (write-only keys in .env)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from src.config import Settings, persist_env_updates

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_VALID_FORMATS = {"openai", "anthropic"}


def _registry_path(settings: Settings) -> Path:
    return settings.data_dir / "providers.json"


def _key_env_name(provider_id: str) -> str:
    safe = re.sub(r"[^A-Z0-9]", "_", provider_id.upper())
    return f"ORP_PROVIDER_{safe}_KEY"


def _mask_key(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "••••"
    return f"{val[:4]}••••{val[-4:]}"


def _read_raw_registry(settings: Settings) -> list[dict[str, Any]]:
    import json

    path = _registry_path(settings)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("providers"), list):
            return [p for p in data["providers"] if isinstance(p, dict)]
    except (OSError, ValueError):
        pass
    return []


def _write_raw_registry(settings: Settings, providers: list[dict[str, Any]]) -> None:
    import json

    path = _registry_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"providers": providers}, indent=2), encoding="utf-8")


def list_providers(settings: Settings) -> list[dict[str, Any]]:
    """Return configured custom providers with masked key status (never raw keys)."""
    result: list[dict[str, Any]] = []
    for p in _read_raw_registry(settings):
        pid = str(p.get("id") or "").strip()
        if not pid:
            continue
        env_key = str(p.get("key_env") or _key_env_name(pid))
        raw_secret = os.environ.get(env_key, "")
        result.append(
            {
                "id": pid,
                "name": str(p.get("name") or pid),
                "base_url": str(p.get("base_url") or ""),
                "api_format": str(p.get("api_format") or "openai"),
                "models": [str(m) for m in (p.get("models") or []) if str(m).strip()],
                "key_set": bool(raw_secret.strip()),
                "key_hint": _mask_key(raw_secret),
            }
        )
    return result


def validate_endpoint_destination(url: str) -> None:
    """Fail closed if an endpoint hostname resolves to a link-local or cloud metadata IP."""
    import ipaddress
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Endpoint URL must include a valid hostname")
    if host in {"metadata.google.internal", "metadata.goog"}:
        raise ValueError("Endpoint URL must not target cloud metadata endpoints")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Endpoint DNS resolution failed for '{host}': {exc}") from exc
    for info in infos:
        addr_str = str(info[4][0]).split("%", 1)[0]
        ip_obj = ipaddress.ip_address(addr_str)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        if ip_obj.is_link_local or str(ip_obj) == "fd00:ec2::254":
            raise ValueError(f"Endpoint '{host}' resolved to blocked link-local/metadata IP")


def upsert_provider(
    settings: Settings,
    *,
    provider_id: str,
    name: str,
    base_url: str,
    api_format: str = "openai",
    models: list[str] | None = None,
    api_key: str | None = None,
    env_path: Path | None | bool = None,
) -> dict[str, Any]:
    """Validate and save a custom AI provider; persist any supplied key write-only to .env."""
    pid = provider_id.strip().lower()
    if not _ID_RE.match(pid):
        raise ValueError("Provider ID must be 1–32 lowercase letters, digits, '-' or '_'")

    clean_url = base_url.strip().rstrip("/")
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        raise ValueError("base_url must start with http:// or https://")
    import ipaddress
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(clean_url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must not contain embedded credentials")
    parsed_host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not parsed_host:
        raise ValueError("base_url must include a valid hostname")
    if parsed_host in {"metadata.google.internal", "metadata.goog"}:
        raise ValueError("base_url must not target cloud metadata endpoints")

    def _is_link_local_or_metadata_ip(host_str: str) -> bool:
        try:
            ip_obj = ipaddress.ip_address(host_str)
        except ValueError:
            try:
                packed = socket.inet_aton(host_str)
                ip_obj = ipaddress.ip_address(packed)
            except OSError:
                return False
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        return ip_obj.is_link_local or str(ip_obj) == "fd00:ec2::254"

    if _is_link_local_or_metadata_ip(parsed_host):
        raise ValueError("base_url must not target cloud metadata endpoints")

    fmt = api_format.strip().lower() or "openai"
    if fmt not in _VALID_FORMATS:
        raise ValueError("api_format must be 'openai' or 'anthropic'")

    clean_models = [str(m).strip() for m in (models or []) if str(m).strip()][:50]
    env_name = _key_env_name(pid)
    entry = {
        "id": pid,
        "name": name.strip() or pid,
        "base_url": clean_url,
        "api_format": fmt,
        "models": clean_models,
        "key_env": env_name,
    }

    existing = [p for p in _read_raw_registry(settings) if str(p.get("id") or "") != pid]
    existing.append(entry)
    _write_raw_registry(settings, existing)

    if api_key is not None and api_key.strip():
        os.environ[env_name] = api_key.strip()
        if env_path is not False:
            persist_env_updates(
                {env_name: api_key.strip()},
                env_path=env_path if isinstance(env_path, Path) else None,
            )

    return next(p for p in list_providers(settings) if p["id"] == pid)


def delete_provider(settings: Settings, provider_id: str) -> bool:
    """Remove a custom AI provider from the registry."""
    pid = provider_id.strip().lower()
    existing = _read_raw_registry(settings)
    remaining = [p for p in existing if str(p.get("id") or "") != pid]
    if len(remaining) == len(existing):
        return False
    _write_raw_registry(settings, remaining)
    os.environ.pop(_key_env_name(pid), None)
    return True


def resolve_custom_target(
    requested_model: str,
    settings: Settings,
) -> tuple[dict[str, Any], str, str] | None:
    """If model is 'custom:<provider_id>/<model>', return (provider, model_name, api_key)."""
    if not requested_model.startswith("custom:"):
        return None
    rest = requested_model[len("custom:") :].strip()
    if "/" not in rest:
        raise ValueError("Custom model must use format custom:<provider_id>/<model>")
    pid, model_name = rest.split("/", 1)
    pid = pid.strip().lower()
    model_name = model_name.strip()
    if not pid or not model_name:
        raise ValueError("Custom model must use format custom:<provider_id>/<model>")

    for p in _read_raw_registry(settings):
        if str(p.get("id") or "") == pid:
            env_key = str(p.get("key_env") or _key_env_name(pid))
            return p, model_name, os.environ.get(env_key, "").strip()

    raise ValueError(f"Custom provider '{pid}' is not configured")
