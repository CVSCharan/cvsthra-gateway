"""Provider intelligence foundation: capabilities, credential refs, sync, and quota/health."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from src import custom_providers, db
from src.config import Settings

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_KEYCHAIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,127}$")
_DENIED_ENV_VARS = frozenset(
    {
        "GATEWAY_API_KEY",
        "CVSTHRA_GATEWAY_API_KEY",
        "DATABASE_URL",
        "DIRECT_DATABASE_URL",
        "JWT_SECRET",
        "ORP_MASTER_KEY",
        "CVSTHRA_MASTER_KEY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "GITHUB_CLIENT_SECRET",
        "GOOGLE_CLIENT_SECRET",
        "IP_HASH_SALT",
        "AWS_SECRET_ACCESS_KEY",
    }
)
_ALLOWED_ENV_EXACT = frozenset(
    {
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "TEST_API_KEY",
        "TEST_PROVIDER_KEY",
        "TRI_KEY",
        "MANUAL_KEY",
    }
)
_ALLOWED_ENV_PREFIXES = ("ORP_PROVIDER_", "CVSTHRA_PROVIDER_")

VALID_CONFIDENCE = {"verified", "estimated", "manual"}
VALID_WINDOWS = {"5h", "daily", "weekly", "monthly"}
VALID_HEALTH = {"healthy", "degraded", "cooldown", "auth_error", "restricted"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mask_secret(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "••••"
    return f"{val[:4]}••••{val[-4:]}"


def _tri_to_int(val: bool | None) -> int | None:
    if val is None:
        return None
    return 1 if val else 0


def _int_to_tri(val: int | None) -> bool | None:
    if val is None:
        return None
    return bool(int(val))


class CapabilityMatrix(BaseModel):
    """Tri-state capability contract (True=supported, False=unsupported, None=unknown)."""

    model_config = ConfigDict(extra="forbid")

    supports_streaming: bool | None = None
    supports_tools: bool | None = None
    supports_structured_output: bool | None = None
    supports_vision: bool | None = None
    supports_usage_api: bool | None = None
    supports_quota_windows: bool | None = None
    supports_cancellation: bool | None = None
    provenance: str = "unknown"
    observed_at: str | None = None


class CredentialResolution(BaseModel):
    """Sanitized credential lookup result (never carries raw secret values)."""

    model_config = ConfigDict(extra="forbid")

    scheme: Literal["env", "keychain", "none"]
    reference: str
    present: bool
    masked_hint: str = ""
    reason: str | None = None


class UsageObservation(BaseModel):
    """Quota/usage window observation preserving confidence and NULL unknown remaining."""

    model_config = ConfigDict(extra="forbid")

    window_type: Literal["5h", "daily", "weekly", "monthly"]
    used: float | None = Field(default=None, ge=0.0)
    limit_value: float | None = Field(default=None, ge=0.0)
    remaining_value: float | None = Field(default=None, ge=0.0)
    rpm_limit: int | None = Field(default=None, ge=0)
    rpd_limit: int | None = Field(default=None, ge=0)
    resets_at: str | None = None
    reset_timezone: str | None = None
    confidence: Literal["verified", "estimated", "manual"]
    source_provenance: str = "unknown"
    observed_at: str


class HealthObservation(BaseModel):
    """Provider account health and cooldown state."""

    model_config = ConfigDict(extra="forbid")

    health_status: Literal["healthy", "degraded", "cooldown", "auth_error", "restricted"]
    last_success_at: str | None = None
    last_failure_at: str | None = None
    cooldown_until: str | None = None
    last_error_code: int | None = None
    last_failure_scope: str | None = None
    updated_at: str


class ProviderAccountRecord(BaseModel):
    """Sanitized account view returned by APIs (no raw secrets)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    provider: str
    auth_type: str
    billing_class: str
    label: str
    priority: int
    status: str
    requires_payment_method: bool
    expires_at: str | None = None
    credential_ref: str
    credential_present: bool
    credential_hint: str = ""
    source: str
    health: HealthObservation | None = None
    capabilities: CapabilityMatrix = Field(default_factory=CapabilityMatrix)
    usage_windows: list[UsageObservation] = Field(default_factory=list)
    created_at: str
    updated_at: str


