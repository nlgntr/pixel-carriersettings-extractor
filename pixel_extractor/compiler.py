#!/usr/bin/env python3
"""Compiler module to parse extracted carrier configs, UE profiles, and MCF manifests into docs/carrier_data.pb."""

from __future__ import annotations

import glob
import gzip
import html
import json
import os
import tomllib
from dataclasses import asdict, dataclass, field
from typing import Any

from .common import (
    CODENAMES,
    MODEM_EXYNOS_5123,
    MODEM_EXYNOS_5300,
    MODEM_EXYNOS_5400,
    MODEM_FAMILY_LABELS,
    MODEM_MEDIATEK_M90,
    get_device_sort_rank,
    get_friendly_build_name,
    get_modem_family,
)

# WFC mode enum values from Android CarrierConfigManager.
WFC_MODE_LABELS: dict[int, str] = {
    0: "Wi-Fi Only",
    1: "Mobile Preferred",
    2: "Wi-Fi Preferred",
}


@dataclass
class BandCapability:
    """Represents a single frequency band's hardware/carrier aggregation capabilities."""

    band: str
    dl_mimo: str
    dl_bw: str
    dl_qam: str
    ul_mimo: str
    ul_bw: str
    ul_qam: str


@dataclass
class UeCapabilitySummary:
    """Represents a summary of parsed Shannon UE radio carrier aggregation capabilities."""

    filename: str
    carrier: str
    profile_key: str = ""
    modem_family: str = MODEM_EXYNOS_5400
    device: str = "Unknown Device"
    hardware_tier: str = "Unknown Tier"
    lte_bands: list[str] = field(default_factory=list)
    nr_bands: list[str] = field(default_factory=list)
    max_mimo_dl: int = 4
    max_modulation_dl: str = "QAM256 DL"
    dual_low_band_ca: bool = False
    combos_count: int = 0
    nr_ca_combos: list[str] = field(default_factory=list)
    endc_combos: list[str] = field(default_factory=list)
    band_caps: list[BandCapability] = field(default_factory=list)
    modem_config_version: int = 0


