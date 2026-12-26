# Pixel CarrierSettings & Modem Capabilities Extractor (v2.1.0)

Automated extraction, accurate decoding, semantic version-to-version diffing, and an interactive web dashboard for Google Pixel carrier configurations, calling/network policy locks, and modem capabilities across **Exynos** (Pixel 6–10) and **MediaTek M90** (Pixel 11+) devices. See [`CHANGELOG.md`](CHANGELOG.md) for release notes.

---

## Returning After Months? Quick Runbook

Everything is automated via `uv` and surgical HTTP Range streaming — you never need to manually download 4 GB factory images anymore.

```bash
# 1. Check developers.google.com/android/ota and stream only new builds (~7–50 MB/device)
uv run pixel-extractor sync-otas --compile

# 2. Inspect what changed between the previous and latest builds
uv run pixel-extractor diff --device blazer
uv run pixel-extractor diff --device grizzly

# 3. Preview the interactive dashboard locally
uv run pixel-extractor serve
# → open http://localhost:8000/
```

If you just want to preview what new OTAs are available without downloading anything:

```bash
uv run pixel-extractor sync-otas --dry-run
```

---

## Supported Devices & Modem Architectures

| Generation | Codenames | Modem Family | Partition Format | Radio Capability Source |
| :--- | :--- | :--- | :--- | :--- |
| **Pixel 11 Series** | `grizzly` (11 Pro), `cubs` (11), `yogi` (11 Pro Fold), `kodiak` (11 Pro XL) | **MediaTek M90** (`a900a`) | **EROFS** (`vendor`), **ext4** (`modem`) | Statically decoded DRDI (`modem-bundle.img.gz` `SEGMmd1drdi_data`) + `vendor/etc/mdota/custom/*.mcfnwota` (`LID 0xe068`) |
| **Pixel 10 Series** | `blazer` (10 Pro), `mustang` (10 Pro XL), `frankel` (10), `rango` (10 Pro Fold), `stallion` (10a) | **Exynos 5400** | **ext4** | Shannon `uecapconfig/*.binarypb` (hashed, per-tier) + `ap_plmn_mapping.binarypb` + `cfg.db` |
| **Pixel 9 Series** | `caiman` (9 Pro), `komodo` (9 Pro XL), `tokay` (9), `comet` (9 Pro Fold) | **Exynos 5400** | **ext4** | Shannon `uecapconfig/*.binarypb` (hashed, per-tier) + `ap_plmn_mapping.binarypb` + `cfg.db` |
| **Pixel 9a / 8 / 7 / Fold** | `tegu`, `husky`, `shiba`, `akita`, `cheetah`, `panther`, `lynx`, `felix`, `tangorpro` | **Exynos 5300** | **ext4** | Shannon `uecapconfig/*.binarypb` (legacy shared) + `ap_plmn_mapping.binarypb` + `cfg.db` |
| **Pixel 6 Series** | `oriole`, `raven`, `bluejay` | **Exynos 5123** | **ext4** | Shannon `cfg.db` only |

> **Accuracy Guarantee:** We **never fabricate band combinations**. On MediaTek Pixel 11+, `vendor/etc/mdota/custom/*.mcfnwota` stores pruned 32-bit combo hashes (`LID 0xe068`) tagged by `<SBPID>_<MCC>_<MNC>` (`16` = EE, `15` = O2, `6` = Vodafone, `11` = Three). We stream `modem-bundle.img.gz` from the official OTA's `modem` partition, dynamically parse the 11 hardware DRDI NRRC capability tables inside `SEGMmd1drdi_data` (zero hardcoded offsets), filter strictly to UK-applicable sections (`MCC=234` or `NA`), and resolve the exact allowed 3GPP NR-CA and EN-DC combinations for each tier (`pro_sub6`, `base_sub6`, `fold_sub6`).

---

## Architecture

```mermaid
flowchart LR
    OTA["Google OTA Catalog<br/>developers.google.com/android/ota"] --> SYNC["pixel-extractor sync-otas"]
    LOCAL["Local factory/OTA ZIP"] --> EXT["extractor.py"]
    SYNC --> RANGE["ota.py: HTTP Range CrAU v2<br/>ext4 & pure-Python EROFS"]
    RANGE --> EXT
    EXT --> CS["CarrierSettings<br/>(.pb -> .toml)"]
    EXT --> UE["Exynos uecapconfig<br/>+ fixed 3GPP BCD PLMN"]
    EXT --> MCF["mcf.py: MediaTek DRDI + MCF<br/>-> mdota_manifest.toml + .md"]
    CS --> COMP["compiler.py<br/>docs/carrier_data.pb"]
    UE --> COMP
    MCF --> COMP
    COMP --> DIFF["differ.py<br/>CLI & PR Diff Reports"]
    COMP --> UI["docs/ Interactive Dashboard<br/>Policy Matrix · Spectrum · Diff"]
```

