"""Cross-language canonical contract consumer tests (Phase 1B.1)."""

from __future__ import annotations

import copy

import pytest

from src.contracts_loader import (
    ContractIntegrityError,
    build_validator,
    load_canonical_fixtures,
    load_manifest,
    load_vendor_pin,
    validate_contract,
    verify_manifest_checksums,
)

EXPECTED_SCHEMAS = (
    "provider-account.schema.json",
    "routing-profile.schema.json",
    "usage-snapshot.schema.json",
    "sync-envelope.schema.json",
    "error-envelope.schema.json",
)


def test_manifest_and_vendor_pin_integrity() -> None:
    manifest = load_manifest(verify_checksums=True)
    assert manifest["contract_version"] == "1.0.0"
    assert manifest["schema_dialect"] == "https://json-schema.org/draft/2020-12/schema"
    assert tuple(sorted(manifest["schemas"].keys())) == tuple(sorted(EXPECTED_SCHEMAS))

    pin = load_vendor_pin()
    assert pin.source_repo == "CVSCharan/cvsthra-cloud"
    assert pin.source_branch == "feat/phase-1b-integration"
    assert pin.contract_version == "1.0.0"
    assert len(pin.source_commit_sha) == 40


def test_tampered_manifest_raises_integrity_error() -> None:
    manifest = copy.deepcopy(load_manifest(verify_checksums=True))
    manifest["schemas"]["provider-account.schema.json"]["sha256"] = "0" * 64
    with pytest.raises(ContractIntegrityError, match="Schema checksum mismatch"):
        verify_manifest_checksums(manifest)


def test_all_schemas_compile_and_forbid_raw_secrets() -> None:
    for schema_name in EXPECTED_SCHEMAS:
        validator = build_validator(schema_name, verify=True)
        assert validator.schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert validator.schema["additionalProperties"] is False
        props = validator.schema.get("properties", {})
        for forbidden in ("api_key", "raw_secret", "refresh_token"):
            assert forbidden not in props


def test_canonical_fixtures_match_cloud_ajv_results() -> None:
    corpus = load_canonical_fixtures(verify=True)
    assert corpus["contract_version"] == "1.0.0"
    fixtures = corpus["fixtures"]
    assert len(fixtures) >= 15

    for fixture in fixtures:
        errors = validate_contract(fixture["schema"], fixture["data"], verify=True)
        is_valid = len(errors) == 0
        assert is_valid is fixture["valid"], (
            f"Fixture {fixture['id']} ({fixture['schema']}) expected valid={fixture['valid']}, "
            f"got errors={errors}"
        )
