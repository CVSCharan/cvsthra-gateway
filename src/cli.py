"""Cross-platform CLI for orp-gateway (init, serve, doctor)."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import platform
import secrets
import socket
import sys
from pathlib import Path
from typing import Sequence

import httpx
import uvicorn

from src import (
    alerts,
    bandit,
    db,
    master_brain,
    mcp_server,
    secret_guard,
    service,
    smoke_test,
    sync_models,
    update,
    worktrees,
)
from src.config import (
    BASE_DIR,
    Settings,
    load_env_into_environ,
    load_profiles,
    persist_env_updates,
)

LOOPBACK_HOSTS = {"127.0.0.1", "::1"}


def _is_loopback(host: str) -> bool:
    """Allow only strict loopback IP addresses."""
    return host.strip() in LOOPBACK_HOSTS


def _set_secret_file_permissions(env_path: Path) -> str:
    """Restrict .env file permissions on POSIX; explain Windows NTFS behavior."""
    if os.name == "posix":
        os.chmod(env_path, 0o600)
        return "chmod 600 applied"
    return "Windows NTFS user-profile ACLs apply (chmod 600 is POSIX-only)"


def cmd_init(
    repo_root: Path | None = None,
    non_interactive: bool = False,
) -> int:
    """Create .env from .env.example and initialize data/log directories."""
    root = repo_root if repo_root is not None else BASE_DIR
    env_example = root / ".env.example"
    env_file = root / ".env"

    if not env_example.exists() and (BASE_DIR / ".env.example").exists():
        env_example = BASE_DIR / ".env.example"

    if env_file.exists():
        print(f".env already exists at {env_file} (kept unchanged).")
    else:
        content = (
            env_example.read_text(encoding="utf-8")
            if env_example.exists()
            else (
                "OPENROUTER_API_KEY=sk-or-v1-replace-me\n"
                "GATEWAY_API_KEY=local-dev-key-change-me\n"
                "MONTHLY_CAP_USD=15.0\n"
                "SOFT_ALERT_USD=10.0\n"
            )
        )
        generated_gw_key = f"orpkey-{secrets.token_urlsafe(24)}"
        content = content.replace("local-dev-key-change-me", generated_gw_key)

        if not non_interactive:
            entered = getpass.getpass(
                "Enter OPENROUTER_API_KEY (leave blank to set later): "
            ).strip()
            if entered:
                content = content.replace("sk-or-v1-replace-me", entered)

        env_file.write_text(content, encoding="utf-8")
        perm_note = _set_secret_file_permissions(env_file)
        print(f"Created {env_file} ({perm_note}).")

    settings = Settings(_env_file=env_file)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.usage_log_path.parent.mkdir(parents=True, exist_ok=True)
    db.init_db(settings.db_path)
    print(f"Initialized data dir: {settings.data_dir}")
    print(f"Initialized SQLite:   {settings.db_path}")
    print(f"Initialized log dir:  {settings.usage_log_path.parent}")
    return 0


def cmd_setup(
    repo_root: Path | None = None,
    openrouter_key: str | None = None,
    non_interactive: bool = False,
    no_service: bool = False,
    dry_run: bool = False,
) -> int:
    """One-command gh-style setup: configure .env + start background OS daemon."""
    if repo_root is not None:
        target_root = repo_root
    elif (BASE_DIR / "pyproject.toml").exists():
        target_root = BASE_DIR
    else:
        target_root = Path.home() / ".config" / "orp-gateway"
        target_root.mkdir(parents=True, exist_ok=True)

    rc = cmd_init(repo_root=target_root, non_interactive=bool(openrouter_key) or non_interactive)
    if rc != 0:
        return rc

    if openrouter_key and openrouter_key.strip():
        env_file = target_root / ".env"
        text = env_file.read_text(encoding="utf-8")
        if "sk-or-v1-replace-me" in text:
            text = text.replace("sk-or-v1-replace-me", openrouter_key.strip())
        else:
            lines = [ln for ln in text.splitlines() if not ln.startswith("OPENROUTER_API_KEY=")]
            lines.insert(0, f"OPENROUTER_API_KEY={openrouter_key.strip()}")
            text = "\n".join(lines) + "\n"
        env_file.write_text(text, encoding="utf-8")
        _set_secret_file_permissions(env_file)

    if not no_service:
        install_rc = cmd_service("install", dry_run=dry_run)
        if install_rc != 0:
            return install_rc

    print("\nORP Gateway is ready! You can close this terminal.")
    print("  IDE Base URL: http://127.0.0.1:4000/v1")
    print("  Web Cockpit:  http://127.0.0.1:4000/")
    print("  Stop anytime: orp-gateway service stop")
    return 0


def cmd_serve(
    host: str = "127.0.0.1",
    port: int = 4000,
    debug: bool = False,
) -> int:
    """Start the local FastAPI gateway strictly on a loopback address.

    Args:
        host: Loopback bind host (127.0.0.1 or ::1).
        port: TCP port for the gateway.
        debug: If True, enable verbose request/auth/config logging (or set ORP_DEBUG=1).
    """
    if not _is_loopback(host):
        print(
            f"Refusing non-loopback host '{host}'. Security policy allows only 127.0.0.1 or ::1.",
            file=sys.stderr,
        )
        return 2

    # Auto-load .env into os.environ so ORP_PROVIDER_*_KEY and other custom
    # provider secrets are available without requiring `uvicorn --env-file .env`.
    load_env_into_environ(BASE_DIR / ".env")

    # Honour --debug / --verbose flag or ORP_DEBUG=1 for request-level diagnostics.
    if debug or os.getenv("ORP_DEBUG", "").lower() in ("1", "true"):
        logging.getLogger("orp-gateway").setLevel(logging.DEBUG)
        for lib in ("httpx", "urllib3", "httpcore"):
            logging.getLogger(lib).setLevel(logging.WARNING)

    log_level = "debug" if debug else "info"
    uvicorn.run("src.gateway:app", host=host, port=port, log_level=log_level)
    return 0


def _check_port_free(host: str, port: int) -> bool:
    """Return True if TCP port on loopback is currently available."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0


