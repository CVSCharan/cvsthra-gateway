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


def test_sync_envelope_credential_denylist_and_known_limitations() -> None:
    """Verify recursive denylist coverage and document schema-only security boundaries."""
    base_envelope = {
        "contract_version": "1.0.0",
        "resource_type": "routing_profile",
        "resource_id": "free-first-default",
        "revision": 1,
        "updated_at": "2026-12-28T10:00:00.000Z",
        "deleted_at": None,
        "origin": "gateway",
        "idempotency_key": "sync-op-12345678",
    }

    # Explicit denylisted keys must be rejected at any nesting depth (objects and arrays)
    for forbidden_key in (
        "api_key",
        "raw_secret",
        "refresh_token",
        "password",
        "authorization",
        "x-api-key",
        "openrouter_api_key",
        "gateway_api_key",
    ):
        nested_obj = {**base_envelope, "payload": {"nested": {forbidden_key: "redacted"}}}
        assert validate_contract("sync-envelope.schema.json", nested_obj), (
            f"Expected {forbidden_key} to be rejected in nested object"
        )
        nested_arr = {**base_envelope, "payload": {"items": [{forbidden_key: "redacted"}]}}
        assert validate_contract("sync-envelope.schema.json", nested_arr), (
            f"Expected {forbidden_key} to be rejected in nested array"
        )

    # Known limitation of schema-only denylists: camelCase, uppercase, un-denylisted aliases,
    # and arbitrary metadata strings are NOT blocked by JSON Schema alone. Phase 1B.3+
    # outbound sync MUST use an explicit allowlisted serializer rather than raw object dumps.
    for non_denylisted_payload in (
        {"metadata": {"description": "arbitrary-string"}},
        {"metadata": {"accessToken": "camelCase-alias"}},
        {"metadata": {"API_KEY": "uppercase-alias"}},
        {"metadata": {"access_token": "not-in-v1-denylist"}},
        {"metadata": {"client_secret": "not-in-v1-denylist"}},
    ):
        envelope = {**base_envelope, "payload": non_denylisted_payload}
        assert validate_contract("sync-envelope.schema.json", envelope) == []


def test_contract_boundary_edge_cases() -> None:
    """Verify strict types (no coercion), numeric bounds, nullability, formats, and versions."""
    # No silent string-to-integer or float-to-integer coercion
    assert validate_contract(
        "provider-account.schema.json",
        {
            "contract_version": "1.0.0",
            "id": "openrouter:default",
            "provider": "openrouter",
            "auth_type": "api_key",
            "billing_class": "free_inference",
            "status": "active",
            "priority": "100",
            "credential_present": True,
            "updated_at": "2026-12-28T10:00:00.000Z",
        },
    )

    # Numeric bounds on priority (0..10000)
    assert validate_contract(
        "provider-account.schema.json",
        {
            "contract_version": "1.0.0",
            "id": "openrouter:default",
            "provider": "openrouter",
            "auth_type": "api_key",
            "billing_class": "free_inference",
            "status": "active",
            "priority": 10001,
            "credential_present": True,
            "updated_at": "2026-12-28T10:00:00.000Z",
        },
    )

    # Nullability: request_id allows null in ErrorEnvelope, but non-nullable error rejects null
    assert (
        validate_contract(
            "error-envelope.schema.json",
            {
                "contract_version": "1.0.0",
                "error": "Rate limited",
                "code": "RATE_LIMITED",
                "request_id": None,
                "retryable": True,
            },
        )
        == []
    )
    assert validate_contract(
        "error-envelope.schema.json",
        {
            "contract_version": "1.0.0",
            "error": None,
            "code": "RATE_LIMITED",
        },
    )

    # Additional properties rejected on strict schemas
    assert validate_contract(
        "error-envelope.schema.json",
        {
            "contract_version": "1.0.0",
            "error": "Rate limited",
            "code": "RATE_LIMITED",
            "unexpected_field": "nope",
        },
    )