def parse_credential_ref(credential_ref: str) -> tuple[Literal["env", "keychain", "none"], str]:
    """Validate and parse a credential_ref against the strict scheme allowlist."""
    ref = credential_ref.strip()
    if ref == "none:ollama":
        return "none", "ollama"
    if ref.startswith("env:"):
        env_name = ref[4:]
        if not _ENV_NAME_RE.fullmatch(env_name):
            raise ValueError(f"Invalid env credential reference: {env_name!r}")
        if env_name in _DENIED_ENV_VARS or (
            env_name not in _ALLOWED_ENV_EXACT and not env_name.startswith(_ALLOWED_ENV_PREFIXES)
        ):
            raise ValueError(f"Unauthorized env credential reference: {env_name!r}")
        return "env", env_name
    if ref.startswith("keychain:"):
        key_id = ref[9:]
        if not _KEYCHAIN_ID_RE.fullmatch(key_id):
            raise ValueError(f"Invalid keychain credential reference: {key_id!r}")
        return "keychain", key_id
    raise ValueError(f"Unsupported credential reference scheme: {ref.split(':', 1)[0]!r}")


def resolve_credential(
    credential_ref: str,
    *,
    keychain_lookup: Callable[[str], str | None] | None = None,
) -> CredentialResolution:
    """Resolve credential presence safely without returning or logging raw secrets."""
    scheme, target = parse_credential_ref(credential_ref)
    if scheme == "none":
        return CredentialResolution(
            scheme="none",
            reference=credential_ref,
            present=True,
            masked_hint="local",
        )
    if scheme == "env":
        raw = os.environ.get(target, "").strip()
        if not raw:
            return CredentialResolution(
                scheme="env",
                reference=credential_ref,
                present=False,
                reason=f"Environment variable {target} is unset or empty",
            )
        return CredentialResolution(
            scheme="env",
            reference=credential_ref,
            present=True,
            masked_hint=_mask_secret(raw),
        )
    raw_kc = (keychain_lookup(target) or "").strip() if keychain_lookup else ""
    if not raw_kc:
        return CredentialResolution(
            scheme="keychain",
            reference=credential_ref,
            present=False,
            reason=f"Keychain entry {target} is not configured",
        )
    return CredentialResolution(
        scheme="keychain",
        reference=credential_ref,
        present=True,
        masked_hint=_mask_secret(raw_kc),
    )


def _upsert_account_row(
    conn,
    *,
    account_id: str,
    provider: str,
    auth_type: str,
    billing_class: str,
    label: str,
    priority: int,
    status: str,
    credential_ref: str,
    source: str,
    now_iso: str,
) -> None:
    parse_credential_ref(credential_ref)
    conn.execute(
        """
        INSERT INTO provider_accounts (
            id, provider, auth_type, billing_class, label, priority, status,
            requires_payment_method, expires_at, credential_ref, source, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            provider = excluded.provider,
            credential_ref = excluded.credential_ref,
            updated_at = excluded.updated_at
        """,
        (
            account_id,
            provider,
            auth_type,
            billing_class,
            label,
            priority,
            status,
            credential_ref,
            source,
            now_iso,
            now_iso,
        ),
    )