def _check_dir_writable(path: Path) -> bool:
    """Return True if directory exists (or can be created) and is writable."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def cmd_doctor(
    repo_root: Path | None = None,
    check_network: bool = False,
    port: int = 4000,
    bundle: bool = False,
    bundle_out: Path | None = None,
) -> int:
    """Run local environment diagnostics (network check is opt-in via --network)."""
    root = repo_root if repo_root is not None else BASE_DIR
    env_file = root / ".env"
    settings = Settings(_env_file=env_file)

    py_ok = sys.version_info >= (3, 11)
    env_exists = env_file.exists()
    key_set = bool(
        settings.openrouter_api_key
        and not settings.openrouter_api_key.startswith("sk-or-v1-replace")
    )
    port_free = _check_port_free("127.0.0.1", port)
    data_writable = _check_dir_writable(settings.data_dir)
    log_writable = _check_dir_writable(settings.usage_log_path.parent)

    checks = [
        (
            "python>=3.11",
            py_ok,
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        ),
        ("env_file_present", env_exists, str(env_file)),
        ("openrouter_key_set", key_set, "configured" if key_set else "missing/placeholder"),
        (f"port_{port}_free", port_free, "free" if port_free else "in use"),
        ("data_dir_writable", data_writable, str(settings.data_dir)),
        ("log_dir_writable", log_writable, str(settings.usage_log_path.parent)),
    ]

    if check_network:
        try:
            resp = httpx.get(f"{settings.openrouter_base_url.rstrip('/')}/models", timeout=5.0)
            net_ok = resp.status_code == 200
            net_detail = f"HTTP {resp.status_code}"
        except httpx.HTTPError as exc:
            net_ok = False
            net_detail = str(exc)
        checks.append(("openrouter_reachable", net_ok, net_detail))

    all_ok = True
    for name, ok, detail in checks:
        status = "PASS" if ok else "FAIL"
        if not ok and name not in {"openrouter_key_set", "env_file_present"}:
            all_ok = False
        print(f"[{status}] {name}: {detail}")

    if bundle:
        log_file = settings.usage_log_path.parent / "gateway.log"
        log_tail: list[str] = []
        if log_file.exists():
            raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
            for line in raw_lines:
                cleaned, _ = secret_guard.redact_text(line)
                if settings.gateway_api_key and settings.gateway_api_key in cleaned:
                    cleaned = cleaned.replace(settings.gateway_api_key, "[REDACTED_LOCAL_KEY]")
                log_tail.append(cleaned)
        profiles = {
            role: {"model": cfg.model, "fallbacks": cfg.fallbacks, "max_tokens": cfg.max_tokens}
            for role, cfg in load_profiles().items()
        }
        spend = db.get_spend_summary(
            settings.db_path,
            soft_alert_usd=settings.soft_alert_usd,
            hard_cap_usd=settings.monthly_cap_usd,
        )
        payload = {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
            "spend": {
                "month": spend["month"],
                "spent_usd": spend["spent_usd"],
                "hard_cap_usd": spend["hard_cap_usd"],
                "total_requests": spend["total_requests"],
            },
            "profiles": profiles,
            "log_tail": log_tail,
        }
        out_path = (
            bundle_out if bundle_out is not None else settings.data_dir / "orp-diagnostics.json"
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"[BUNDLE] Sanitized diagnostics written to {out_path}")

    return 0 if all_ok else 1


def cmd_spend(
    repo_root: Path | None = None,
    month: str | None = None,
    live: bool = False,
) -> int:
    """Print monthly FinOps spend, token counts, and role/model breakdowns."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    summary = db.get_spend_summary(
        settings.db_path,
        month=month,
        soft_alert_usd=settings.soft_alert_usd,
        hard_cap_usd=settings.monthly_cap_usd,
    )
    print(
        f"Month: {summary['month']} | "
        f"Spent: ${summary['spent_usd']:.4f} / ${summary['hard_cap_usd']:.2f} "
        f"(soft alert: ${summary['soft_alert_usd']:.2f})"
    )
    print(
        f"Requests: {summary['total_requests']} | "
        f"Prompt: {summary['total_prompt_tokens']} | "
        f"Cached: {summary['total_cached_tokens']} | "
        f"Completion: {summary['total_completion_tokens']}"
    )
    if live:
        key_info = alerts.fetch_openrouter_key_info(settings)
        if key_info:
            print(
                f"OpenRouter Live Key: usage=${key_info.get('usage')} | "
                f"monthly=${key_info.get('usage_monthly')} | "
                f"limit=${key_info.get('limit')} | "
                f"remaining=${key_info.get('limit_remaining')}"
            )
        else:
            print("OpenRouter Live Key: unavailable (check key or network)")
    if summary["by_role"]:
        print("By role:")
        for row in summary["by_role"]:
            print(
                f"  - {row['role']}: {row['requests']} reqs, "
                f"${float(row['cost_usd']):.4f}, cached={row['cached_tokens']}"
            )
    if summary["by_model"]:
        print("By model:")
        for row in summary["by_model"]:
            print(
                f"  - {row['model']}: {row['requests']} reqs, "
                f"${float(row['cost_usd']):.4f}, cached={row['cached_tokens']}"
            )
    return 0