### How HTTP Range Extraction Works
Full Pixel OTA ZIPs store `payload.bin` uncompressed (`ZIP_STORED`). `pixel_extractor/ota.py` reads the ZIP/ZIP64 central directory and `CrAU` v2 `DeltaArchiveManifest`, maps destination block extents with `bisect`, and lazily fetches/decompresses only the blocks needed to traverse `/etc/CarrierSettings`, `/firmware/uecapconfig`, and `/etc/mdota/custom`:
- **~7 MB downloaded per EROFS Pixel 11 device** (out of a ~4 GB OTA ZIP)
- **~50 MB downloaded per ext4 device**, with `vendor` deduplicated once per `(build_id, modem_family)`

---

## CLI Reference

| Command | Description |
| :--- | :--- |
| `pixel-extractor sync-otas [--devices ...] [--country gb] [--dry-run] [--compile]` | Discover missing global OTAs from Google and stream them directly via HTTP Range requests. |
| `pixel-extractor extract-all [-i <zip-or-url>] [-c gb]` | Run CarrierSettings, modem config/MCF, and UE capability extraction for a local factory/OTA ZIP or HTTPS OTA URL. |
| `pixel-extractor extract-carrier-settings [-i <zip-or-url>] [-c gb]` | Extract only framework `CarrierSettings` (`.pb` + `.toml`, including `default.pb` & `others.pb`). |
| `pixel-extractor extract-uecaps [-i <zip-or-url>] [-c gb]` | Extract Shannon UE capabilities or MediaTek `mdota_manifest.toml`. |
| `pixel-extractor extract-cfg-db [-i <zip-or-url>]` | Extract Shannon `cfg.db` or MediaTek `mdota_manifest.toml`. |
| `pixel-extractor diff [--device blazer] [--build-a ...] [--build-b ...] [--carrier ee_gb] [--format text\|markdown\|json]` | Compute semantic diffs across builds (config keys, APNs, 4G/5G bands, NR-CA/EN-DC combos, MCF hashes). |
| `pixel-extractor diff-cfg <db1> <db2>` | Compare two Shannon SQLite `cfg.db` databases. |
| `pixel-extractor compile` | Build deterministic `docs/carrier_data.pb` (`DashboardArtifact` v1 gzip-JSON envelope). |
| `pixel-extractor serve` | Serve `docs/` locally at `http://localhost:8000/`. |

---

## Web Dashboard (`docs/`)

The static site under `docs/` loads the deterministic `DashboardArtifact` bundle (`docs/carrier_data.pb`, schema documented in [`docs/dashboard.proto`](docs/dashboard.proto)) and offers four focused views:

1. **Policy Matrix**: Device-first selectors with carrier-neutral filter chips (showing live profile counts) and plain-English policy pills for VoLTE (`Forced On · Hidden`), VoWiFi (`Default On · Mode Locked`), 5G SA / `5G+`, VoNR, UI/2G safety locks, radio summary, and `Δ N` OTA change buttons.
2. **UK Spectrum & Combos**: Side-by-side MNO band table (`EE`, `O2`, `Vodafone`, `Three`) plus a cross-carrier combo query bar (presets for `n75`, `B20 + B28`, `n28 + n78`, `n40`, `B32`) on both **Exynos 5300/5400** and statically decoded **MediaTek M90 (Pixel 11)** devices.
3. **What Changed**: Build-vs-Build and Device-vs-Device semantic diff explorer covering `CarrierSettings` keys, APNs, 4G/5G bands (highlighting `+n75`), NR-CA/EN-DC combos, and MediaTek MCF hashes.
4. **Carrier Inspector Drawer**: Accessible tabbed detail pane (`Policy Breakdown`, `Radio & Combos`, `APNs`, `Raw Config & Diff`) with keyboard navigation and browser Find-in-Page (`Cmd+F`) support across collapsed panels.

State is persisted in URL query parameters for shareable links:
`?device=<device_dir>&build=<build_id>&compare=<baseline_build_id>&view=<matrix|spectrum|diff>&carrier=<file.toml>`

---

## Repository Layout

