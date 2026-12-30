"""Phase 1C (1C-01): Quota intelligence, promo credit expiry tracking & Model Benchmark Lab."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict

from src import db
from src.config import Settings

_WINDOW_DURATIONS_HOURS: dict[str, float] = {
    "5h": 5.0,
    "daily": 24.0,
    "weekly": 168.0,
    "monthly": 720.0,
}


def _utc_now(now: datetime | None = None) -> datetime:
    if now is not None:
        return now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not ts.strip():
        return None
    try:
        parsed = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        return (
            parsed.astimezone(timezone.utc)
            if parsed.tzinfo
            else parsed.replace(tzinfo=timezone.utc)
        )
    except ValueError:
        return None


class PromoExpiryAlert(BaseModel):
    """Sanitized promotional credit / free-trial expiry status for a provider account."""

    model_config = ConfigDict(extra="forbid")

    account_id: str
    provider: str
    label: str
    billing_class: str
    expires_at: str
    severity: Literal["expired", "expiring_soon", "healthy", "invalid_timestamp"]
    hours_remaining: float | None = None
    days_remaining: float | None = None
    remaining_value: float | None = None


class QuotaForecast(BaseModel):
    """Quota burn-rate and exhaustion forecast per provider account usage window."""

    model_config = ConfigDict(extra="forbid")

    account_id: str
    provider: str
    label: str
    window_type: Literal["5h", "daily", "weekly", "monthly"]
    used: float | None = None
    limit_value: float | None = None
    remaining_value: float | None = None
    utilization_ratio: float | None = None
    burn_rate_per_hour: float | None = None
    estimated_hours_to_exhaustion: float | None = None
    projected_exhaustion_before_reset: bool | None = None
    resets_at: str | None = None
    confidence: Literal["verified", "estimated", "manual"]
    observed_at: str


class QuotaIntelligenceReport(BaseModel):
    """Combined quota intelligence & promo expiry report (zero raw credentials)."""

    model_config = ConfigDict(extra="forbid")

    generated_at: str
    warn_within_days: int
    expired_count: int
    expiring_soon_count: int
    at_risk_windows: int
    expiry_alerts: list[PromoExpiryAlert]
    forecasts: list[QuotaForecast]


def evaluate_promo_expiry_alerts(
    db_path: Path,
    *,
    warn_within_days: int = 7,
    now: datetime | None = None,
) -> list[PromoExpiryAlert]:
    """Evaluate active provider accounts with expires_at for expired or soon-to-expire credits."""
    db.init_db(db_path)
    ref_now = _utc_now(now)
    alerts: list[PromoExpiryAlert] = []
    with db.get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT pa.id, pa.provider, pa.label, pa.billing_class, pa.expires_at,
                   (
                       SELECT pau.remaining_value
                       FROM provider_account_usage pau
                       WHERE pau.account_id = pa.id
                       ORDER BY pau.observed_at DESC
                       LIMIT 1
                   ) AS latest_remaining
            FROM provider_accounts pa
            WHERE pa.status = 'active'
              AND pa.expires_at IS NOT NULL
              AND TRIM(pa.expires_at) != ''
            ORDER BY pa.expires_at ASC, pa.id ASC
            """
        ).fetchall()

    for row in rows:
        raw_exp = str(row["expires_at"])
        exp_dt = _parse_iso(raw_exp)
        rem_val = float(row["latest_remaining"]) if row["latest_remaining"] is not None else None
        if exp_dt is None:
            alerts.append(
                PromoExpiryAlert(
                    account_id=str(row["id"]),
                    provider=str(row["provider"]),
                    label=str(row["label"]),
                    billing_class=str(row["billing_class"]),
                    expires_at=raw_exp,
                    severity="invalid_timestamp",
                    remaining_value=rem_val,
                )
            )
            continue

        hours_rem = (exp_dt - ref_now).total_seconds() / 3600.0
        days_rem = hours_rem / 24.0
        if hours_rem <= 0.0:
            severity: Literal["expired", "expiring_soon", "healthy"] = "expired"
        elif hours_rem <= float(warn_within_days) * 24.0:
            severity = "expiring_soon"
        else:
            severity = "healthy"

        alerts.append(
            PromoExpiryAlert(
                account_id=str(row["id"]),
                provider=str(row["provider"]),
                label=str(row["label"]),
                billing_class=str(row["billing_class"]),
                expires_at=raw_exp,
                severity=severity,
                hours_remaining=round(hours_rem, 2),
                days_remaining=round(days_rem, 2),
                remaining_value=rem_val,
            )
        )
    return alerts