def sync_provider_accounts(db_path: Path, settings: Settings) -> dict[str, int]:
    """Idempotently sync OPENROUTER_API_KEY, OLLAMA_BASE_URL, and providers.json."""
    db.init_db(db_path)
    now_iso = _utc_now()
    synced = 0

    with db.get_connection(db_path) as conn:
        if settings.openrouter_api_key.strip() or os.environ.get("OPENROUTER_API_KEY", "").strip():
            _upsert_account_row(
                conn,
                account_id="openrouter:default",
                provider="openrouter",
                auth_type="api_key",
                billing_class="byok",
                label="OpenRouter (default)",
                priority=100,
                status="active",
                credential_ref="env:OPENROUTER_API_KEY",
                source="env",
                now_iso=now_iso,
            )
            upsert_capabilities(
                db_path,
                "openrouter:default",
                CapabilityMatrix(
                    supports_streaming=True,
                    supports_tools=True,
                    supports_structured_output=True,
                    supports_vision=None,
                    supports_usage_api=True,
                    supports_quota_windows=False,
                    supports_cancellation=True,
                    provenance="sync:openrouter_default",
                    observed_at=now_iso,
                ),
                conn=conn,
            )
            synced += 1

        if settings.ollama_base_url.strip():
            _upsert_account_row(
                conn,
                account_id="ollama:local",
                provider="ollama",
                auth_type="cli_session",
                billing_class="local_inference",
                label="Ollama (local)",
                priority=50,
                status="active",
                credential_ref="none:ollama",
                source="env",
                now_iso=now_iso,
            )
            upsert_capabilities(
                db_path,
                "ollama:local",
                CapabilityMatrix(
                    supports_streaming=True,
                    supports_tools=None,
                    supports_structured_output=None,
                    supports_vision=None,
                    supports_usage_api=False,
                    supports_quota_windows=False,
                    supports_cancellation=True,
                    provenance="sync:ollama_local",
                    observed_at=now_iso,
                ),
                conn=conn,
            )
            synced += 1

        for raw in custom_providers._read_raw_registry(settings):
            pid = str(raw.get("id") or "").strip()
            if not pid:
                continue
            key_env = str(raw.get("key_env") or custom_providers._key_env_name(pid)).strip()
            cred_ref = f"env:{key_env}"
            parse_credential_ref(cred_ref)
            acct_id = f"custom:{pid}"
            _upsert_account_row(
                conn,
                account_id=acct_id,
                provider=pid,
                auth_type="api_key",
                billing_class="byok",
                label=str(raw.get("name") or pid),
                priority=120,
                status="active",
                credential_ref=cred_ref,
                source="providers_json",
                now_iso=now_iso,
            )
            upsert_capabilities(
                db_path,
                acct_id,
                CapabilityMatrix(
                    supports_streaming=True,
                    supports_tools=None,
                    supports_structured_output=None,
                    supports_vision=None,
                    supports_usage_api=False,
                    supports_quota_windows=False,
                    supports_cancellation=None,
                    provenance="sync:providers_json",
                    observed_at=now_iso,
                ),
                conn=conn,
            )
            synced += 1

    return {"synced": synced}


def upsert_capabilities(
    db_path: Path,
    account_id: str,
    caps: CapabilityMatrix,
    *,
    conn=None,
) -> None:
    """Store tri-state capabilities for an account without conflating None with False."""
    now_iso = _utc_now()
    sql = """
        INSERT INTO provider_account_capabilities (
            account_id, supports_streaming, supports_tools, supports_structured_output,
            supports_vision, supports_usage_api, supports_quota_windows, supports_cancellation,
            provenance, observed_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(account_id) DO UPDATE SET
            supports_streaming = excluded.supports_streaming,
            supports_tools = excluded.supports_tools,
            supports_structured_output = excluded.supports_structured_output,
            supports_vision = excluded.supports_vision,
            supports_usage_api = excluded.supports_usage_api,
            supports_quota_windows = excluded.supports_quota_windows,
            supports_cancellation = excluded.supports_cancellation,
            provenance = excluded.provenance,
            observed_at = excluded.observed_at,
            updated_at = excluded.updated_at
    """
    params = (
        account_id,
        _tri_to_int(caps.supports_streaming),
        _tri_to_int(caps.supports_tools),
        _tri_to_int(caps.supports_structured_output),
        _tri_to_int(caps.supports_vision),
        _tri_to_int(caps.supports_usage_api),
        _tri_to_int(caps.supports_quota_windows),
        _tri_to_int(caps.supports_cancellation),
        caps.provenance,
        caps.observed_at or now_iso,
        now_iso,
    )
    if conn is not None:
        conn.execute(sql, params)
        return
    with db.get_connection(db_path) as own_conn:
        own_conn.execute(sql, params)


def record_health_observation(
    db_path: Path,
    account_id: str,
    health: HealthObservation,
) -> None:
    """Persist health and cooldown observations for an account."""
    with db.get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO provider_account_health (
                account_id, health_status, last_success_at, last_failure_at,
                cooldown_until, last_error_code, last_failure_scope, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                health_status = excluded.health_status,
                last_success_at = COALESCE(
                    excluded.last_success_at, provider_account_health.last_success_at
                ),
                last_failure_at = COALESCE(
                    excluded.last_failure_at, provider_account_health.last_failure_at
                ),
                cooldown_until = excluded.cooldown_until,
                last_error_code = excluded.last_error_code,
                last_failure_scope = excluded.last_failure_scope,
                updated_at = excluded.updated_at
            """,
            (
                account_id,
                health.health_status,
                health.last_success_at,
                health.last_failure_at,
                health.cooldown_until,
                health.last_error_code,
                health.last_failure_scope,
                health.updated_at,
            ),
        )


def record_usage_observation(
    db_path: Path,
    account_id: str,
    usage: UsageObservation,
) -> None:
    """Persist quota window observation, keeping unknown remaining_value as NULL."""
    with db.get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO provider_account_usage (
                account_id, window_type, used, limit_value, remaining_value,
                rpm_limit, rpd_limit, resets_at, reset_timezone,
                confidence, source_provenance, observed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, window_type) DO UPDATE SET
                used = excluded.used,
                limit_value = excluded.limit_value,
                remaining_value = excluded.remaining_value,
                rpm_limit = excluded.rpm_limit,
                rpd_limit = excluded.rpd_limit,
                resets_at = excluded.resets_at,
                reset_timezone = excluded.reset_timezone,
                confidence = excluded.confidence,
                source_provenance = excluded.source_provenance,
                observed_at = excluded.observed_at
            """,
            (
                account_id,
                usage.window_type,
                usage.used,
                usage.limit_value,
                usage.remaining_value,
                usage.rpm_limit,
                usage.rpd_limit,
                usage.resets_at,
                usage.reset_timezone,
                usage.confidence,
                usage.source_provenance,
                usage.observed_at,
            ),
        )