```text
pixel_extractor/
├── __init__.py          # Package version (__version__ = "2.1.0")
├── cli.py               # CLI entry point (sync-otas, extract-*, diff, compile, serve, -V)
├── common.py            # Device codenames, modem families, build/image name parsers
├── ota.py               # OTA catalog scraper + HTTP Range CrAU v2 / ext4 / EROFS reader
├── mcf.py               # MediaTek MCF + static HBLR/DRDI 3GPP combo decoder & SHA-256 manifest
├── extractor.py         # CarrierSettings protobuf/TOML + Shannon uecapconfig decoders
├── compiler.py          # Policy derivation, PLMN radio mapping & deterministic PB writer
└── differ.py            # Semantic build-vs-build & cfg.db diff engine
docs/                    # Static GitHub Pages web showcase + dashboard.proto
extracted/               # Versioned extracted TOMLs, decoded uecaps & mdota_manifest.toml
tests/                   # Automated unit tests
.github/workflows/       # ci.yml, sync-otas.yml, release.yml
```

---

## Automated CI/CD & Release Process

Three GitHub Actions workflows keep the repo healthy and up to date automatically:

1. **[`.github/workflows/ci.yml`](.github/workflows/ci.yml)** — Runs on every PR and push to `main`:
   - `uv run ruff check .`
   - `uv run python -m unittest discover -s tests -v`
   - Determinism check verifying two consecutive `uv run pixel-extractor compile` runs produce identical SHA-256 digests for `docs/carrier_data.pb`.
2. **[`.github/workflows/sync-otas.yml`](.github/workflows/sync-otas.yml)** — Runs daily (`09:17 UTC`) and on manual `workflow_dispatch`:
   - Runs `uv run pixel-extractor sync-otas --compile`.
   - When new OTAs exist, generates a Markdown diff report (`uv run pixel-extractor diff --format markdown`), runs tests, and opens/updates a PR (`bot/sync-pixel-otas`).
3. **[`.github/workflows/release.yml`](.github/workflows/release.yml)** — Runs on push/merge to `main`:
   - Verifies tests pass with `uv sync --frozen`.
   - Compares `project.version` in `pyproject.toml` against the highest existing `vX.Y.Z` git tag and uses it as a version floor when explicitly bumped (e.g. forcing `v2.0.0`).
   - Uses `mathieudutour/github-tag-action@v6.2` with the `conventionalcommits` preset and custom rules (`#major`, `#minor`, `#patch`) to tag and create a GitHub Release automatically.
   - Recompiles and deploys `./docs` to GitHub Pages.

### Versioning & Release Checklist
- **Normal releases**: Merge conventional-commit PRs (`feat:` → minor, `fix:` → patch, `feat!:` / `BREAKING CHANGE:` / `#major` → major). `release.yml` tags and deploys automatically.
- **Explicit version bump (e.g. major `v2.0.0`)**:
  1. Update `version` in [`pyproject.toml`](pyproject.toml) and `__version__` in [`pixel_extractor/__init__.py`](pixel_extractor/__init__.py).
  2. Run `uv lock` so `uv.lock` matches (`uv sync --frozen` enforces this in CI).
  3. Update [`CHANGELOG.md`](CHANGELOG.md) and run `uv run ruff check . && uv run python -m unittest discover -s tests -v`.
  4. Commit with `feat!: ...` / `BREAKING CHANGE:` (and `#major` if desired) and push/merge to `main`.

---

## Adding a Future Pixel Generation (e.g. Pixel 12)

1. Open [`pixel_extractor/common.py`](pixel_extractor/common.py):
   - Add codenames to `CODENAMES`.
   - Map each codename to its modem family in `CODENAME_MODEM_FAMILY` (adding a new `MODEM_*` constant if it ships a new modem architecture).
   - Add the new generation rank in `get_device_sort_rank()` and append codenames to `DEFAULT_SYNC_DEVICES`.
2. Update `parse_android_version()` if a new Android major branch letter is introduced.
3. Run `uv run pixel-extractor sync-otas --devices <new_codename> --dry-run` to confirm catalog parsing.
4. Run `uv run ruff check . && uv run python -m unittest discover -s tests -v`.

---

## Development & Testing

```bash
uv sync --frozen
uv run ruff check .
uv run python -m unittest discover -s tests -v
```

---

## Credits & Acknowledgements

The native TOML carrier-settings schema is designed for compatibility with **[pixel-carriersettings-toolbox](https://github.com/h4wkd3v/pixel-carriersettings-toolbox)**.