def cmd_sync_models(
    repo_root: Path | None = None,
    apply: bool = False,
) -> int:
    """Sync OpenRouter model catalog, diff changes, and write docs/model-updates.md."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    diff = sync_models.sync_models(
        settings,
        apply=apply,
        report_path=root / "docs" / "model-updates.md",
    )
    print(f"Live models: {diff['total_live']} | New: {len(diff['new_models'])}")
    drops = len(diff["price_drops"])
    deprecated = len(diff["deprecated_in_profiles"])
    print(f"Price drops: {drops} | Deprecated: {deprecated}")
    print(f"Report: {diff['report_path']}")
    for change in diff["applied_changes"]:
        print(f"Applied: {change}")
    return 0


def cmd_smoke_test(
    model_id: str,
    repo_root: Path | None = None,
) -> int:
    """Run 4-case smoke-test promotion gate against a candidate model."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    result = smoke_test.run_smoke_test(model_id, settings)
    for key in ("tool_call_ok", "diff_edit_ok", "json_mode_ok", "reasoning_ok"):
        status = "PASS" if result[key] else "FAIL"
        print(f"[{status}] {key}")
    print(f"Overall ({model_id}): {'PASSED' if result['passed'] else 'FAILED'}")
    return 0 if result["passed"] else 1


