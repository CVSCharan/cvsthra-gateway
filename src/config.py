"""Configuration and profile loading for the orp-gateway local gateway."""

from __future__ import annotations

import os
import secrets
import stat
import time
from pathlib import Path
from typing import Any

import yaml
from platformdirs import user_data_path, user_log_path
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.compat import preserve_app_dir, resolve_compat_env

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PROFILES_PATH = BASE_DIR / "config" / "profiles.yaml"


def default_data_dir() -> Path:
    """Return OS-appropriate application data directory, preserving legacy installs."""
    return preserve_app_dir(
        "cvsthra-gateway",
        "orp-gateway",
        lambda app: user_data_path(appname=app, ensure_exists=False),
    )


def default_log_dir() -> Path:
    """Return OS-appropriate application log directory, preserving legacy installs."""
    return preserve_app_dir(
        "cvsthra-gateway",
        "orp-gateway",
        lambda app: user_log_path(appname=app, ensure_exists=False),
    )


def default_usage_log_path() -> Path:
    """Return OS-appropriate usage telemetry JSONL path."""
    return default_log_dir() / "usage.jsonl"


def default_db_path() -> Path:
    """Return OS-appropriate SQLite database path."""
    return default_data_dir() / "gateway.db"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openrouter_api_key: str = ""
    gateway_api_key: str = "local-dev-key-change-me"
    agent_api_key: str = ""
    agent_api_key_identity: str = "agent"
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 4000
    soft_alert_usd: float = 10.0
    monthly_cap_usd: float = 15.0
    strict_budget: bool = False
    usd_inr_rate: float = 84.5
    ledger_retention_days: int = 60
    max_chat_sessions: int = 25
    max_messages_per_chat: int = 100
    rate_limit_rpm: int = 60
    max_request_bytes: int = 2 * 1024 * 1024
    redact_outbound_secrets: bool = True
    compact_stale_tools: bool = True
    ollama_base_url: str = ""
    ollama_fallback_model: str = "qwen2.5-coder:7b"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_site_url: str = "http://localhost:4000"
    openrouter_app_name: str = "orp-gateway"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    otel_enabled: bool = False
    otel_service_name: str = "orp-gateway"
    profiles_path: Path = DEFAULT_PROFILES_PATH
    data_dir: Path = Field(default_factory=default_data_dir)
    db_path: Path = Field(default_factory=default_db_path)
    usage_log_path: Path = Field(default_factory=default_usage_log_path)


class ProfileConfig(BaseModel):
    """Routing configuration for a virtual model profile."""

    description: str = ""
    model: str
    allowed_models: list[str] = Field(default_factory=list)
    fallbacks: list[str] = Field(default_factory=list)
    max_tokens: int = 4096
    prompt_caching: bool = False
    allow_params: list[str] = Field(default_factory=list)
    deny_params: list[str] = Field(default_factory=list)
    provider: dict[str, Any] = Field(default_factory=dict)
    paid: bool = True
    bandit_rerank: bool = False


def load_profiles(path: Path | None = None) -> dict[str, ProfileConfig]:
    """Load virtual model profiles from YAML."""
    target = path if path is not None else DEFAULT_PROFILES_PATH
    if not target.exists():
        return {}
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    profiles_raw = raw.get("profiles", {})
    return {name: ProfileConfig(**cfg) for name, cfg in profiles_raw.items()}


