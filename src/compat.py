"""CVSTHRA <-> ORP local backward-compatibility helpers (Gate 0.1F.1)."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path

logger = logging.getLogger("cvsthra.compat")


def resolve_compat_env(
    new_key: str,
    old_key: str,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve CVSTHRA_* with fallback to ORP_*; warn without logging secret values."""
    env = os.environ if environ is None else environ
    new_val = env.get(new_key)
    old_val = env.get(old_key)
    has_new = new_val is not None and new_val != ""
    has_old = old_val is not None and old_val != ""
    if has_new and has_old and new_val != old_val:
        logger.warning(
            "Conflicting env vars %s and legacy %s are both set; using %s.",
            new_key,
            old_key,
            new_key,
        )
    if has_new:
        return new_val
    if has_old:
        return old_val
    return None


def resolve_compat_header(
    headers: Mapping[str, str],
    new_name: str,
    old_name: str,
) -> str | None:
    """Read header with deterministic precedence X-Cvsthra-* > X-Orp-*."""
    new_val = headers.get(new_name)
    if new_val:
        return new_val
    old_val = headers.get(old_name)
    if old_val:
        return old_val
    return None


def set_dual_compat_header(
    resp_headers: MutableMapping[str, str],
    suffix: str,
    value: str,
) -> None:
    """Emit both X-Cvsthra-<suffix> and legacy X-Orp-<suffix> during transition."""
    resp_headers[f"X-Cvsthra-{suffix}"] = value
    resp_headers[f"X-Orp-{suffix}"] = value


def preserve_app_dir(
    new_appname: str,
    old_appname: str,
    resolver: Callable[[str], Path],
) -> Path:
    """Preserve existing legacy app directory so SQLite/config data is never orphaned."""
    new_dir = resolver(new_appname)
    old_dir = resolver(old_appname)
    if not new_dir.exists() and old_dir.exists():
        return old_dir
    return new_dir