def cmd_service(action: str, dry_run: bool = False) -> int:
    """Install or uninstall the OS-native autostart service."""
    if action == "install":
        dest, content = service.install_service(dry_run=dry_run)
        print(f"Service file: {dest}")
        if dry_run:
            print(content)
        else:
            print("Installed and enabled autostart service.")
        return 0
    if action == "uninstall":
        dest = service.uninstall_service()
        print(f"Removed autostart service: {dest}")
        return 0
    return 1


def cmd_update(dry_run: bool = False) -> int:
    """Pull latest verified release tag and run tests before keeping it."""
    rc, msg = update.update_to_latest_tag(dry_run=dry_run)
    print(msg)
    return rc


def cmd_rank(repo_root: Path | None = None, role: str | None = None) -> int:
    """Display UCB1 outcome-feedback rankings over SQLite telemetry."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    profiles = load_profiles(settings.profiles_path)
    targets = {role: profiles[role]} if role and role in profiles else profiles
    for name, cfg in targets.items():
        candidates = [cfg.model, *cfg.fallbacks]
        ranked = bandit.rank_profile_models(settings.db_path, name, candidates)
        print(f"Role: {name}")
        for item in ranked:
            print(
                f"  - {item['model']}: ucb={item['ucb_score']:.4f} "
                f"reward={item['mean_reward']:.4f} pulls={item['pulls']}"
            )
    return 0


def cmd_digest(
    repo_root: Path | None = None,
    date_str: str | None = None,
    send: bool = False,
) -> int:
    """Print today's FinOps digest and optionally send it to Telegram."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    msg = alerts.build_daily_digest(settings, date_str=date_str)
    print(msg)
    if send:
        ok, status = alerts.send_telegram_message(settings, msg)
        print(f"Telegram: {'sent' if ok else 'failed'} ({status})")
        return 0 if ok else 1
    return 0