def list_provider_accounts_sanitized(db_path: Path) -> list[ProviderAccountRecord]:
    """Return all provider accounts with tri-state capabilities, health, and masked credentials."""
    db.init_db(db_path)
    with db.get_connection(db_path) as conn:
        acct_rows = conn.execute(
            "SELECT * FROM provider_accounts ORDER BY priority ASC, id ASC"
        ).fetchall()
        health_rows = {
            r["account_id"]: r
            for r in conn.execute("SELECT * FROM provider_account_health").fetchall()
        }
        cap_rows = {
            r["account_id"]: r
            for r in conn.execute("SELECT * FROM provider_account_capabilities").fetchall()
        }
        usage_by_acct: dict[str, list[UsageObservation]] = {}
        for u in conn.execute(
            "SELECT * FROM provider_account_usage ORDER BY window_type ASC"
        ).fetchall():
            usage_by_acct.setdefault(u["account_id"], []).append(
                UsageObservation(
                    window_type=u["window_type"],
                    used=u["used"],
                    limit_value=u["limit_value"],
                    remaining_value=u["remaining_value"],
                    rpm_limit=u["rpm_limit"],
                    rpd_limit=u["rpd_limit"],
                    resets_at=u["resets_at"],
                    reset_timezone=u["reset_timezone"],
                    confidence=u["confidence"],
                    source_provenance=u["source_provenance"],
                    observed_at=u["observed_at"],
                )
            )

    records: list[ProviderAccountRecord] = []
    for row in acct_rows:
        aid = str(row["id"])
        cred = resolve_credential(str(row["credential_ref"]))
        h = health_rows.get(aid)
        c = cap_rows.get(aid)
        records.append(
            ProviderAccountRecord(
                id=aid,
                provider=str(row["provider"]),
                auth_type=str(row["auth_type"]),
                billing_class=str(row["billing_class"]),
                label=str(row["label"]),
                priority=int(row["priority"]),
                status=str(row["status"]),
                requires_payment_method=bool(row["requires_payment_method"]),
                expires_at=row["expires_at"],
                credential_ref=str(row["credential_ref"]),
                credential_present=cred.present,
                credential_hint=cred.masked_hint,
                source=str(row["source"]),
                health=(
                    HealthObservation(
                        health_status=h["health_status"],
                        last_success_at=h["last_success_at"],
                        last_failure_at=h["last_failure_at"],
                        cooldown_until=h["cooldown_until"],
                        last_error_code=h["last_error_code"],
                        last_failure_scope=h["last_failure_scope"],
                        updated_at=h["updated_at"],
                    )
                    if h is not None
                    else None
                ),
                capabilities=(
                    CapabilityMatrix(
                        supports_streaming=_int_to_tri(c["supports_streaming"]),
                        supports_tools=_int_to_tri(c["supports_tools"]),
                        supports_structured_output=_int_to_tri(c["supports_structured_output"]),
                        supports_vision=_int_to_tri(c["supports_vision"]),
                        supports_usage_api=_int_to_tri(c["supports_usage_api"]),
                        supports_quota_windows=_int_to_tri(c["supports_quota_windows"]),
                        supports_cancellation=_int_to_tri(c["supports_cancellation"]),
                        provenance=str(c["provenance"]),
                        observed_at=c["observed_at"],
                    )
                    if c is not None
                    else CapabilityMatrix()
                ),
                usage_windows=usage_by_acct.get(aid, []),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )
    return records