def forecast_quota_exhaustion(
    db_path: Path,
    *,
    now: datetime | None = None,
) -> list[QuotaForecast]:
    """Compute utilization, burn rate, and projected pre-reset exhaustion per usage window."""
    db.init_db(db_path)
    ref_now = _utc_now(now)
    forecasts: list[QuotaForecast] = []
    with db.get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT pa.id AS account_id, pa.provider, pa.label,
                   pau.window_type, pau.used, pau.limit_value, pau.remaining_value,
                   pau.resets_at, pau.confidence, pau.observed_at
            FROM provider_account_usage pau
            JOIN provider_accounts pa ON pa.id = pau.account_id
            WHERE pa.status = 'active'
            ORDER BY pa.priority ASC, pa.id ASC, pau.window_type ASC
            """
        ).fetchall()

    for row in rows:
        wtype = str(row["window_type"])
        used = float(row["used"]) if row["used"] is not None else None
        limit_val = float(row["limit_value"]) if row["limit_value"] is not None else None
        rem_val = float(row["remaining_value"]) if row["remaining_value"] is not None else None
        if rem_val is None and used is not None and limit_val is not None:
            rem_val = max(0.0, limit_val - used)

        utilization: float | None = None
        if used is not None and limit_val is not None and limit_val > 0.0:
            utilization = round(used / limit_val, 4)

        burn_rate: float | None = None
        hours_to_exhaustion: float | None = None
        exhaust_before_reset: bool | None = None

        window_hours = _WINDOW_DURATIONS_HOURS.get(wtype, 24.0)
        resets_dt = _parse_iso(row["resets_at"])
        obs_dt = _parse_iso(row["observed_at"])
        is_stale_or_invalid = obs_dt is None or (
            (ref_now - obs_dt).total_seconds() > (window_hours * 2.0 * 3600.0)
        )

        if not is_stale_or_invalid and obs_dt is not None and used is not None and used > 0.0:
            if resets_dt is not None:
                window_start = resets_dt.timestamp() - (window_hours * 3600.0)
                elapsed_hours = max(0.25, (obs_dt.timestamp() - window_start) / 3600.0)
            else:
                elapsed_hours = max(0.25, min(window_hours, window_hours * 0.5))
            burn_rate = round(used / elapsed_hours, 4)

            if rem_val is not None and burn_rate > 0.0:
                hours_to_exhaustion = round(rem_val / burn_rate, 2)
                if resets_dt is not None:
                    hours_until_reset = max(0.0, (resets_dt - ref_now).total_seconds() / 3600.0)
                    exhaust_before_reset = hours_to_exhaustion < hours_until_reset
                else:
                    exhaust_before_reset = hours_to_exhaustion < window_hours

        forecasts.append(
            QuotaForecast(
                account_id=str(row["account_id"]),
                provider=str(row["provider"]),
                label=str(row["label"]),
                window_type=wtype,  # type: ignore[arg-type]
                used=used,
                limit_value=limit_val,
                remaining_value=rem_val,
                utilization_ratio=utilization,
                burn_rate_per_hour=burn_rate,
                estimated_hours_to_exhaustion=hours_to_exhaustion,
                projected_exhaustion_before_reset=exhaust_before_reset,
                resets_at=row["resets_at"],
                confidence=str(row["confidence"]),  # type: ignore[arg-type]
                observed_at=str(row["observed_at"]),
            )
        )
    return forecasts


def get_quota_intelligence_summary(
    db_path: Path,
    *,
    warn_within_days: int = 7,
    now: datetime | None = None,
) -> QuotaIntelligenceReport:
    """Return combined promo credit expiry alerts and quota exhaustion forecasts."""
    ref_now = _utc_now(now)
    alerts = evaluate_promo_expiry_alerts(db_path, warn_within_days=warn_within_days, now=ref_now)
    forecasts = forecast_quota_exhaustion(db_path, now=ref_now)
    return QuotaIntelligenceReport(
        generated_at=ref_now.isoformat(),
        warn_within_days=warn_within_days,
        expired_count=sum(1 for a in alerts if a.severity == "expired"),
        expiring_soon_count=sum(1 for a in alerts if a.severity == "expiring_soon"),
        at_risk_windows=sum(1 for f in forecasts if f.projected_exhaustion_before_reset is True),
        expiry_alerts=alerts,
        forecasts=forecasts,
    )


# ---------------------------------------------------------------------------
# Model Benchmark Lab Harness
# ---------------------------------------------------------------------------


class BenchmarkCase(BaseModel):
    """Single deterministic benchmark case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: Literal["tool_calling", "structured_json", "code_patch", "reasoning"]
    payload: dict[str, Any]


