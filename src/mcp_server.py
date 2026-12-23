"""Zero-dependency stdio MCP server exposing ORP Gateway FinOps, Master Brain, and worktrees."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from src import __version__, db, master_brain, worktrees
from src.config import BASE_DIR, Settings

_PROTOCOL_VERSION = "2024-11-05"

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "orp_get_budget",
        "description": (
            "Return current monthly FinOps spend (USD & INR), remaining budget, soft/hard caps, "
            "and cached-token savings from local SQLite."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"month": {"type": "string", "description": "Optional YYYY-MM month"}},
        },
    },
    {
        "name": "orp_top_models",
        "description": (
            "Return Master Brain Top-5 recommended models for a capability category "
            "(code, chat, image, audio, video, free) with USD/INR pricing and scores."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["code", "chat", "image", "audio", "video", "free"],
                    "default": "code",
                }
            },
        },
    },
    {
        "name": "orp_list_worktrees",
        "description": "List isolated .worktrees/<task> branches and per-task FinOps spend.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "orp_create_worktree",
        "description": "Create an isolated git worktree under .worktrees/<task> for parallel work.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Task slug (e.g. feat-auth)"},
                "base": {"type": "string", "default": "main"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "orp_recommend_model",
        "description": (
            "Recommend the best primary + fallback models for a task ('code', 'chat', "
            "'reasoning', 'free') based on Master Brain scores, cooldown health, and budget."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "enum": ["code", "chat", "reasoning", "free"],
                    "default": "code",
                },
                "budget": {
                    "type": "string",
                    "enum": ["auto", "free", "balanced", "max"],
                    "default": "auto",
                },
            },
        },
    },
]


_TOOL_ALIASES: dict[str, str] = {
    "cvsthra_get_budget": "orp_get_budget",
    "cvsthra_top_models": "orp_top_models",
    "cvsthra_list_worktrees": "orp_list_worktrees",
    "cvsthra_create_worktree": "orp_create_worktree",
    "cvsthra_recommend_model": "orp_recommend_model",
}


def get_registered_tools() -> list[dict[str, Any]]:
    """Return canonical tools plus cvsthra_* aliases for compatibility."""
    aliases = [{**t, "name": t["name"].replace("orp_", "cvsthra_", 1)} for t in _TOOLS]
    return [*aliases, *_TOOLS]


def _call_tool(
    name: str,
    arguments: dict[str, Any],
    *,
    settings: Settings,
    repo_root: Path,
) -> tuple[str, bool]:
    """Execute an MCP tool and return (json_text, is_error)."""
    name = _TOOL_ALIASES.get(name, name)
    if name == "orp_get_budget":
        month = arguments.get("month")
        summary = db.get_spend_summary(
            settings.db_path,
            month=str(month) if month else None,
            soft_alert_usd=settings.soft_alert_usd,
            hard_cap_usd=settings.monthly_cap_usd,
        )
        spent = float(summary.get("spent_usd", 0.0))
        cap = float(summary.get("hard_cap_usd", settings.monthly_cap_usd))
        result = {
            "month": summary.get("month"),
            "spent_usd": round(spent, 4),
            "remaining_usd": round(max(0.0, cap - spent), 4),
            "soft_alert_usd": summary.get("soft_alert_usd"),
            "hard_cap_usd": cap,
            "usd_inr_rate": settings.usd_inr_rate,
            "spent_inr": round(spent * settings.usd_inr_rate, 2),
            "total_requests": summary.get("total_requests", 0),
            "total_cached_tokens": summary.get("total_cached_tokens", 0),
        }
        return json.dumps(result, indent=2), False

    if name == "orp_top_models":
        cat = str(arguments.get("category") or "code").strip().lower()
        snap = master_brain.get_master_brain_snapshot(settings)
        block = (snap.get("categories") or {}).get(cat) or {}
        top = [
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "level": m.get("level"),
                "master_score": m.get("master_score"),
                "context_length": m.get("context_length"),
                "prompt_usd_1m": m.get("prompt_usd_1m"),
                "completion_usd_1m": m.get("completion_usd_1m"),
                "prompt_inr_1m": m.get("prompt_inr_1m"),
                "completion_inr_1m": m.get("completion_inr_1m"),
                "is_free": m.get("is_free"),
            }
            for m in (block.get("top") or [])
        ]
        return json.dumps(
            {"category": cat, "refreshed_at": snap.get("refreshed_at"), "top": top},
            indent=2,
        ), False

    if name == "orp_list_worktrees":
        items = worktrees.list_worktrees(repo_root=repo_root, db_path=settings.db_path)
        return json.dumps({"worktrees": items}, indent=2), False

    if name == "orp_create_worktree":
        task = str(arguments.get("task") or "").strip()
        base = str(arguments.get("base") or "main").strip() or "main"
        if not task:
            return json.dumps({"error": "Missing required 'task' argument"}), True
        try:
            created = worktrees.create_worktree(task, repo_root=repo_root, base_branch=base)
            return json.dumps(created, indent=2), False
        except ValueError as exc:
            return json.dumps({"error": str(exc)}), True

    if name == "orp_recommend_model":
        task = str(arguments.get("task") or "code").strip().lower()
        budget = str(arguments.get("budget") or "auto").strip().lower()
        summary = db.get_spend_summary(
            settings.db_path,
            soft_alert_usd=settings.soft_alert_usd,
            hard_cap_usd=settings.monthly_cap_usd,
        )
        spent = float(summary.get("spent_usd", 0.0))
        cap = float(summary.get("hard_cap_usd", settings.monthly_cap_usd))
        remaining = max(0.0, cap - spent)
        if budget == "free" or task == "free" or (budget == "auto" and remaining <= 0.25):
            category = "free"
        elif task in {"code", "reasoning"}:
            category = "code"
        else:
            category = "chat"
        snap = master_brain.get_master_brain_snapshot(settings)
        candidates = ((snap.get("categories") or {}).get(category) or {}).get("top") or []
        candidate_ids = [str(m.get("id")) for m in candidates if m.get("id")]
        from src.gateway import model_cooldown

        healthy = model_cooldown.prioritize_healthy(candidate_ids) if candidate_ids else []
        fallback_default = "openrouter/free" if category == "free" else "openrouter/auto"
        primary = healthy[0] if healthy else fallback_default
        return json.dumps(
            {
                "task": task,
                "budget_mode": budget,
                "selected_category": category,
                "remaining_usd": round(remaining, 4),
                "recommended_primary": primary,
                "fallbacks": healthy[1:3],
            },
            indent=2,
        ), False

    return json.dumps({"error": f"Unknown tool: {name}"}), True


def handle_rpc_message(
    msg: dict[str, Any],
    *,
    settings: Settings,
    repo_root: Path = BASE_DIR,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return a response dict (or None)."""
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "orp-gateway", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        text, is_error = _call_tool(tool_name, args, settings=settings, repo_root=repo_root)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(
    *,
    settings: Settings | None = None,
    repo_root: Path = BASE_DIR,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP loop on stdio."""
    cfg = settings if settings is not None else Settings()
    for raw_line in stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            stdout.write(json.dumps(err) + "\n")
            stdout.flush()
            continue

        if not isinstance(msg, dict):
            continue

        resp = handle_rpc_message(msg, settings=cfg, repo_root=repo_root)
        if resp is not None:
            stdout.write(json.dumps(resp) + "\n")
            stdout.flush()
    return 0