def _profile_key_from_filename(filename: str) -> str:
    """Extracts the canonical profile prefix (e.g. 'O2_UK') from a uecap filename."""
    stem = os.path.basename(filename).replace(".md", "").replace(".binarypb", "")
    parts = stem.rsplit("_", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return parts[0]
    return stem


def parse_uecap_markdown(filepath: str) -> UeCapabilitySummary:
    """Parses key summaries out of a decoded Shannon UE Capability markdown sheet.

    Args:
        filepath: Absolute or relative path to the capability markdown file.

    Returns:
        A structured :class:`UeCapabilitySummary` dataclass containing parsed parameters.
    """
    with open(filepath, encoding="utf-8") as f:
        content = f.read()

    filename = os.path.basename(filepath)
    profile_key = _profile_key_from_filename(filename)
    stem = filename.replace(".md", "")
    parts = stem.rsplit("_", 1)
    is_hashed = len(parts) == 2 and parts[1].isdigit()
    modem_family = MODEM_EXYNOS_5400 if is_hashed else MODEM_EXYNOS_5300

    carrier_part = profile_key.split("_")[0]
    if carrier_part == "3":
        carrier_part = "Three"
    elif carrier_part == "VF":
        carrier_part = "Vodafone"

    summary = UeCapabilitySummary(
        filename=filename,
        carrier=carrier_part,
        profile_key=profile_key,
        modem_family=modem_family,
    )

    current_section = None
    for line in content.splitlines():
        line_strip = line.strip()

        if line_strip.startswith("###"):
            if "NR-CA" in line_strip or "Carrier Aggregation" in line_strip:
                current_section = "nr_ca"
            elif "EN-DC" in line_strip or "Dual Connectivity" in line_strip:
                current_section = "endc"
            else:
                current_section = None
            continue
        elif line_strip.startswith("##"):
            if "Band Capabilities" in line_strip:
                current_section = "band_caps"
            else:
                current_section = None
            continue

        if current_section == "band_caps":
            if line_strip.startswith("|") and "Band" not in line_strip and "---" not in line_strip:
                cols = [p.strip() for p in line_strip.split("|")[1:-1]]
                if len(cols) >= 7:
                    dl_bw = "N/A" if cols[2] in ("0 MHz", "0") else cols[2]
                    ul_bw = "N/A" if cols[5] in ("0 MHz", "0") else cols[5]
                    ul_mimo = "N/A" if ul_bw == "N/A" and "SDL" not in cols[4] else cols[4]
                    ul_qam = "N/A" if ul_bw == "N/A" else cols[6]
                    summary.band_caps.append(
                        BandCapability(
                            band=cols[0],
                            dl_mimo=cols[1],
                            dl_bw=dl_bw,
                            dl_qam=cols[3],
                            ul_mimo=ul_mimo,
                            ul_bw=ul_bw,
                            ul_qam=ul_qam,
                        )
                    )
            continue

        if line_strip.startswith("- "):
            if current_section == "nr_ca":
                combo = line_strip[2:].strip()
                if combo:
                    summary.nr_ca_combos.append(combo)
                continue
            elif current_section == "endc":
                combo = line_strip[2:].strip()
                if combo:
                    summary.endc_combos.append(combo)
                continue

            if "**Likely Device Model**" in line_strip:
                summary.device = line_strip.split(":", 1)[1].strip()
            elif "**Hardware Tier**" in line_strip:
                summary.hardware_tier = line_strip.split(":", 1)[1].strip()
            elif "**Dual Low-Band CA**" in line_strip:
                summary.dual_low_band_ca = "yes" in line_strip.split(":", 1)[1].strip().lower()
            elif "**Supported Bands**" in line_strip:
                bands_str = line_strip.split(":", 1)[1].strip()
                bands = [b.strip() for b in bands_str.split(",") if b.strip()]
                summary.lte_bands = [b for b in bands if b.startswith("B")]
                summary.nr_bands = [b for b in bands if b.startswith("n")]
            elif "**Max DL MIMO**" in line_strip:
                mimo_str = line_strip.split(":", 1)[1].strip()
                if "4x4" in mimo_str:
                    summary.max_mimo_dl = 4
                elif "2x2" in mimo_str:
                    summary.max_mimo_dl = 2
            elif "**Max Modulation**" in line_strip:
                summary.max_modulation_dl = line_strip.split(":", 1)[1].strip()
            elif "**Total Combinations**" in line_strip:
                combos_str = line_strip.split("(")[0].split(":", 1)[1].strip()
                if combos_str.isdigit():
                    summary.combos_count = int(combos_str)
            elif "**Modem Config Version**" in line_strip:
                version_str = line_strip.split(":", 1)[1].strip()
                try:
                    summary.modem_config_version = int(version_str)
                except (ValueError, TypeError):
                    summary.modem_config_version = 0

    return summary


def load_plmn_to_profile_map(build_path: str) -> dict[str, str]:
    """Loads MCC-MNC -> Shannon profile key mappings from ``ap_plmn_mapping.md``."""
    mapping_path = os.path.join(build_path, "uecaps", "markdown", "ap_plmn_mapping.md")
    plmn_map: dict[str, str] = {}
    if not os.path.exists(mapping_path):
        return plmn_map
    try:
        with open(mapping_path, encoding="utf-8") as f:
            data = tomllib.loads(f.read())
        for entry in data.get("mapping", []):
            profile = str(entry.get("profile", "")).strip()
            if not profile:
                continue
            for plmn in entry.get("plmns", []):
                normalized = str(plmn).replace("-", "").strip()
                if normalized:
                    plmn_map[normalized] = profile
    except Exception as exc:
        print(f"Warning: Failed to parse {mapping_path}: {exc}")
    return plmn_map


# Supplemental MVNO -> physical radio host fallback ONLY when an MVNO uses a distinct MNC
# not present in ap_plmn_mapping.binarypb.
_MVNO_HOST_FALLBACK: dict[str, str] = {
    "23426": "EE",  # LycaMobile (EE)
    "23440": "EE",  # Spusu (EE)
    "23405": "EE",  # Spitfire (EE)
    "23427": "EE",  # Truphone/TCL (EE)
    "23471": "EE",  # ESN (EE)
    "23418": "EE",  # Cloud9 (EE)
    "23450": "EE",  # JT
    "23457": "O2_UK",  # Sky Mobile (O2)
    "23438": "O2_UK",  # Virgin Mobile UK (O2)
    "23439": "3_UK",  # Gamma Telecom (Three)
}


def match_uecaps_to_carrier(
    toml_filename: str,
    uecap_summaries: list[UeCapabilitySummary],
) -> list[UeCapabilitySummary]:
    """Fuzzy matches a carrier TOML filename (e.g. ee_gb.toml) to parsed UE capability summaries."""
    toml_base = toml_filename.lower().replace(".toml", "").replace("_gb", "").replace("_us", "").replace("_de", "")
    matches = []

    is_uk_carrier = toml_filename.lower().endswith("_gb.toml")
    non_uk_suffixes = ("_de", "_at", "_ie", "_mx", "_fr", "_nl", "_dk", "_no", "_se", "_us")

    for summary in uecap_summaries:
        carrier_lower = summary.carrier.lower()
        fn_clean = summary.filename.lower().replace(".md", "")
        if is_uk_carrier and any(fn_clean.endswith(sfx) for sfx in non_uk_suffixes):
            continue
        first_part = fn_clean.split("_")[0]
        if toml_base == carrier_lower or toml_base == first_part:
            matches.append(summary)
        elif toml_base == "h3" and (first_part in ("3", "three") or carrier_lower == "three"):
            matches.append(summary)
        elif toml_base in ("o2postpaid", "o2prepaid") and (first_part == "o2" or carrier_lower == "o2"):
            matches.append(summary)
        elif toml_base == "vodafone" and (first_part in ("vf", "vodafone") or carrier_lower == "vodafone"):
            matches.append(summary)
        elif toml_base == "ee" and (first_part == "ee" or carrier_lower == "ee"):
            matches.append(summary)

    return matches


def _filter_uecaps_for_device(
    summaries: list[UeCapabilitySummary],
    codename: str,
    friendly_name: str,
) -> list[UeCapabilitySummary]:
    """Filters Shannon UE capability profiles strictly to match a device's modem family and model."""
    modem_fam = get_modem_family(codename)
    if modem_fam in (MODEM_MEDIATEK_M90, MODEM_EXYNOS_5123):
        return []

    target_name = friendly_name.split("(")[0].strip().lower()
    matched: list[UeCapabilitySummary] = []
    for cap in summaries:
        if cap.modem_family != modem_fam:
            continue
        supported = [item.strip().lower() for item in cap.device.split(",") if item.strip()]
        if target_name in supported:
            matched.append(cap)
    return matched


def _derive_carrier_policy(
    configs: dict[str, Any],
    default_configs: dict[str, Any],
    settings: dict[str, Any],
) -> tuple[dict[str, bool], dict[str, Any]]:
    """Derives authentic feature booleans and rich plain-English policy metadata.

    Only layers genuine Android ``default.pb`` defaults underneath the carrier's own
    config values — never merges another carrier's MNO settings into an MVNO.
    """
    def _get(key: str, fallback: Any = None) -> Any:
        if key in configs:
            return configs[key]
        if key in default_configs:
            return default_configs[key]
        return fallback

    def _get_nested(section: str, key: str, fallback: Any = None) -> Any:
        sec_cfg = configs.get(section)
        if isinstance(sec_cfg, dict) and key in sec_cfg:
            return sec_cfg[key]
        sec_def = default_configs.get(section)
        if isinstance(sec_def, dict) and key in sec_def:
            return sec_def[key]
        return fallback

    # 1. VoLTE (4G Calling)
    volte_available = bool(_get("carrier_volte_available", False))
    volte_editable = bool(_get("editable_enhanced_4g_lte", True))
    volte_hidden = bool(_get("hide_enhanced_4g_lte", False))
    if not volte_available:
        volte_summary = "Off / Not listed"
    elif volte_hidden and not volte_editable:
        volte_summary = "Forced On (Hidden)"
    elif volte_hidden:
        volte_summary = "On (Hidden)"
    elif not volte_editable:
        volte_summary = "On (Locked)"
    else:
        volte_summary = "On"

    # 2. VoWiFi (Wi-Fi Calling)
    wfc_available = bool(_get("carrier_wfc_ims_available", False))
    wfc_default_enabled = bool(_get("carrier_default_wfc_ims_enabled", False))
    wfc_default_mode = _get("carrier_default_wfc_ims_mode")
    wfc_mode_label = WFC_MODE_LABELS.get(wfc_default_mode, "") if isinstance(wfc_default_mode, int) else ""
    wfc_mode_editable = bool(_get("editable_wfc_mode", True))
    wfc_roaming_mode = _get("carrier_default_wfc_ims_roaming_mode")
    wfc_use_home_roaming = bool(_get("use_wfc_home_network_mode_in_roaming_network", False))
    wfc_intl_roaming = _get_nested("qns", "support_wfc_in_international_roaming")
    if wfc_intl_roaming is None:
        wfc_intl_roaming = _get_nested("imswfc", "support_wfc_in_international_roaming")
    wfc_recovery = _get_nested("qns", "support_wfc_recovery")

    if not wfc_available:
        wfc_summary = "Not available"
    else:
        parts = ["Default On" if wfc_default_enabled else "Available"]
        if not wfc_mode_editable:
            parts.append("Mode Locked")
        elif wfc_mode_label:
            parts.append(wfc_mode_label)
        wfc_summary = " · ".join(parts)

    # 3. 5G SA (5G+)
    nr_avail = _get("carrier_nr_availabilities", [])
    if isinstance(nr_avail, dict) and "value" in nr_avail:
        nr_avail = nr_avail["value"]
    sa5g_available = isinstance(nr_avail, list) and (2 in nr_avail)
    icon_cfg = str(_get("5g_icon_configuration", ""))
    sa_plus_icon = bool(_get("nr_advanced_sa_icon_supported", False)) or ("5G_Plus" in icon_cfg)
    if sa5g_available and sa_plus_icon:
        sa5g_summary = "5G SA + 5G+ Icon"
    elif sa5g_available:
        sa5g_summary = "5G SA"
    else:
        sa5g_summary = "NSA / None"

    # 4. VoNR (5G Calling)
    vonr_enabled = bool(_get("vonr_enabled", False))
    vonr_visible = bool(_get("vonr_setting_visibility", True))
    if not vonr_enabled:
        vonr_summary = "Off"
    elif not vonr_visible:
        vonr_summary = "Forced On (Hidden)"
    else:
        vonr_summary = "Enabled"

    # 5. Network / UI Locks & 2G safety
    hide_net_type = bool(_get("hide_preferred_network_type", False))
    hide_2g = bool(_get("hide_enable_2g", False))
    default_2g_prot = bool(_get("carrier_default_2g_protection_enabled", False))
    prefer_2g = bool(_get("prefer_2g", True))

    # 6. Satellite
    sat_keys = sorted(k for k in configs.keys() if "satellite" in k.lower())
    sat_services = configs.get("carrier_roaming_satellite_default_services", [])
    has_satellite = bool(sat_keys)

    features = {
        "volte": volte_available,
        "vowifi": wfc_available,
        "sa5g": sa5g_available,
        "vonr": vonr_enabled,
        "satellite": has_satellite,
        "policy_locked": bool(
            (wfc_available and not wfc_mode_editable)
            or (volte_available and (volte_hidden or not volte_editable))
            or (vonr_enabled and not vonr_visible)
            or hide_net_type
        ),
    }

    policy = {
        "volte": {
            "available": volte_available,
            "editable": volte_editable,
            "hidden_toggle": volte_hidden,
            "summary": volte_summary,
        },
        "vowifi": {
            "available": wfc_available,
            "default_enabled": wfc_default_enabled,
            "default_mode": wfc_default_mode if isinstance(wfc_default_mode, int) else None,
            "default_mode_label": wfc_mode_label,
            "mode_editable": wfc_mode_editable,
            "use_home_mode_roaming": wfc_use_home_roaming,
            "roaming_mode_label": (
                WFC_MODE_LABELS.get(wfc_roaming_mode, "") if isinstance(wfc_roaming_mode, int) else ""
            ),
            "intl_roaming_supported": wfc_intl_roaming,
            "support_wfc_recovery": wfc_recovery,
            "summary": wfc_summary,
        },
        "sa5g": {
            "available": sa5g_available,
            "plus_icon": sa_plus_icon,
            "icon_configuration": icon_cfg,
            "nr_availabilities": nr_avail if isinstance(nr_avail, list) else [],
            "summary": sa5g_summary,
        },
        "vonr": {
            "enabled": vonr_enabled,
            "visible_toggle": vonr_visible,
            "summary": vonr_summary,
        },
        "network_ui": {
            "hide_preferred_network_type": hide_net_type,
            "hide_2g_toggle": hide_2g,
            "default_2g_protection": default_2g_prot,
            "prefer_2g": prefer_2g,
        },
        "satellite": {
            "supported": has_satellite,
            "services": sat_services if isinstance(sat_services, list) else [],
            "keys": sat_keys,
        },
    }

    return features, policy


def _load_mdota_manifest(build_path: str) -> dict[str, Any] | None:
    """Loads verified MediaTek mdota_manifest.toml for a build if present."""
    manifest_path = os.path.join(build_path, "mdota", "mdota_manifest.toml")
    if not os.path.exists(manifest_path):
        return None
    try:
        with open(manifest_path, encoding="utf-8") as f:
            return tomllib.loads(f.read())
    except Exception as exc:
        print(f"Warning: Failed to parse {manifest_path}: {exc}")
        return None


def _mdota_tier_for_codename(codename: str) -> str:
    """Maps a MediaTek Pixel codename to its Global/UK DRDI hardware tier key."""
    cn = codename.lower()
    if cn == "yogi" or "fold" in cn:
        return "fold_sub6"
    if cn == "cubs":
        return "base_sub6"
    return "pro_sub6"


def _build_mdota_uecap_dict(op: dict[str, Any], tier: dict[str, Any], modem_build: str) -> dict[str, Any]:
    """Converts a decoded MediaTek DRDI tier entry into the dashboard's ``uecaps`` schema."""
    lte_bands = list(tier.get("lte_bands", []))
    nr_bands = list(tier.get("nr_bands", []))
    nr_ca = list(tier.get("nr_ca_combos", []))
    endc = list(tier.get("endc_combos", []))

    band_caps: list[dict[str, str]] = []
    for b in lte_bands:
        is_sdl = b == "B32"
        band_caps.append(
            {
                "band": b,
                "dl_mimo": "E-UTRA",
                "dl_bw": "SDL (Anchor)" if is_sdl else "EN-DC Anchor",
                "dl_qam": "E-UTRA",
                "ul_mimo": "N/A (SDL)" if is_sdl else "E-UTRA",
                "ul_bw": "N/A" if is_sdl else "E-UTRA",
                "ul_qam": "N/A" if is_sdl else "E-UTRA",
            }
        )
    for b in nr_bands:
        is_sdl = b == "n75"
        band_caps.append(
            {
                "band": b,
                "dl_mimo": "NR",
                "dl_bw": "SDL (Downlink)" if is_sdl else "Supported",
                "dl_qam": "NR",
                "ul_mimo": "N/A (SDL)" if is_sdl else "NR",
                "ul_bw": "N/A" if is_sdl else "NR",
                "ul_qam": "N/A" if is_sdl else "NR",
            }
        )

    return {
        "filename": f"{op['profile']}_{tier['tier']}.md",
        "carrier": op.get("friendly_name", op["profile"]),
        "profile_key": op["profile"],
        "modem_family": MODEM_MEDIATEK_M90,
        "device": tier.get("devices", "Pixel 11 Series"),
        "hardware_tier": f"MediaTek M90 ({tier['tier']} — DRDI set {tier.get('drdi_set_index', '?')})",
        "lte_bands": lte_bands,
        "nr_bands": nr_bands,
        "max_mimo_dl": 0,
        "max_modulation_dl": "See DRDI",
        "dual_low_band_ca": bool(tier.get("dual_low_band_ca", False)),
        "combos_count": len(nr_ca) + len(endc),
        "nr_ca_combos": nr_ca,
        "endc_combos": endc,
        "band_caps": band_caps,
        "modem_config_version": 0,
        "modem_build": modem_build,
    }


def _match_mdota_for_carrier(
    manifest: dict[str, Any] | None,
    carrier_id_rules: list[dict[str, Any]],
    codename: str = "",
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
    """Matches a carrier's MCC/MNC rules to a UK MediaTek MCF operator and decoded DRDI tier.

    Returns ``(mdota_entry, uecap_dicts, radio_source)``. MVNOs receive only their physical
    host operator's radio capability profile — never parent MNO ``configs``.
    """
    if not manifest:
        return None, [], "mediatek_no_profile"

    operators = manifest.get("uk_operators", [])
    mcc_mncs = {str(r.get("mcc_mnc", "")).strip() for r in carrier_id_rules if r.get("mcc_mnc")}

    matched_op: dict[str, Any] | None = None
    radio_source = "mediatek_mcf"

    # 1. Direct PLMN match.
    for op in operators:
        op_plmns = {str(p).strip() for p in op.get("plmns", [])}
        if mcc_mncs & op_plmns:
            matched_op = op
            break

    # 2. MVNO physical host fallback using the same mapping table as Exynos.
    if matched_op is None:
        host_profiles = [_MVNO_HOST_FALLBACK[m] for m in sorted(mcc_mncs) if m in _MVNO_HOST_FALLBACK]
        for host in host_profiles:
            for op in operators:
                if op.get("profile") == host:
                    matched_op = op
                    radio_source = "mediatek_mcf_host"
                    break
            if matched_op is not None:
                break

    if matched_op is None:
        return None, [], "mediatek_no_profile"

    target_tier_name = _mdota_tier_for_codename(codename)
    tiers = matched_op.get("tiers", [])
    chosen_tier = next((t for t in tiers if t.get("tier") == target_tier_name), None)
    if chosen_tier is None and tiers:
        chosen_tier = tiers[0]

    modem_build = matched_op.get("modem_build") or manifest.get("modem_build", "")
    mdota_entry: dict[str, Any] = {
        "profile": matched_op["profile"],
        "friendly_name": matched_op["friendly_name"],
        "sbpid": matched_op["sbpid"],
        "modem_build": modem_build,
        "nwota_files": matched_op.get("nwota_files", []),
        "opota_files": matched_op.get("opota_files", []),
        "nwota_combo_hash_entries": matched_op.get(
            "uk_combo_hash_count", matched_op.get("nwota_combo_hash_entries", 0)
        ),
        "nwota_sha256": matched_op.get("nwota_sha256", ""),
        "opota_sha256": matched_op.get("opota_sha256", ""),
    }

    uecap_dicts: list[dict[str, Any]] = []
    if chosen_tier is not None:
        mdota_entry["drdi_set_index"] = chosen_tier.get("drdi_set_index")
        mdota_entry["drdi_tier"] = chosen_tier.get("tier", "")
        mdota_entry["matched_hashes"] = chosen_tier.get("matched_hashes", 0)
        uecap_dicts.append(_build_mdota_uecap_dict(matched_op, chosen_tier, modem_build))

    return mdota_entry, uecap_dicts, radio_source


def generate_build_index_html(build_path: str) -> None:
    """Generates a structured directory index HTML page under the build folder."""
    build_id = os.path.basename(build_path)
    friendly_build = get_friendly_build_name(build_id)

    device_tomls: dict[str, dict[str, Any]] = {}
    cs_dir = os.path.join(build_path, "carrier_settings")
    if os.path.exists(cs_dir):
        for device_dir in sorted(os.listdir(cs_dir)):
            device_path = os.path.join(cs_dir, device_dir)
            if not os.path.isdir(device_path):
                continue
            toml_dir = os.path.join(device_path, "toml")
            if os.path.exists(toml_dir):
                tomls = sorted(f for f in os.listdir(toml_dir) if f.endswith(".toml"))
                if tomls:
                    friendly_name = device_dir.replace("_", " ").title()
                    friendly_name = friendly_name.replace(" Xl", " XL").replace("10A", "10a").replace("9A", "9a")
                    for codename, friendly in CODENAMES.items():
                        if device_dir.endswith(f"_{codename}"):
                            friendly_name = f"{friendly} ({device_dir})"
                            break
                    device_tomls[friendly_name] = {"dir": device_dir, "files": tomls}

    uecaps_files: list[str] = []
    uecaps_dir = os.path.join(build_path, "uecaps", "markdown")
    if os.path.exists(uecaps_dir):
        uecaps_files = sorted(f for f in os.listdir(uecaps_dir) if f.endswith(".md"))

    mdota_manifest_rel = (
        "mdota/mdota_manifest.toml"
        if os.path.exists(os.path.join(build_path, "mdota", "mdota_manifest.toml"))
        else None
    )
    mdota_md_files: list[str] = []
    mdota_md_dir = os.path.join(build_path, "mdota", "markdown")
    if os.path.exists(mdota_md_dir):
        mdota_md_files = sorted(f for f in os.listdir(mdota_md_dir) if f.endswith(".md"))

    os.makedirs("extracted", exist_ok=True)
    shared_css_path = os.path.join("extracted", "index.css")
    css_src = os.path.join(os.path.dirname(__file__), "build_index.css")
    if os.path.exists(css_src):
        with open(css_src, encoding="utf-8") as f:
            css_content = f.read()
        with open(shared_css_path, "w", encoding="utf-8") as f:
            f.write(css_content)

    esc = html.escape
    body: list[str] = ['<div class="container">']
    body.append(f"  <h1>Build Archive Explorer — {esc(friendly_build)}</h1>")
    body.append(f'  <div class="meta-info"><span>Build folder: </span><code>{esc(build_id)}</code></div>')

    if mdota_manifest_rel or mdota_md_files:
        body.append("  <h2>MediaTek Modem OTA Manifest &amp; Decoded DRDI Profiles</h2>")
        body.append('  <div class="file-list">')
        if mdota_manifest_rel:
            body.append(f'    <div class="file-item"><a href="{esc(mdota_manifest_rel)}">mdota_manifest.toml</a></div>')
        for fname in mdota_md_files:
            rel = f"mdota/markdown/{fname}"
            body.append(f'    <div class="file-item"><a href="{esc(rel)}">{esc(fname)}</a></div>')
        body.append("  </div>")

    if device_tomls:
        body.append("  <h2>Carrier Settings Configurations (TOML)</h2>")
        for friendly_name, data in sorted(device_tomls.items()):
            body.append(f'  <div class="device-card"><h3>{esc(friendly_name)}</h3>')
            body.append('    <div class="file-list">')
            for fname in data["files"]:
                rel = f"carrier_settings/{data['dir']}/toml/{fname}"
                body.append(f'      <div class="file-item"><a href="{esc(rel)}">{esc(fname)}</a></div>')
            body.append("    </div>")
            body.append("  </div>")

    if uecaps_files:
        body.append("  <h2>UE Capability Radio Profiles (Markdown)</h2>")
        body.append('  <div class="file-list">')
        for fname in uecaps_files:
            rel = f"uecaps/markdown/{fname}"
            body.append(f'    <div class="file-item"><a href="{esc(rel)}">{esc(fname)}</a></div>')
        body.append("  </div>")

    body.append("</div>")

    html_doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="UTF-8">\n'
        f"  <title>Index of {esc(friendly_build)}</title>\n"
        '  <link rel="stylesheet" href="../index.css">\n'
        "</head>\n"
        "<body>\n"
        + "\n".join(body)
        + "\n</body>\n</html>\n"
    )

    index_path = os.path.join(build_path, "index.html")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(html_doc)


def compile_database(*, write_indexes: bool = True) -> dict[str, Any]:
    """Compiles extracted builds into the structured static dashboard database.

    Args:
        write_indexes: When True, regenerates ``extracted/<build>/index.html`` files.

    Returns:
        The compiled static database dictionary containing ``builds`` and ``devices_index``.
    """
    database: dict[str, Any] = {"builds": {}, "devices_index": {}}

    builds = sorted(glob.glob(os.path.join("extracted", "android_*")), reverse=True)
    for build_path in builds:
        build_id = os.path.basename(build_path)
        mdota_manifest = _load_mdota_manifest(build_path)
        plmn_to_profile = load_plmn_to_profile_map(build_path)

        database["builds"][build_id] = {
            "friendly_name": get_friendly_build_name(build_id),
            "has_mdota": mdota_manifest is not None,
            "mdota_modem_build": mdota_manifest.get("modem_build", "") if mdota_manifest else "",
            "devices": {},
        }

        uecaps_dir = os.path.join(build_path, "uecaps", "markdown")
        uecap_summaries: list[UeCapabilitySummary] = []
        if os.path.exists(uecaps_dir):
            for uecap_file in sorted(glob.glob(os.path.join(uecaps_dir, "*.md"))):
                if os.path.basename(uecap_file) == "ap_plmn_mapping.md":
                    continue
                try:
                    uecap_summaries.append(parse_uecap_markdown(uecap_file))
                except Exception as ex:
                    print(f"Error parsing UE capability {uecap_file}: {ex}")

        cs_dir = os.path.join(build_path, "carrier_settings")
        if not os.path.exists(cs_dir):
            continue

        raw_devices = [d for d in os.listdir(cs_dir) if os.path.isdir(os.path.join(cs_dir, d))]

        def device_sort_key(d_dir: str) -> tuple[int, str]:
            codename = d_dir.split("_")[-1]
            return (-get_device_sort_rank(codename), d_dir)

        for device_dir in sorted(raw_devices, key=device_sort_key):
            toml_dir = os.path.join(cs_dir, device_dir, "toml")
            if not os.path.exists(toml_dir):
                continue

            codename = device_dir.split("_")[-1].lower()
            modem_family = get_modem_family(codename)
            if codename in CODENAMES:
                friendly_name = f"{CODENAMES[codename]} ({codename.title()})"
            else:
                friendly_name = device_dir.replace("_", " ").title()
                friendly_name = friendly_name.replace(" Xl", " XL").replace("10A", "10a").replace("9A", "9a")

            database["builds"][build_id]["devices"][device_dir] = {
                "friendly_name": friendly_name,
                "codename": codename,
                "modem_family": modem_family,
                "modem_label": MODEM_FAMILY_LABELS.get(modem_family, "Unknown Modem"),
                "mdota_modem_build": (
                    mdota_manifest.get("modem_build", "")
                    if modem_family == MODEM_MEDIATEK_M90 and mdota_manifest
                    else ""
                ),
                "carriers": {},
            }

            # Track device -> builds index for device-first UI navigation.
            idx_entry = database["devices_index"].setdefault(
                device_dir,
                {
                    "friendly_name": friendly_name,
                    "codename": codename,
                    "generation": get_device_sort_rank(codename),
                    "modem_family": modem_family,
                    "modem_label": MODEM_FAMILY_LABELS.get(modem_family, "Unknown Modem"),
                    "builds": [],
                },
            )
            idx_entry["builds"].append(build_id)

            # Load raw TOMLs for this device.
            device_raw: dict[str, dict[str, Any]] = {}
            for toml_file in sorted(glob.glob(os.path.join(toml_dir, "*.toml"))):
                filename = os.path.basename(toml_file)
                try:
                    with open(toml_file, encoding="utf-8") as f:
                        device_raw[filename] = tomllib.loads(f.read())
                except Exception as ex:
                    print(f"Error parsing carrier TOML {toml_file}: {ex}")

            default_configs = device_raw.get("default.toml", {}).get("settings", {}).get("config", {})
            device_filtered_uecaps = _filter_uecaps_for_device(uecap_summaries, codename, friendly_name)

            for filename, data in device_raw.items():
                # Skip Android base/fallback overlays from appearing as UK carriers.
                if filename in ("default.toml", "others.toml"):
                    continue
                try:
                    carrier_id_rules = data.get("carrier_id", [])
                    settings = data.get("settings", {})
                    configs = settings.get("config", {})
                    apns = []
                    if "apns" in settings and isinstance(settings["apns"], dict) and "apn" in settings["apns"]:
                        apns = settings["apns"]["apn"]
                    version = settings.get("version", "Unknown")

                    features, policy = _derive_carrier_policy(configs, default_configs, settings)

                    # Radio capability resolution strictly scoped to device modem family.
                    uecap_dicts: list[dict[str, Any]] = []
                    radio_source = "none"
                    mdota_entry: dict[str, Any] | None = None

                    if modem_family == MODEM_MEDIATEK_M90:
                        mdota_entry, uecap_dicts, radio_source = _match_mdota_for_carrier(
                            mdota_manifest,
                            carrier_id_rules,
                            codename,
                        )
                    elif modem_family == MODEM_EXYNOS_5123:
                        radio_source = "exynos_5123_legacy"
                    else:
                        # 1. Direct filename match within the device's modem-filtered profiles.
                        direct_caps = match_uecaps_to_carrier(filename, device_filtered_uecaps)
                        if direct_caps:
                            uecap_dicts = [asdict(c) for c in direct_caps]
                            radio_source = "direct"
                        else:
                            # 2. Firmware ap_plmn_mapping.binarypb lookup using carrier_id MCC/MNCs.
                            mapped_profiles: list[str] = []
                            for rule in carrier_id_rules:
                                mcc_mnc = str(rule.get("mcc_mnc", "")).strip()
                                if mcc_mnc in plmn_to_profile:
                                    mapped_profiles.append(plmn_to_profile[mcc_mnc])
                                elif mcc_mnc in _MVNO_HOST_FALLBACK:
                                    mapped_profiles.append(_MVNO_HOST_FALLBACK[mcc_mnc])
                            for prof_key in dict.fromkeys(mapped_profiles):
                                hits = [c for c in device_filtered_uecaps if c.profile_key == prof_key]
                                if hits:
                                    uecap_dicts = [asdict(c) for c in hits]
                                    radio_source = "plmn_mapped"
                                    break

                    record: dict[str, Any] = {
                        "carrier_name": filename.replace(".toml", "").replace("_gb", "").upper(),
                        "version": version,
                        "carrier_id_rules": carrier_id_rules,
                        "apns": apns,
                        "configs": configs,
                        "features": features,
                        "policy": policy,
                        "radio_source": radio_source,
                        "uecaps": uecap_dicts,
                    }
                    if mdota_entry is not None:
                        record["mdota"] = mdota_entry

                    database["builds"][build_id]["devices"][device_dir]["carriers"][filename] = record

                except Exception as ex:
                    print(f"Error processing carrier data for {filename}: {ex}")

        if write_indexes:
            try:
                generate_build_index_html(build_path)
            except Exception as ex:
                print(f"Error generating index for build {build_path}: {ex}")

    return database


def _sanitize_large_ints(node: Any) -> Any:
    """Recursively converts integers outside the JS safe range to decimal strings."""
    safe_max = (1 << 53) - 1
    if isinstance(node, dict):
        for key, value in node.items():
            node[key] = _sanitize_large_ints(value)
        return node
    if isinstance(node, list):
        for index, value in enumerate(node):
            node[index] = _sanitize_large_ints(value)
        return node
    if isinstance(node, bool):
        return node
    if isinstance(node, int):
        if node > safe_max or node < -safe_max:
            return str(node)
        return node
    return node


def _encode_varint(value: int) -> bytes:
    """Encodes a non-negative integer as a protobuf base-128 varint."""
    if value < 0:
        raise ValueError("varint encoding requires non-negative integers")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _encode_dashboard_artifact(
    *,
    format_version: int,
    payload_encoding: int,
    compression: int,
    payload: bytes,
) -> bytes:
    """Serializes the versioned dashboard envelope (see docs/dashboard.proto)."""
    out = bytearray()
    out += _encode_varint((1 << 3) | 0)
    out += _encode_varint(format_version)
    out += _encode_varint((2 << 3) | 0)
    out += _encode_varint(payload_encoding)
    out += _encode_varint((3 << 3) | 0)
    out += _encode_varint(compression)
    out += _encode_varint((4 << 3) | 2)
    out += _encode_varint(len(payload))
    out += payload
    return bytes(out)


def _gzip_deterministic(data: bytes) -> bytes:
    """Compresses data with gzip using a fixed timestamp for reproducible output."""
    return gzip.compress(data, compresslevel=9, mtime=0)


def write_web_dashboard(database: dict[str, Any], artifact_path: str = "docs/carrier_data.pb") -> None:
    """Writes the compiled database as a compact deterministic protobuf artifact."""
    os.makedirs(os.path.dirname(artifact_path) or ".", exist_ok=True)
    _sanitize_large_ints(database)
    json_text = json.dumps(database, separators=(",", ":"), sort_keys=True)
    compressed = _gzip_deterministic(json_text.encode("utf-8"))
    artifact = _encode_dashboard_artifact(
        format_version=1,
        payload_encoding=1,
        compression=1,
        payload=compressed,
    )
    with open(artifact_path, "wb") as f:
        f.write(artifact)

    legacy_path = os.path.join("docs", "data.js")
    if os.path.exists(legacy_path):
        os.remove(legacy_path)

    print(f"Compiled compact protobuf dashboard written to {artifact_path} ({len(artifact)} bytes)")
    print("Static dashboard compiled successfully under docs/ folder!")


def main() -> None:
    """Entry point for the database compiler subcommand."""
    database = compile_database()
    write_web_dashboard(database)


if __name__ == "__main__":
    main()
