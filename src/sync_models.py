"""OpenRouter model discovery, capability filtering, and profile diff pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import yaml

from src import db
from src.config import BASE_DIR, ProfileConfig, Settings, load_profiles


def fetch_catalog(
    base_url: str,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Fetch live model catalog from OpenRouter GET /api/v1/models."""
    url = f"{base_url.rstrip('/')}/models?output_modalities=all"
    with httpx.Client(timeout=15.0, transport=transport) as client:
        resp = client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    data = payload.get("data", [])
    return [m for m in data if isinstance(m, dict) and m.get("id")]


def _prompt_price(model: dict[str, Any]) -> float:
    """Parse per-token prompt price as float, returning -1.0 if dynamic/missing."""
    pricing = model.get("pricing") or {}
    try:
        return float(pricing.get("prompt", -1))
    except (TypeError, ValueError):
        return -1.0


def _is_text_output_model(model: dict[str, Any]) -> bool:
    """Return True if model supports text chat output (excludes audio/music/image-only models)."""
    mid = str(model.get("id") or "").lower()
    if any(token in mid for token in ("lyria", "imagen", "dall-e", "tts", "whisper")):
        return False
    arch = model.get("architecture")
    if not isinstance(arch, dict):
        return True
    out_mods = arch.get("output_modalities")
    if not isinstance(out_mods, list) or not out_mods:
        return True
    return "text" in out_mods


def _is_free_model(model: dict[str, Any]) -> bool:
    """Return True if model is free-tier ($0 across prompt, completion, audio, and image)."""
    mid = str(model.get("id", ""))
    if mid.endswith(":free") or mid == "openrouter/free":
        return True
    pricing = model.get("pricing") or {}
    try:
        p = float(pricing.get("prompt", -1))
        c = float(pricing.get("completion", -1))
        audio = float(pricing.get("audio", 0) or 0)
        image = float(pricing.get("image", 0) or 0)
    except (TypeError, ValueError):
        return False
    return p == 0.0 and c == 0.0 and audio == 0.0 and image == 0.0


def compute_catalog_diff(
    live_models: list[dict[str, Any]],
    previous_models: list[dict[str, Any]],
    profiles: dict[str, ProfileConfig],
) -> dict[str, Any]:
    """Compare live catalog against previous snapshot and active profiles."""
    live_by_id = {str(m["id"]): m for m in live_models}
    prev_by_id = {str(m["id"]): m for m in previous_models}

    new_models: list[dict[str, Any]] = []
    new_free_models: list[str] = []
    price_drops: list[dict[str, Any]] = []

    for mid, m in sorted(live_by_id.items()):
        params = set(m.get("supported_parameters") or [])
        ctx = int(m.get("context_length") or 0)
        price = _prompt_price(m)
        is_free = _is_free_model(m)

        if mid not in prev_by_id:
            new_models.append(
                {
                    "id": mid,
                    "context_length": ctx,
                    "supports_tools": "tools" in params,
                    "supports_reasoning": "reasoning" in params or "include_reasoning" in params,
                    "prompt_price": price,
                    "is_free": is_free,
                }
            )
            if is_free:
                new_free_models.append(mid)
        else:
            old_price = _prompt_price(prev_by_id[mid])
            if old_price > 0 and 0 <= price < old_price:
                price_drops.append({"id": mid, "old_prompt": old_price, "new_prompt": price})

    deprecated_in_profiles: list[dict[str, str]] = []
    for role, cfg in profiles.items():
        for ref in [cfg.model, *cfg.fallbacks]:
            if ref.startswith("openrouter/"):
                continue
            if live_by_id and ref not in live_by_id:
                deprecated_in_profiles.append({"role": role, "model": ref})

    coding_candidates = [
        m["id"] for m in new_models if m["supports_tools"] and m["context_length"] >= 128000
    ]

    return {
        "total_live": len(live_models),
        "new_models": new_models,
        "new_free_models": new_free_models,
        "price_drops": price_drops,
        "deprecated_in_profiles": deprecated_in_profiles,
        "coding_candidates": coding_candidates,
    }


