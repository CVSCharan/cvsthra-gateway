"""Development-time provenance verification for vendored canonical contracts.

Compares the vendored bundle in ``src/contracts/`` against a trusted local
``cvsthra-cloud`` checkout at the pinned commit SHA in ``vendor_pin.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_against_cloud_repo(gateway_root: Path, cloud_root: Path) -> None:
    contracts_dir = gateway_root / "src" / "contracts"
    pin = json.loads((contracts_dir / "vendor_pin.json").read_text("utf-8"))
    pinned_sha = pin["source_commit_sha"]

    manifest_bytes = (contracts_dir / "manifest.json").read_bytes()
    upstream_manifest = subprocess.check_output(
        ["git", "-C", str(cloud_root), "show", f"{pinned_sha}:contracts/manifest.json"]
    )
    if sha256_bytes(manifest_bytes) != sha256_bytes(upstream_manifest):
        raise SystemExit(f"Manifest mismatch against {pin['source_repo']}@{pinned_sha}")

    manifest = json.loads(manifest_bytes.decode("utf-8"))
    for filename, meta in manifest["schemas"].items():
        local_bytes = (contracts_dir / "schemas" / filename).read_bytes()
        upstream_bytes = subprocess.check_output(
            [
                "git",
                "-C",
                str(cloud_root),
                "show",
                f"{pinned_sha}:contracts/schemas/{filename}",
            ]
        )
        if local_bytes != upstream_bytes or sha256_bytes(local_bytes) != meta["sha256"]:
            raise SystemExit(f"Schema provenance mismatch for {filename}")

    for filename, meta in manifest["fixtures"].items():
        local_bytes = (contracts_dir / "fixtures" / filename).read_bytes()
        upstream_bytes = subprocess.check_output(
            [
                "git",
                "-C",
                str(cloud_root),
                "show",
                f"{pinned_sha}:contracts/fixtures/{filename}",
            ]
        )
        if local_bytes != upstream_bytes or sha256_bytes(local_bytes) != meta["sha256"]:
            raise SystemExit(f"Fixture provenance mismatch for {filename}")

    print(
        f"PROVENANCE_VERIFIED: {len(manifest['schemas'])} schemas and "
        f"{len(manifest['fixtures'])} fixture bundles match "
        f"{pin['source_repo']}@{pinned_sha}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cloud-repo",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "cvsthra-cloud",
        help="Path to trusted local cvsthra-cloud repository checkout",
    )
    args = parser.parse_args()
    gateway_root = Path(__file__).resolve().parents[1]
    verify_against_cloud_repo(gateway_root, args.cloud_repo.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
