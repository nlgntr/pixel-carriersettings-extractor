# Changelog

All notable changes to `pixel-carriersettings-extractor` are documented in this file.
Versioning follows [Semantic Versioning](https://semver.org/) and is enforced automatically by [`.github/workflows/release.yml`](.github/workflows/release.yml).

## v2.1.6 — 2026-12-26

### Changed
- **Diff-driven combo chip highlighting**: Replaced the hardcoded `.highlight-n75` rule in `docs/app.js` and `docs/index.css` with `.combo-added`. Band combinations are now highlighted in green only when newly added compared to the active `COMPARE VS` baseline build (with an accessible label and tooltip), and stay neutral otherwise.

---

## v2.1.5 — 2026-12-26

### Fixed
- **MediaTek 32 KB NW-OTA chunk bleed**: `pixel_extractor/mcf.py` now parses packed `0xCCAA` / `0x6B73` sub-record boundaries inside 32 KB `.mcfnwota` sections instead of attributing all hashes in a chunk to the chunk's first tag. Previously, foreign operator sub-records sharing the same chunk leaked into UK/NA profiles (`15_214_05` Movistar Spain into O2 UK `15_NA_NA`, `6_204_04` Vodafone NL into Vodafone UK `6_NA_NA`, and `11_232_05` Three AT into Three UK `11_NA_NA`).
- **Re-extracted Aug 2026 & Dec 2026 Pixel 11 DRDI manifests**: Regenerated `mdota/mdota_manifest.toml`, `mdota/markdown/*.md`, and `docs/carrier_data.pb` with exact UK `*_NA_NA` combo counts (`EE`: `506` hashes / `90` combos, `O2 UK`: `684` / `250`, `Vodafone UK`: `927` / `344`, `Three UK`: `402` / `175`).

---

## v2.1.4 — 2026-12-26

### Fixed
- **Repository link fix**: Updated `pixel-carriersettings-toolbox` URL to `https://github.com/vorot93/pixel-carriersettings-toolbox` in `docs/index.html` and `README.md`.

---

## v2.1.3 — 2026-12-26

### Fixed
- **Carrier Inspector `Policy Breakdown` key wrapping**: Increased `.kv-key` `max-width` from `55%` to `78%` so long snake_case policy keys (`carrier_default_wfc_ims_enabled`, `support_wfc_in_intl_roaming`, `editable_enhanced_4g_lte`, `carrier_nr_availabilities`, etc.) stay on a single line inside 2-column inspector cards.

---

## v2.1.2 — 2026-12-26

### Fixed
- **Carrier Inspector `Raw Config & Diff` layout**: Scoped `.search-field` flex basis strictly to `.toolbar` so the drawer's filter input stays single-line with its search icon properly centered, preserved full readability of long snake_case config keys (e.g. `5g_icon_configuration`) in `.kv-row`, and moved `.diff-card-body` disclosure overrides into CSS.
- **Zero GitHub Actions annotations**: Upgraded workflow actions to Node.js 24 releases (`checkout@v7`, `setup-uv@v10.4.2`, `configure-pages@v6`, `upload-pages-artifact@v5`, `deploy-pages@v5`, `create-pull-request@v8`, `github-tag-action@v7`) and formatted `custom_release_rules` as a comma-separated list (`#major:major,#minor:minor,#patch:patch`).

---

## v2.1.1 — 2026-12-26

### Fixed
- **Canonical MediaTek MCF baseband labels**: Stripped glued per-file MCF compiler timestamps (`2026.0717.*` / `2026.1007.*`) in `pixel_extractor/mcf.py` and prioritized `carrier_config_*` (`MCF_IMG_MD_Label`) so top-level `modem_build`, per-operator `modem_build`, Markdown sheets, `UK Spectrum & Combos`, and Carrier Inspector all display the same canonical baseband label.
- **Dashboard favicon & GitHub icon**: Added `docs/favicon.svg` (eliminating the `/favicon.ico` 404), pinned Lucide to `1.96.0`, and replaced the removed `data-lucide="github"` icon with an inline Octocat SVG (eliminating repeated console warnings).
- **Aligned OTA diff counts & newly added carrier UX**: Included added/removed carriers in `#diff-tab-count` and `Changed in OTA` counts so they match the `What Changed` list (`28` instead of `27`), added a `+ New` badge in the Policy Matrix `Changes` column, and added an explanatory banner in `Raw Config & Diff` for newly added carrier profiles.
- **Header select dropdown truncation**: Widened `BUILD` and `COMPARE VS` selects on desktop so full build IDs (`CP4A.261205.008.B2`, `CD1A.260714.001.A9`) display without clipping.

---

## v2.1.0 — 2026-12-26

### Added
- **Static MediaTek M90 (`a900a` / `MT6986D`) carrier combo decoding**: `pixel_extractor/mcf.py` now parses `HBLR` `modem-bundle.img.gz` (`SEGMmd1drdi_data`) dynamically with zero hardcoded offsets and joins `16`-byte `MtkNrrcComboRecord` descriptors (`3`-byte EUTRA + `4`-byte NR components) against UK-filtered `vendor/etc/mdota/custom/*.mcfnwota` (`LID 0xe068`) hash lists (`MCC=234` or `NA`, excluding foreign MCC sections). Resolves exact per-tier NR-CA and EN-DC combinations (`pro_sub6`, `base_sub6`, `fold_sub6`) for all 4 UK MNOs and their MVNOs on Pixel 11 (`grizzly`, `kodiak`, `cubs`, `yogi`), revealing `n75` SDL support enabled on Vodafone, Three, and O2 UK on Pixel 11 MediaTek M90 (while absent on EE UK).
- **Aug 2026 Pixel 11 Pro XL (`kodiak`) & DRDI baseline**: Extracted `pixel_11_pro_xl_kodiak` carrier settings and decoded DRDI manifests + Markdown sheets for both August 2026 (`cd1a.260714.001.a9`) and December 2026 (`cp4a.261205.008.b2`).
- **Full MediaTek spectrum & combo explorer in dashboard**: `docs/` now renders the UK MNO Spectrum Matrix, Cross-Carrier Band Combo Query, and Inspector combo lists on Pixel 11 devices alongside compact MCF metadata (`SBPID`, `modem_build`, matched hashes, SHA-256).

### Changed
- **Removed hardcoded highlight cards**: Removed the `#highlights-grid` banner strip (which previously singled out EE and O2) from the Policy Matrix view so the table sits immediately front and center, and moved live carrier-neutral counts directly into the quick-filter chips.

---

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
