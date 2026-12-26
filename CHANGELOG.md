# Changelog

All notable changes to `pixel-carriersettings-extractor` are documented in this file.
Versioning follows [Semantic Versioning](https://semver.org/) and is enforced automatically by [`.github/workflows/release.yml`](.github/workflows/release.yml).

## v2.0.0 — 2026-12-26

### Breaking Changes
- **Verified MediaTek MCF manifests replace fabricated Pixel 11 UE capability files**: Removed hardcoded Exynos-cloned `uecaps/markdown/*.md` files from Pixel 11 builds (`cd1a.260714.001.a9`) and untracked raw `.mcf*` binaries. Pixel 11+ builds now emit a verified `mdota/mdota_manifest.toml` containing real baseband version strings, UK SBPID mappings, pruned combo-hash counts (`0xe068`), and SHA-256 digests.
- **Strict MVNO isolation in compiled database**: Removed cross-carrier MNO config merging (`mcc_mnc_to_parent`) into standalone MVNO profiles. Each carrier profile now layers only Android's genuine `default.pb` defaults underneath its own `<carrier>.pb`.
- **Dashboard payload schema (`docs/carrier_data.pb`)**: Remains wrapped in the deterministic `DashboardArtifact` v1 gzip-JSON envelope, now extended with top-level `devices_index`, per-carrier `policy` breakdowns, `radio_source` provenance, `features.policy_locked`, and verified `mdota` metadata.

### Added
- **Automated HTTP-Range OTA streaming (`pixel_extractor/ota.py`, `pixel-extractor sync-otas`)**: Checks `developers.google.com/android/ota` (excluding carrier forks by default), reads ZIP/ZIP64 central directories and `CrAU` v2 `DeltaArchiveManifest`s, and streams only needed blocks for `ext4` (Pixel 6–10) and uncompressed `EROFS` (Pixel 11+, with `fsck.erofs` fallback for compressed images).
- **December 2026 dataset (`CP4A.261205.008.*`)**: Synced all 17 global Pixel 8, 9, 10, and 11 builds (revealing O2 UK `n75` enablement on Pixel 10 Pro, Pixel 9 Pro, and Pixel 10a while absent on standard Pixel 10 and Pixel 9, plus EE's `5G_Plus` / `nr_advanced_sa_icon_supported` and `carrier_default_2g_protection_enabled` additions).
- **MediaTek MCF parser (`pixel_extractor/mcf.py`)**: Extracts verified TLV headers, modem builds, target tags, LID IDs, combo-hash entry counts, and SHA-256 checksums.
- **Upgraded semantic differ (`pixel_extractor/differ.py`)**: Supports `--device`, `--build-a`, `--build-b`, `--carrier`, and `--format {text,markdown,json}` across configs, APNs, 4G/5G bands, NR-CA/EN-DC combos, and MCF hashes.
- **Redesigned web dashboard (`docs/`)**: Device-first navigation, shareable URL query state, Policy Matrix (plain-English lock/toggle badges), UK Spectrum & Combos explorer (side-by-side MNO band table + cross-carrier combo search + honest MediaTek MCF panel), What Changed diff view (build-vs-build & device-vs-device), and accessible Carrier Inspector drawer.
- **CI & automated OTA sync workflows**: Added [`.github/workflows/ci.yml`](.github/workflows/ci.yml) (ruff, tests, deterministic compile SHA-256 check) and [`.github/workflows/sync-otas.yml`](.github/workflows/sync-otas.yml) (daily OTA sync PRs with Markdown diff bodies).
- **CLI version flag**: Added `-V` / `--version` to `pixel-extractor`.
- **Unit test suite**: Expanded tests covering 3GPP TBCD PLMN decoding, signed/packed varints, packed band feature-set indices, structural UE tier classification, MediaTek MCF parsing, synthetic EROFS (`FLAT_PLAIN`, `FLAT_INLINE`, `CHUNK_BASED`), `CrAU` lazy streams, OTA catalog filtering, policy derivation, semantic diffing, and package version consistency.

### Fixed
- **3GPP TBCD PLMN decoding (`bcd_to_plmn`)**: Corrected big-endian octet/nibble ordering so `ap_plmn_mapping.binarypb` decodes accurate MCC-MNC values (e.g. `234-30`, `234-10`, `234-15`, `234-20`, `310-170`, `440-10`, `302-721`).
- **Signed & packed varint decoding**: `parse_int_array()` now handles packed varints and signed 64-bit two's-complement negative integers; `parse_band_config()` parses all packed feature-set indices and LTE bandwidth classes without inventing fallback MIMO/QAM values.
- **Modem-family scoping**: Structural UE classification prevents Exynos 5400 profiles from ever leaking onto MediaTek Pixel 11 devices.
- **Release workflow tagging**: Updated [`.github/workflows/release.yml`](.github/workflows/release.yml) to honour a `pyproject.toml` version floor, switch `github-tag-action` to `conventionalcommits` preset, support `#major`/`#minor`/`#patch` rules, and run tests via `uv`.
- **August 2026 build-date heuristic**: Scoped the August release date override strictly to `cd1a.260714.*` so later Pixel 11 builds (`260905`–`261205`) resolve to their true release months.

---

## v1.0.0 – v1.11.0 (Historical)
- **v1.11.0**: Initial Pixel 11 series (`grizzly`, `cubs`, `yogi`, `kodiak`) carrier-settings extraction and EROFS support.
- **v1.10.0**: Added Android 17 `2026-08` (`CP2A.260805.005`) UK carrier settings and UE capabilities.
- **v1.9.x**: Deterministic `docs/carrier_data.pb` gzip-JSON protobuf artifact, local `serve` CLI command, and stdlib HTML index generation.
- **v1.0.0 – v1.8.0**: Initial Exynos `CarrierSettings`, `cfg.db`, and `uecapconfig` extraction pipeline and static web dashboard for Pixel 6–10 series.