def save_profile_update(
    role: str,
    *,
    model: str | None = None,
    fallbacks: list[str] | None = None,
    max_tokens: int | None = None,
    prompt_caching: bool | None = None,
    path: Path | None = None,
) -> dict[str, ProfileConfig]:
    """Update a virtual profile in profiles.yaml and return the reloaded profile map."""
    target = path if path is not None else DEFAULT_PROFILES_PATH
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) if target.exists() else {}
    raw = raw if isinstance(raw, dict) else {}
    profiles_raw = raw.setdefault("profiles", {})
    if role not in profiles_raw or not isinstance(profiles_raw[role], dict):
        raise ValueError(f"Unknown profile '{role}'")

    entry = dict(profiles_raw[role])
    if model is not None:
        cleaned_model = model.strip()
        if not cleaned_model:
            raise ValueError("Primary model cannot be empty")
        entry["model"] = cleaned_model
    if fallbacks is not None:
        entry["fallbacks"] = [str(f).strip() for f in fallbacks if str(f).strip()][:8]
    if max_tokens is not None:
        if not (64 <= max_tokens <= 32768):
            raise ValueError("max_tokens must be between 64 and 32768")
        entry["max_tokens"] = int(max_tokens)
    if prompt_caching is not None:
        entry["prompt_caching"] = bool(prompt_caching)

    profiles_raw[role] = entry
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return load_profiles(target)


def persist_env_updates(updates: dict[str, str], env_path: Path | None = None) -> None:
    """Safely update or append key=value pairs in .env while preserving other lines."""
    target = env_path if env_path is not None else (BASE_DIR / ".env")
    lines = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(line)
    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")
    target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def load_env_into_environ(env_path: Path | None = None) -> None:
    """Populate os.environ from .env for dynamic keys without overriding explicit env vars."""
    target = env_path if env_path is not None else (BASE_DIR / ".env")
    if not target.exists():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)
    for new_k, old_k in (
        ("CVSTHRA_GATEWAY_API_KEY", "GATEWAY_API_KEY"),
        ("CVSTHRA_DEBUG", "ORP_DEBUG"),
        ("CVSTHRA_OTEL_ENABLED", "ORP_OTEL_ENABLED"),
        ("CVSTHRA_OTEL_SERVICE_NAME", "ORP_OTEL_SERVICE_NAME"),
    ):
        resolved = resolve_compat_env(new_k, old_k)
        if resolved is not None:
            os.environ[old_k] = resolved


DEFAULT_GATEWAY_API_KEY = "local-dev-key-change-me"


def _read_regular_token_file(token_path: Path, *, retries: int = 5) -> str:
    """Read token_path safely without following symlinks and requiring a regular file."""
    for attempt in range(retries):
        if token_path.is_symlink():
            raise ValueError(f"Refusing to read symlinked gateway token path: {token_path}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(token_path, flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Refusing non-regular gateway token file: {token_path}")
            with os.fdopen(fd, "r", encoding="utf-8") as fh:
                val = fh.read().strip()
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        if val or attempt == retries - 1:
            return val
        time.sleep(0.01)
    return ""


def ensure_gateway_api_key(data_dir: Path, configured_key: str) -> str:
    """Return configured gateway key, or atomically provision a 0600 cvsthra_gw_ token.

    Writes to a unique temp file, flushes/fsyncs, and uses atomic os.link() on POSIX
    and NTFS so concurrent readers never observe an empty or partial token. Falls back
    to O_CREAT | O_EXCL only if hardlinks are unsupported. On Windows, 0o600 sets only
    the read-only bit; inherited parent-directory NTFS ACLs govern user isolation.
    """
    trimmed = configured_key.strip()
    if trimmed and trimmed != DEFAULT_GATEWAY_API_KEY:
        return trimmed

    token_path = data_dir / ".gateway_token"
    if token_path.is_symlink():
        raise ValueError(f"Refusing symlinked gateway token path: {token_path}")
    if token_path.exists():
        existing = _read_regular_token_file(token_path)
        if existing:
            return existing

    data_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(data_dir, 0o700)
        except OSError:
            pass

    token = f"cvsthra_gw_{secrets.token_urlsafe(32)}"
    tmp_path = data_dir / f".gateway_token.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{token}\n")
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        try:
            os.link(tmp_path, token_path)
            return token
        except FileExistsError:
            existing = _read_regular_token_file(token_path)
            if existing:
                return existing
            raise
        except OSError:
            pass
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass

    fallback_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(token_path, fallback_flags, 0o600)
    except FileExistsError:
        existing = _read_regular_token_file(token_path)
        if existing:
            return existing
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"{token}\n")
        fh.flush()
        os.fsync(fh.fileno())
    return token