def render_updates_markdown(diff: dict[str, Any]) -> str:
    """Render a human-readable docs/model-updates.md report."""
    lines = [
        "# OpenRouter Model Updates Report",
        "",
        f"- **Live catalog models:** {diff['total_live']}",
        f"- **New releases detected:** {len(diff['new_models'])}",
        f"- **New free models:** {len(diff['new_free_models'])}",
        f"- **Price drops:** {len(diff['price_drops'])}",
        f"- **Deprecated profile references:** {len(diff['deprecated_in_profiles'])}",
        "",
        "## Coding / Plan Candidates (`tools` + `>=128k` context)",
    ]
    if diff["coding_candidates"]:
        for mid in diff["coding_candidates"]:
            lines.append(
                f"- `{mid}` *(run `orp-gateway smoke-test --model {mid}` before promoting)*"
            )
    else:
        lines.append("- None in this diff.")

    lines.extend(["", "## Price Drops"])
    if diff["price_drops"]:
        for item in diff["price_drops"]:
            lines.append(
                f"- `{item['id']}`: prompt `{item['old_prompt']}` -> `{item['new_prompt']}`"
            )
    else:
        lines.append("- None in this diff.")

    lines.extend(["", "## Deprecated Profile References"])
    if diff["deprecated_in_profiles"]:
        for dep in diff["deprecated_in_profiles"]:
            lines.append(f"- `{dep['role']}` references missing model `{dep['model']}`")
    else:
        lines.append("- None.")

    return "\n".join(lines) + "\n"


def sync_models(
    settings: Settings,
    *,
    apply: bool = False,
    report_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch OpenRouter models, compute diff, write report, and optionally apply safe updates."""
    live_models = fetch_catalog(settings.openrouter_base_url, transport=transport)
    snapshot_path = settings.data_dir / "catalog_snapshot.json"

    previous_models: list[dict[str, Any]] = []
    if snapshot_path.exists():
        previous_models = json.loads(snapshot_path.read_text(encoding="utf-8"))

    profiles = load_profiles(settings.profiles_path)
    diff = compute_catalog_diff(live_models, previous_models, profiles)

    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps(live_models, indent=2), encoding="utf-8")

    summary_str = (
        f"live={diff['total_live']}, new={len(diff['new_models'])}, "
        f"drops={len(diff['price_drops'])}, deprecated={len(diff['deprecated_in_profiles'])}"
    )
    db.record_catalog_snapshot(
        settings.db_path,
        model_count=diff["total_live"],
        diff_summary=summary_str,
    )

    target_report = (
        report_path if report_path is not None else BASE_DIR / "docs" / "model-updates.md"
    )
    target_report.parent.mkdir(parents=True, exist_ok=True)
    target_report.write_text(render_updates_markdown(diff), encoding="utf-8")

    applied_changes: list[str] = []
    if apply and diff["new_free_models"] and settings.profiles_path.exists():
        raw = yaml.safe_load(settings.profiles_path.read_text(encoding="utf-8")) or {}
        free_cfg = raw.get("profiles", {}).get("router/free")
        if isinstance(free_cfg, dict):
            existing_fb = list(free_cfg.get("fallbacks") or [])
            added = [m for m in diff["new_free_models"] if m not in existing_fb][:3]
            if added:
                free_cfg["fallbacks"] = [*existing_fb, *added]
                settings.profiles_path.write_text(
                    yaml.safe_dump(raw, sort_keys=False),
                    encoding="utf-8",
                )
                msg = f"Added free fallbacks: {', '.join(added)}"
                applied_changes.append(msg)
                db.record_profile_history(
                    settings.db_path,
                    profile="router/free",
                    change_summary=msg,
                    applied=True,
                )

    for candidate in diff["coding_candidates"]:
        db.record_profile_history(
            settings.db_path,
            profile="router/coding",
            change_summary=f"Candidate {candidate} requires smoke-test before promotion",
            applied=False,
        )

    diff["applied_changes"] = applied_changes
    diff["report_path"] = str(target_report)
    return diff


def list_free_models(
    settings: Settings,
    *,
    refresh: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Return available $0 / :free models from local snapshot or live OpenRouter catalog."""
    snapshot_path = settings.data_dir / "catalog_snapshot.json"
    models: list[dict[str, Any]] = []

    if refresh or not snapshot_path.exists():
        models = fetch_catalog(settings.openrouter_base_url, transport=transport)
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        snapshot_path.write_text(json.dumps(models, indent=2), encoding="utf-8")
    else:
        models = json.loads(snapshot_path.read_text(encoding="utf-8"))

    free_list = []
    for m in models:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        if _is_free_model(m) and _is_text_output_model(m):
            free_list.append(
                {
                    "id": str(m["id"]),
                    "name": str(m.get("name") or m["id"]),
                    "context_length": int(m.get("context_length") or 0),
                }
            )
    free_list.sort(key=lambda item: item["context_length"], reverse=True)
    return free_list