def cmd_worktree(
    action: str,
    task: str | None = None,
    base: str = "main",
    repo_root: Path | None = None,
) -> int:
    """Manage ParaDev-style isolated git worktrees for parallel tasks."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    try:
        if action == "create":
            if not task:
                print("Error: --task is required for create")
                return 2
            info = worktrees.create_worktree(task, repo_root=root, base_branch=base)
            print(f"Created worktree: {info['task']} ({info['branch']}) -> {info['path']}")
            return 0
        if action == "list":
            items = worktrees.list_worktrees(repo_root=root, db_path=settings.db_path)
            if not items:
                print("No active worktrees.")
                return 0
            for item in items:
                print(
                    f"- {item['task']} [{item['branch']}] dirty={item['dirty']} "
                    f"reqs={item['requests']} cost=${item['cost_usd']:.4f} ({item['path']})"
                )
            return 0
        if action == "diff":
            if not task:
                print("Error: --task is required for diff")
                return 2
            res = worktrees.diff_worktree(task, repo_root=root, base_branch=base)
            print(res["diff_stat"])
            print(f"Working tree: {res['working_tree']}")
            return 0
        if action == "merge":
            if not task:
                print("Error: --task is required for merge")
                return 2
            ok, msg = worktrees.merge_worktree(task, repo_root=root, base_branch=base)
            print(msg)
            return 0 if ok else 1
        if action == "remove":
            if not task:
                print("Error: --task is required for remove")
                return 2
            ok, msg = worktrees.remove_worktree(task, repo_root=root)
            print(msg)
            return 0 if ok else 1
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    return 1


def cmd_budget(
    soft: float | None = None,
    cap: float | None = None,
    repo_root: Path | None = None,
) -> int:
    """View or update monthly soft/hard USD budget caps in .env and SQLite."""
    root = repo_root if repo_root is not None else BASE_DIR
    env_file = root / ".env"
    settings = Settings(_env_file=env_file)
    new_soft = round(soft if soft is not None else settings.soft_alert_usd, 2)
    new_cap = round(cap if cap is not None else settings.monthly_cap_usd, 2)
    if new_soft <= 0 or new_cap <= 0 or new_soft > new_cap or new_cap > 10000.0:
        print("Error: require 0 < soft <= cap <= 10000.0")
        return 2
    if soft is not None or cap is not None:
        persist_env_updates(
            {"SOFT_ALERT_USD": f"{new_soft:.2f}", "MONTHLY_CAP_USD": f"{new_cap:.2f}"},
            env_path=env_file,
        )
        res = db.update_budget_limits(
            settings.db_path,
            soft_alert_usd=new_soft,
            hard_cap_usd=new_cap,
        )
        print(
            f"Updated budget ({res['month']}): "
            f"soft=${res['soft_alert_usd']:.2f} hard=${res['hard_cap_usd']:.2f} "
            f"(spent=${res['spent_usd']:.4f})"
        )
        return 0
    summary = db.get_spend_summary(
        settings.db_path,
        soft_alert_usd=settings.soft_alert_usd,
        hard_cap_usd=settings.monthly_cap_usd,
    )
    print(
        f"Budget ({summary['month']}): spent=${summary['spent_usd']:.4f} "
        f"soft=${summary['soft_alert_usd']:.2f} hard=${summary['hard_cap_usd']:.2f}"
    )
    return 0


def cmd_mcp() -> int:
    """Run the stdio MCP server exposing budget, Master Brain, and worktree tools."""
    return mcp_server.serve_stdio()


def cmd_brain(refresh: bool = False, category: str = "code", repo_root: Path | None = None) -> int:
    """Display or refresh Master Brain Top-5 model intelligence per category."""
    root = repo_root if repo_root is not None else BASE_DIR
    settings = Settings(_env_file=root / ".env")
    data = (
        master_brain.refresh_master_brain(settings, top_n=5)
        if refresh
        else master_brain.get_master_brain_snapshot(settings)
    )
    cat_key = category.strip().lower()
    cat_data = (data.get("categories") or {}).get(cat_key)
    if not cat_data:
        print(f"Unknown category '{category}'. Choose from: {', '.join(master_brain.CATEGORIES)}")
        return 2
    print(
        f"Master Brain [{cat_key}] | Total={data.get('total_models', 0)} | "
        f"Available={cat_data.get('available_count', 0)}"
    )
    for idx, item in enumerate(cat_data.get("top") or [], start=1):
        print(
            f"  #{idx} {item['id']} [{item['level']}] "
            f"score={item['master_score']} "
            f"in=${item['prompt_usd_1m']}/₹{item['prompt_inr_1m']} per 1M"
        )
    return 0


def cmd_connect(
    target: str,
    *,
    port: int = 4000,
    dry_run: bool = False,
    home_dir: Path | None = None,
    cwd_dir: Path | None = None,
) -> int:
    """Auto-configure supported IDE/CLI harnesses to route through ORP Gateway."""
    import shutil

    root = BASE_DIR
    env_file = root / ".env"
    settings = Settings(_env_file=env_file if env_file.exists() else None)
    gw_key = settings.gateway_api_key
    home = home_dir or Path.home()
    cwd = cwd_dir or Path.cwd()
    base_url = f"http://127.0.0.1:{port}/v1"

    def _merge_json(path: Path, patch: dict[str, object]) -> None:
        existing: dict[str, object] = {}
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = {}
        for k, v in patch.items():
            if isinstance(v, dict) and isinstance(existing.get(k), dict):
                merged = dict(existing[k])  # type: ignore[arg-type]
                merged.update(v)
                existing[k] = merged
            else:
                existing[k] = v
        rendered = json.dumps(existing, indent=2) + "\n"
        if dry_run:
            print(f"[dry-run] Would write {path}:\n{rendered}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        path.write_text(rendered, encoding="utf-8")
        print(f"Configured {target} at {path}")

    key = target.strip().lower()
    if key == "opencode":
        _merge_json(
            cwd / "opencode.json",
            {
                "provider": {
                    "orp-gateway": {
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {"baseURL": base_url, "apiKey": "{env:GATEWAY_API_KEY}"},
                    }
                }
            },
        )
        return 0
    if key == "claude":
        _merge_json(
            home / ".claude" / "settings.json",
            {
                "env": {
                    "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
                    "ANTHROPIC_AUTH_TOKEN": gw_key,
                }
            },
        )
        return 0
    if key == "cursor":
        _merge_json(
            home / ".cursor" / "mcp.json",
            {"mcpServers": {"orp-gateway": {"command": "orp-gateway", "args": ["mcp"]}}},
        )
        return 0
    if key == "continue":
        _merge_json(
            home / ".continue" / "config.json",
            {
                "models": [
                    {
                        "title": "ORP Gateway (Smart Route)",
                        "provider": "openai",
                        "model": "router/auto",
                        "apiBase": base_url,
                        "apiKey": gw_key,
                    }
                ]
            },
        )
        return 0
    print(f"Unknown target '{target}'. Choose: opencode, claude, cursor, continue.")
    return 2


def build_parser() -> argparse.ArgumentParser:
    """Build the orp-gateway CLI argument parser."""
    from src import __version__

    parser = argparse.ArgumentParser(prog="orp-gateway", description="ORP Gateway CLI")
    parser.add_argument("-V", "--version", action="version", version=f"orp-gateway {__version__}")
    parser.add_argument(
        "--debug",
        "--verbose",
        dest="debug",
        action="store_true",
        help="Enable verbose request/auth/config diagnostics (or set ORP_DEBUG=1)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Initialize .env and data/log directories")
    init_p.add_argument("--non-interactive", action="store_true", help="Skip API key prompt")

    setup_p = sub.add_parser(
        "setup",
        help="One-command gh-style setup (.env + background OS service)",
    )
    setup_p.add_argument("--openrouter-key", default=None, help="Set OPENROUTER_API_KEY")
    setup_p.add_argument("--non-interactive", action="store_true", help="Skip API key prompt")
    setup_p.add_argument("--no-service", action="store_true", help="Skip OS service install/start")
    setup_p.add_argument("--dry-run", action="store_true", help="Preview service install/start")

    serve_p = sub.add_parser("serve", help="Run the local gateway on 127.0.0.1")
    serve_p.add_argument(
        "--host", default="127.0.0.1", help="Loopback bind host (127.0.0.1 or ::1)"
    )
    serve_p.add_argument("--port", type=int, default=4000, help="TCP port (default: 4000)")
    serve_p.add_argument(
        "--debug",
        "--verbose",
        dest="serve_debug",
        action="store_true",
        default=False,
        help="Verbose request/auth/config logging for this serve process",
    )

    doc_p = sub.add_parser("doctor", help="Check local environment health")
    doc_p.add_argument("--port", type=int, default=4000, help="Port to check (default: 4000)")
    doc_p.add_argument(
        "--network",
        action="store_true",
        help="Opt-in check for OpenRouter API reachability",
    )
    doc_p.add_argument(
        "--bundle",
        action="store_true",
        help="Write a sanitized JSON diagnostics bundle (secrets redacted)",
    )
    doc_p.add_argument(
        "--bundle-out",
        type=Path,
        default=None,
        help="Optional output path for --bundle (default: data/orp-diagnostics.json)",
    )

    spend_p = sub.add_parser("spend", help="Show monthly FinOps spend and token telemetry")
    spend_p.add_argument("--month", default=None, help="UTC month (YYYY-MM), defaults to current")
    spend_p.add_argument(
        "--live",
        action="store_true",
        help="Also query OpenRouter /api/v1/key for live billed balance",
    )

    sync_p = sub.add_parser("sync-models", help="Discover OpenRouter model updates and diffs")
    sync_p.add_argument(
        "--apply",
        action="store_true",
        help="Safely add newly discovered free models to router/free fallbacks",
    )

    smoke_p = sub.add_parser("smoke-test", help="Run 4-case smoke test before promoting a model")
    smoke_p.add_argument("--model", required=True, help="OpenRouter model ID to validate")

    svc_p = sub.add_parser("service", help="Manage OS-native autostart service")
    svc_p.add_argument("action", choices=["install", "uninstall"], help="Service action")
    svc_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print generated service definition without registering it",
    )

    upd_p = sub.add_parser("update", help="Update to latest verified release tag (v*)")
    upd_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show latest release tag without checking it out",
    )

    rank_p = sub.add_parser("rank", help="Show UCB1 bandit rankings from SQLite telemetry")
    rank_p.add_argument(
        "--role", default=None, help="Filter to a single profile (e.g. router/coding)"
    )

    dig_p = sub.add_parser("digest", help="Show or send daily FinOps analytics digest")
    dig_p.add_argument("--date", default=None, help="UTC date (YYYY-MM-DD), defaults to today")
    dig_p.add_argument("--send", action="store_true", help="Send the digest to Telegram")

    wt_p = sub.add_parser("worktree", help="Manage ParaDev-style isolated task worktrees")
    wt_p.add_argument(
        "action",
        choices=["create", "list", "diff", "merge", "remove"],
        help="Worktree action",
    )
    wt_p.add_argument("task", nargs="?", default=None, help="Task slug (e.g. feat-auth)")
    wt_p.add_argument("--base", default="main", help="Base branch (default: main)")

    brain_p = sub.add_parser(
        "brain",
        help="Run Master Brain model intelligence (cron or urgent refresh) & Top-5 rankings",
    )
    brain_p.add_argument("--refresh", action="store_true", help="Fetch live OpenRouter catalog")
    brain_p.add_argument(
        "--category", default="code", help="Category (code/chat/image/audio/video/free)"
    )

    budget_p = sub.add_parser("budget", help="View or adjust monthly soft/hard USD budget caps")
    budget_p.add_argument("--soft", type=float, default=None, help="Soft alert threshold (USD)")
    budget_p.add_argument("--cap", type=float, default=None, help="Monthly hard cap (USD)")
    sub.add_parser("mcp", help="Run stdio MCP server (budget, Master Brain, and worktrees)")
    conn_p = sub.add_parser("connect", help="Auto-configure an IDE/CLI harness for ORP Gateway")
    conn_p.add_argument(
        "target", choices=["opencode", "claude", "cursor", "continue"], help="Target harness"
    )
    conn_p.add_argument("--port", type=int, default=4000, help="Gateway loopback port")
    conn_p.add_argument("--dry-run", action="store_true", help="Preview config without writing")

    cloud_p = sub.add_parser("cloud", help="Link, unlink, rotate, or inspect CVSTHRA Cloud status")
    cloud_sub = cloud_p.add_subparsers(dest="cloud_action", required=True)
    link_p = cloud_sub.add_parser("link", help="Pair this Gateway installation with CVSTHRA Cloud")
    link_p.add_argument("--cloud-url", default="https://api.cvsthra.dev", help="Cloud API URL")
    link_p.add_argument("--device-name", default="CVSTHRA Gateway", help="Display name for device")
    link_p.add_argument(
        "--pairing-code", default="", help="Approved pairing code (non-interactive)"
    )
    link_p.add_argument("--code-verifier", default="", help="PKCE verifier matching pairing_token")

    unlink_p = cloud_sub.add_parser("unlink", help="Unlink this Gateway from CVSTHRA Cloud")
    unlink_p.add_argument(
        "--local-only",
        action="store_true",
        help="Clear local Cloud link without claiming server-side revocation",
    )

    status_p = cloud_sub.add_parser("status", help="Show installation ID and Cloud link status")
    status_p.add_argument("--verify", action="store_true", help="Verify credential against Cloud")

    cloud_sub.add_parser("rotate", help="Rotate the linked Cloud device credential")
    return parser


def _debug_diagnostics(command: str) -> None:
    """Print safe, secret-free config diagnostics to stderr when --debug is active."""
    env_file = BASE_DIR / ".env"
    settings = Settings(_env_file=env_file if env_file.exists() else None)
    print(f"[debug] command={command}", file=sys.stderr)
    print(
        f"[debug] base_dir={BASE_DIR} env_file={env_file} exists={env_file.exists()}",
        file=sys.stderr,
    )
    print(
        f"[debug] data_dir={settings.data_dir} db_path={settings.db_path} "
        f"usage_log={settings.usage_log_path}",
        file=sys.stderr,
    )
    key = settings.openrouter_api_key or ""
    or_state = "set" if key and not key.startswith("sk-or-v1-replace") else "missing"
    print(
        f"[debug] openrouter_key={or_state} "
        f"gateway_key={'set' if settings.gateway_api_key else 'missing'} "
        f"monthly_cap_usd={settings.monthly_cap_usd}",
        file=sys.stderr,
    )
    provider_keys = sorted(k for k in os.environ if k.startswith("ORP_PROVIDER_"))
    print(
        f"[debug] custom_provider_env_keys={provider_keys} "
        f"profiles_path={settings.profiles_path} exists={settings.profiles_path.exists()}",
        file=sys.stderr,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    args = build_parser().parse_args(argv)
    debug = bool(getattr(args, "debug", False)) or os.getenv("ORP_DEBUG", "").lower() in (
        "1",
        "true",
    )
    load_env_into_environ()
    if debug:
        _debug_diagnostics(args.command)
    if args.command == "init":
        return cmd_init(non_interactive=args.non_interactive)
    if args.command == "setup":
        return cmd_setup(
            openrouter_key=args.openrouter_key,
            non_interactive=args.non_interactive,
            no_service=args.no_service,
            dry_run=args.dry_run,
        )
    if args.command == "serve":
        serve_debug = getattr(args, "serve_debug", False) or debug
        return cmd_serve(host=args.host, port=args.port, debug=serve_debug)
    if args.command == "doctor":
        return cmd_doctor(
            check_network=args.network,
            port=args.port,
            bundle=args.bundle,
            bundle_out=args.bundle_out,
        )
    if args.command == "spend":
        return cmd_spend(month=args.month, live=args.live)
    if args.command == "sync-models":
        return cmd_sync_models(apply=args.apply)
    if args.command == "smoke-test":
        return cmd_smoke_test(model_id=args.model)
    if args.command == "service":
        return cmd_service(action=args.action, dry_run=args.dry_run)
    if args.command == "update":
        return cmd_update(dry_run=args.dry_run)
    if args.command == "rank":
        return cmd_rank(role=args.role)
    if args.command == "digest":
        return cmd_digest(date_str=args.date, send=args.send)
    if args.command == "worktree":
        return cmd_worktree(action=args.action, task=args.task, base=args.base)
    if args.command == "brain":
        return cmd_brain(refresh=args.refresh, category=args.category)
    if args.command == "budget":
        return cmd_budget(soft=args.soft, cap=args.cap)
    if args.command == "mcp":
        return cmd_mcp()
    if args.command == "connect":
        return cmd_connect(target=args.target, port=args.port, dry_run=args.dry_run)
    if args.command == "cloud":
        return cmd_cloud(args)
    return 1


def cmd_cloud(args: argparse.Namespace) -> int:
    """Handle `cvsthra cloud link|unlink|status|rotate` commands."""
    from src.cloud_link import (
        complete_pairing,
        get_cloud_status,
        rotate_device_credential,
        start_pairing,
        unlink_cloud_device,
    )

    settings = Settings()
    action = args.cloud_action
    if action == "status":
        status = get_cloud_status(data_dir=settings.data_dir, verify_remote=bool(args.verify))
        print(json.dumps(status, indent=2))
        return 0
    if action == "unlink":
        res = unlink_cloud_device(data_dir=settings.data_dir, local_only=bool(args.local_only))
        print(json.dumps(res, indent=2))
        return 0
    if action == "rotate":
        meta = rotate_device_credential(data_dir=settings.data_dir)
        print(
            json.dumps(
                {
                    "rotated": True,
                    "cloud_device_id": meta.cloud_device_id,
                    "token_prefix": meta.token_prefix,
                    "expires_at": meta.expires_at,
                },
                indent=2,
            )
        )
        return 0
    if action == "link":
        if args.pairing_code and args.code_verifier:
            meta = complete_pairing(
                cloud_url=args.cloud_url,
                data_dir=settings.data_dir,
                pairing_code=args.pairing_code,
                code_verifier=args.code_verifier,
                device_name=args.device_name,
            )
            print(
                json.dumps(
                    {
                        "linked": True,
                        "cloud_device_id": meta.cloud_device_id,
                        "installation_id": meta.installation_id,
                        "token_prefix": meta.token_prefix,
                    },
                    indent=2,
                )
            )
            return 0
        started = start_pairing(
            cloud_url=args.cloud_url,
            data_dir=settings.data_dir,
            device_name=args.device_name,
        )
        print(
            json.dumps(
                {
                    "installation_id": started["installation_id"],
                    "pairing_token": started["pairing_token"],
                    "code_verifier": started["code_verifier"],
                    "expires_at": started["expires_at"],
                    "next": (
                        "Approve pairing_token in Cloud, then run "
                        "`cvsthra cloud link --pairing-code ... --code-verifier ...`"
                    ),
                },
                indent=2,
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
