"""Offline canonical JSON Schema (Draft 2020-12) contract loader and validator."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker


class ContractIntegrityError(RuntimeError):
    """Raised when vendored contract files fail SHA-256 manifest verification."""


@dataclass(frozen=True)
class ContractPin:
    source_repo: str
    source_branch: str
    source_commit_sha: str
    contract_version: str


def _contracts_root() -> Any:
    return resources.files("src.contracts")


def _read_bytes(rel_path: str) -> bytes:
    node = _contracts_root()
    for part in Path(rel_path).parts:
        node = node.joinpath(part)
    return node.read_bytes()


def _read_json(rel_path: str) -> Any:
    return json.loads(_read_bytes(rel_path).decode("utf-8"))


def load_manifest(*, verify_checksums: bool = True) -> dict[str, Any]:
    """Load vendored contracts/manifest.json and optionally verify all SHA-256s."""
    manifest = _read_json("manifest.json")
    if verify_checksums:
        verify_manifest_checksums(manifest)
    return manifest


def load_vendor_pin() -> ContractPin:
    """Load upstream Cloud source commit pin metadata."""
    raw = _read_json("vendor_pin.json")
    return ContractPin(
        source_repo=raw["source_repo"],
        source_branch=raw["source_branch"],
        source_commit_sha=raw["source_commit_sha"],
        contract_version=raw["contract_version"],
    )


def verify_manifest_checksums(manifest: dict[str, Any] | None = None) -> None:
    """Verify SHA-256 digests of all vendored schemas and canonical fixtures."""
    if manifest is None:
        manifest = _read_json("manifest.json")

    for filename, meta in manifest.get("schemas", {}).items():
        actual = hashlib.sha256(_read_bytes(f"schemas/{filename}")).hexdigest()
        expected = meta["sha256"]
        if actual != expected:
            raise ContractIntegrityError(
                f"Schema checksum mismatch for {filename}: expected {expected}, got {actual}"
            )

    for filename, meta in manifest.get("fixtures", {}).items():
        actual = hashlib.sha256(_read_bytes(f"fixtures/{filename}")).hexdigest()
        expected = meta["sha256"]
        if actual != expected:
            raise ContractIntegrityError(
                f"Fixture checksum mismatch for {filename}: expected {expected}, got {actual}"
            )


def load_schema(schema_name: str, *, verify: bool = True) -> dict[str, Any]:
    """Load a canonical Draft 2020-12 JSON Schema from the vendored package."""
    if verify:
        load_manifest(verify_checksums=True)
    return _read_json(f"schemas/{schema_name}")


def build_validator(schema_name: str, *, verify: bool = True) -> Draft202012Validator:
    """Build a strict Draft 2020-12 validator with RFC 3339 date-time format checking."""
    schema = load_schema(schema_name, verify=verify)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_contract(schema_name: str, payload: Any, *, verify: bool = True) -> list[str]:
    """Validate payload against schema_name and return sorted error messages (empty if valid)."""
    validator = build_validator(schema_name, verify=verify)
    errors = sorted(validator.iter_errors(payload), key=lambda err: list(err.path))
    return [err.message for err in errors]


def load_canonical_fixtures(*, verify: bool = True) -> dict[str, Any]:
    """Load canonical-fixtures.json after optional manifest checksum verification."""
    if verify:
        load_manifest(verify_checksums=True)
    return _read_json("fixtures/canonical-fixtures.json")
