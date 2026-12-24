# ECC Security Utilities Provenance

- **Upstream Repository:** `https://github.com/affaan-m/ECC` (`CVSCharan/ECC`)
- **Pinned Revision:** `88e768f5966094ce7ee163d205ce61c0a566ae31` (`v2.2.3`, MIT)

| Local Path | Upstream Path | Upstream SHA-256 | Local SHA-256 | Modification Summary |
| :--- | :--- | :--- | :--- | :--- |
| `engineering/security/scan-supply-chain-iocs.js` | `scripts/ci/scan-supply-chain-iocs.js` | `8e15f0374688698d97e1c374ad86b43fbacbc3691c98d26d0b10fb714adfd017` | `8e15f0374688698d97e1c374ad86b43fbacbc3691c98d26d0b10fb714adfd017` | Unchanged upstream copy (`--root` supported natively) |
| `engineering/security/check-unicode-safety.js` | `scripts/ci/check-unicode-safety.js` | `3d02cb033010678e3f23a15908508dcca89c339ff66c5b8f2d3aaa3468a0d464` | `f2a3a1f0574c136e04e3ccde5b1c45fda4ebfb24f7e75780315c2ab0d3466736` | Added `--root <dir>` CLI flag before `ECC_UNICODE_SCAN_ROOT` fallback |
| `engineering/security/validate-no-personal-paths.js` | `scripts/ci/validate-no-personal-paths.js` | `4d0bfc417528772be739b88dba0cff1ada1d44ba3f0ba14f8df9e0a7655cb337` | `48f5624087c7c64765e31154c6009b038cf1dc935b816e31680fd379c1796360` | Parameterized `--root <dir>` across macOS/Linux/Windows user-path patterns |