class BenchmarkCaseResult(BaseModel):
    """Per-case benchmark execution result."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: Literal["tool_calling", "structured_json", "code_patch", "reasoning"]
    passed: bool
    latency_ms: float
    cost_usd: float | None = None
    detail: str


class BenchmarkRunResult(BaseModel):
    """Aggregated Model Benchmark Lab run result persisted to SQLite."""

    model_config = ConfigDict(extra="forbid")

    id: int | None = None
    suite_name: str
    model_id: str
    provider_account_id: str | None = None
    execution_mode: Literal["fixture_mock", "live_provider"] = "fixture_mock"
    total_cases: int
    passed_cases: int
    pass_rate: float
    tool_call_accuracy: float | None = None
    avg_latency_ms: float
    p95_latency_ms: float
    total_cost_usd: float | None = None
    cost_per_success_usd: float | None = None
    cases: list[BenchmarkCaseResult]
    created_at: str


class BenchmarkRunSummary(BaseModel):
    """Compact benchmark run summary without per-case payload bloat."""

    model_config = ConfigDict(extra="forbid")

    id: int
    suite_name: str
    model_id: str
    provider_account_id: str | None = None
    execution_mode: Literal["fixture_mock", "live_provider"] = "fixture_mock"
    total_cases: int
    passed_cases: int
    pass_rate: float
    tool_call_accuracy: float | None = None
    avg_latency_ms: float
    p95_latency_ms: float
    total_cost_usd: float | None = None
    cost_per_success_usd: float | None = None
    created_at: str


class BenchmarkLeaderboardEntry(BaseModel):
    """Model-level benchmark aggregation for routing intelligence."""

    model_config = ConfigDict(extra="forbid")

    model_id: str
    runs_count: int
    latest_pass_rate: float
    best_pass_rate: float
    latest_tool_call_accuracy: float | None = None
    avg_latency_ms: float
    avg_cost_per_success_usd: float | None = None
    last_run_at: str


DEFAULT_BENCHMARK_CASES: list[BenchmarkCase] = [
    BenchmarkCase(
        case_id="bench-tool-read-file",
        category="tool_calling",
        payload={
            "messages": [{"role": "user", "content": "Read src/config.py using read_file."}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "description": "Read a workspace file",
                        "parameters": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                }
            ],
        },
    ),
    BenchmarkCase(
        case_id="bench-json-schema",
        category="structured_json",
        payload={
            "messages": [
                {
                    "role": "user",
                    "content": 'Return only valid JSON: {"status":"ok","count":2}',
                }
            ],
            "response_format": {"type": "json_object"},
        },
    ),
    BenchmarkCase(
        case_id="bench-code-patch",
        category="code_patch",
        payload={
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "Fix `def multiply(a, b): return a + b` to multiply. "
                        "Reply with only the corrected Python function."
                    ),
                }
            ]
        },
    ),
    BenchmarkCase(
        case_id="bench-reasoning-math",
        category="reasoning",
        payload={
            "messages": [
                {
                    "role": "user",
                    "content": "What is (14 * 3) + 5? Reply with the integer only.",
                }
            ]
        },
    ),
]


def _extract_message(data: dict[str, Any]) -> dict[str, Any]:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return {}
    msg = choices[0].get("message")
    return msg if isinstance(msg, dict) else {}


def _evaluate_case(case: BenchmarkCase, response_data: dict[str, Any]) -> tuple[bool, str]:
    msg = _extract_message(response_data)
    content = str(msg.get("content") or "")

    if case.category == "tool_calling":
        tcs = msg.get("tool_calls") or []
        if not tcs or not isinstance(tcs[0], dict):
            return False, "missing tool_calls"
        fn = tcs[0].get("function") or {}
        if fn.get("name") != "read_file":
            return False, f"unexpected tool {fn.get('name')!r}"
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                parsed_args = json.loads(raw_args)
            except json.JSONDecodeError:
                return False, "invalid tool arguments JSON"
        elif isinstance(raw_args, dict):
            parsed_args = raw_args
        else:
            return False, "missing tool arguments"
        if not isinstance(parsed_args, dict) or not parsed_args.get("path"):
            return False, "missing required 'path' argument"
        return True, "valid tool call"

    if case.category == "structured_json":
        try:
            parsed = json.loads(content)
            if (
                isinstance(parsed, dict)
                and parsed.get("status") == "ok"
                and parsed.get("count") == 2
            ):
                return True, "valid JSON payload"
            return False, "JSON mismatch"
        except Exception:
            return False, "invalid JSON content"

    if case.category == "code_patch":
        if "def multiply" in content and ("a * b" in content or "a*b" in content):
            return True, "valid code patch"
        return False, "patch did not multiply a and b"

    if case.category == "reasoning":
        if "47" in content:
            return True, "exact answer 47"
        return False, "expected 47"

    return False, "unsupported category"


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[idx], 2)


def run_benchmark_suite(
    model_id: str,
    settings: Settings,
    *,
    provider_account_id: str | None = None,
    suite_name: str = "core-v1",
    cases: list[BenchmarkCase] | None = None,
    transport: httpx.BaseTransport | None = None,
    allow_paid: bool = False,
) -> BenchmarkRunResult:
    """Execute deterministic benchmark cases, score quality/latency/cost, and persist to SQLite."""
    db.init_db(settings.db_path)
    selected_cases = cases or DEFAULT_BENCHMARK_CASES
    if not selected_cases:
        raise ValueError("Benchmark suite must contain at least one case.")

    execution_mode: Literal["fixture_mock", "live_provider"] = (
        "fixture_mock" if transport is not None else "live_provider"
    )
    if execution_mode == "live_provider" and not model_id.endswith(":free") and not allow_paid:
        raise PermissionError(
            f"Live benchmark for non-free model {model_id!r} requires explicit allow_paid=True"
        )

    if not settings.openrouter_api_key or settings.openrouter_api_key.startswith(
        "sk-or-v1-replace"
    ):
        if transport is None:
            raise RuntimeError("OPENROUTER_API_KEY is not configured in .env")

    url = f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.openrouter_api_key or 'test-key'}",
        "Content-Type": "application/json",
        "HTTP-Referer": settings.openrouter_site_url,
        "X-Title": settings.openrouter_app_name,
    }

    case_results: list[BenchmarkCaseResult] = []
    latencies: list[float] = []
    known_costs: list[float] = []
    all_costs_known = True

    with httpx.Client(timeout=30.0, transport=transport) as client:
        for case in selected_cases:
            t0 = time.perf_counter()
            cost_usd: float | None = None
            passed = False
            detail = ""
            try:
                resp = client.post(
                    url,
                    headers=headers,
                    json={"model": model_id, "max_tokens": 256, **case.payload},
                )
                resp.raise_for_status()
                data = resp.json()
                usage = data.get("usage") or {}
                if isinstance(usage, dict) and usage.get("cost") is not None:
                    cost_usd = round(max(0.0, float(usage["cost"])), 8)
                passed, detail = _evaluate_case(case, data)
            except Exception as exc:
                passed = False
                detail = f"error: {type(exc).__name__}"
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            latencies.append(latency_ms)
            if cost_usd is None:
                all_costs_known = False
            else:
                known_costs.append(cost_usd)
            case_results.append(
                BenchmarkCaseResult(
                    case_id=case.case_id,
                    category=case.category,
                    passed=passed,
                    latency_ms=latency_ms,
                    cost_usd=cost_usd,
                    detail=detail,
                )
            )

    total_cases = len(case_results)
    passed_cases = sum(1 for r in case_results if r.passed)
    pass_rate = round(passed_cases / total_cases, 4)

    tool_cases = [r for r in case_results if r.category == "tool_calling"]
    tool_acc: float | None = (
        round(sum(1 for r in tool_cases if r.passed) / len(tool_cases), 4) if tool_cases else None
    )

    avg_latency = round(sum(latencies) / total_cases, 2)
    p95_latency = _p95(latencies)
    total_cost_rounded: float | None = round(sum(known_costs), 8) if all_costs_known else None
    cost_per_success: float | None = (
        round(total_cost_rounded / passed_cases, 8)
        if total_cost_rounded is not None and passed_cases > 0
        else None
    )
    created_at = _utc_now().isoformat()
    meta_blob = json.dumps(
        {
            "execution_mode": execution_mode,
            "cost_known": all_costs_known,
            "cases": [c.model_dump() for c in case_results],
        }
    )

    with db.get_connection(settings.db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO benchmark_runs (
                suite_name, model_id, provider_account_id, total_cases, passed_cases,
                pass_rate, tool_call_accuracy, avg_latency_ms, p95_latency_ms,
                total_cost_usd, cost_per_success_usd, results_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                suite_name,
                model_id,
                provider_account_id,
                total_cases,
                passed_cases,
                pass_rate,
                tool_acc,
                avg_latency,
                p95_latency,
                total_cost_rounded if total_cost_rounded is not None else 0.0,
                cost_per_success,
                meta_blob,
                created_at,
            ),
        )
        run_id = int(cur.lastrowid) if cur.lastrowid is not None else None
        conn.commit()

    return BenchmarkRunResult(
        id=run_id,
        suite_name=suite_name,
        model_id=model_id,
        provider_account_id=provider_account_id,
        execution_mode=execution_mode,
        total_cases=total_cases,
        passed_cases=passed_cases,
        pass_rate=pass_rate,
        tool_call_accuracy=tool_acc,
        avg_latency_ms=avg_latency,
        p95_latency_ms=p95_latency,
        total_cost_usd=total_cost_rounded,
        cost_per_success_usd=cost_per_success,
        cases=case_results,
        created_at=created_at,
    )


def list_benchmark_runs(
    db_path: Path,
    *,
    model_id: str | None = None,
    suite_name: str | None = None,
    limit: int = 50,
) -> list[BenchmarkRunSummary]:
    """Return recent Model Benchmark Lab runs ordered newest first."""
    db.init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if model_id:
        clauses.append("model_id = ?")
        params.append(model_id)
    if suite_name:
        clauses.append("suite_name = ?")
        params.append(suite_name)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 200)))

    with db.get_connection(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT id, suite_name, model_id, provider_account_id, total_cases, passed_cases,
                   pass_rate, tool_call_accuracy, avg_latency_ms, p95_latency_ms,
                   total_cost_usd, cost_per_success_usd, results_json, created_at
            FROM benchmark_runs
            {where_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()

    summaries: list[BenchmarkRunSummary] = []
    for r in rows:
        exec_mode: Literal["fixture_mock", "live_provider"] = "fixture_mock"
        cost_known = True
        try:
            parsed_blob = json.loads(str(r["results_json"]))
            if isinstance(parsed_blob, dict):
                raw_mode = parsed_blob.get("execution_mode")
                if raw_mode in ("fixture_mock", "live_provider"):
                    exec_mode = raw_mode
                cost_known = bool(parsed_blob.get("cost_known", True))
        except Exception:
            pass
        summaries.append(
            BenchmarkRunSummary(
                id=int(r["id"]),
                suite_name=str(r["suite_name"]),
                model_id=str(r["model_id"]),
                provider_account_id=r["provider_account_id"],
                execution_mode=exec_mode,
                total_cases=int(r["total_cases"]),
                passed_cases=int(r["passed_cases"]),
                pass_rate=float(r["pass_rate"]),
                tool_call_accuracy=(
                    float(r["tool_call_accuracy"]) if r["tool_call_accuracy"] is not None else None
                ),
                avg_latency_ms=float(r["avg_latency_ms"]),
                p95_latency_ms=float(r["p95_latency_ms"]),
                total_cost_usd=float(r["total_cost_usd"]) if cost_known else None,
                cost_per_success_usd=(
                    float(r["cost_per_success_usd"])
                    if cost_known and r["cost_per_success_usd"] is not None
                    else None
                ),
                created_at=str(r["created_at"]),
            )
        )
    return summaries


def compare_benchmark_leaderboard(
    db_path: Path,
    *,
    suite_name: str | None = None,
) -> list[BenchmarkLeaderboardEntry]:
    """Aggregate benchmark performance per model ordered by latest_pass_rate & latency."""
    runs = list_benchmark_runs(db_path, suite_name=suite_name, limit=200)
    grouped: dict[str, list[BenchmarkRunSummary]] = {}
    for run in runs:
        grouped.setdefault(run.model_id, []).append(run)

    entries: list[BenchmarkLeaderboardEntry] = []
    for mid, m_runs in grouped.items():
        latest = m_runs[0]
        cost_vals = [r.cost_per_success_usd for r in m_runs if r.cost_per_success_usd is not None]
        entries.append(
            BenchmarkLeaderboardEntry(
                model_id=mid,
                runs_count=len(m_runs),
                latest_pass_rate=latest.pass_rate,
                best_pass_rate=max(r.pass_rate for r in m_runs),
                latest_tool_call_accuracy=latest.tool_call_accuracy,
                avg_latency_ms=round(sum(r.avg_latency_ms for r in m_runs) / len(m_runs), 2),
                avg_cost_per_success_usd=(
                    round(sum(cost_vals) / len(cost_vals), 8) if cost_vals else None
                ),
                last_run_at=latest.created_at,
            )
        )

    entries.sort(
        key=lambda e: (
            -e.latest_pass_rate,
            -(e.latest_tool_call_accuracy if e.latest_tool_call_accuracy is not None else -1.0),
            e.avg_latency_ms,
        )
    )
    return entries
