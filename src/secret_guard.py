"""Outbound secret-redaction firewall before forwarding prompts to upstream providers."""

from __future__ import annotations

import re
from typing import Any

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Private key PEM blocks
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\\s\\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    # OpenRouter / OpenAI / Anthropic API keys
    re.compile(r"\\bsk-or-v1-[A-Za-z0-9_-]{16,}\\b"),
    re.compile(r"\\bsk-(?:proj|ant|live|test)-[A-Za-z0-9_-]{16,}\\b"),
    re.compile(r"\\bsk-[A-Za-z0-9]{24,}\\b"),
    # GitHub tokens, including stateless JWT-like tokens with dots and hyphens
    re.compile(r"\\bgh[pousr]_[A-Za-z0-9._-]{20,}\\b"),
    re.compile(r"\\bgithub_pat_[A-Za-z0-9_]{20,}\\b"),
    # AWS Access Key ID
    re.compile(r"\\bAKIA[0-9A-Z]{16}\\b"),
    # Google API key
    re.compile(r"\\bAIza[0-9A-Za-z_-]{35}\\b"),
    # Slack tokens
    re.compile(r"\\bxox[baprs]-[0-9A-Za-z-]{16,}\\b"),
)


def redact_text(text: str) -> tuple[str, int]:
    """Redact known secret/credential patterns from text and return (cleaned, count)."""
    if not text:
        return text, 0
    total = 0
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        cleaned, hits = pattern.subn("[REDACTED_SECRET]", cleaned)
        total += hits
    return cleaned, total


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Recursively redact secrets in OpenAI-style chat messages without mutating input."""
    total = 0
    out: list[dict[str, Any]] = []
    for msg in messages:
        copy = dict(msg)
        content = copy.get("content")
        if isinstance(content, str):
            copy["content"], hits = redact_text(content)
            total += hits
        elif isinstance(content, list):
            new_parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    p_copy = dict(part)
                    p_copy["text"], hits = redact_text(str(part.get("text", "")))
                    total += hits
                    new_parts.append(p_copy)
                else:
                    new_parts.append(part)
            copy["content"] = new_parts
        out.append(copy)
    return out, total
