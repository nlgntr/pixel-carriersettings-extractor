"""MediaTek MCF (Modem Configuration Framework) header and manifest parser.

Pixel 11+ devices use a MediaTek modem (``a900a-MP`` / ``MT6986D``) whose carrier
policies live in ``vendor/etc/mdota/custom/*.mcfnwota`` and ``*.mcfopota`` binary
containers. Unlike Exynos Shannon ``uecapconfig/*.binarypb`` files, MCF containers
store pruned 32-bit combo-hash tables (``sk`` / ``0xe068``) referencing compiled
tables inside ``modem.img``, NOT cleartext 3GPP band combination lists.

This module extracts only verified metadata (baseband version, target SBPID/MCC
tags, section/LID structure, combo-hash counts, and SHA-256 checksums) and never
fabricates band capabilities.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
from typing import Any

# Known UK operator SBPID assignments verified against vendor/etc/mdota/custom/*.mcfopota
# and vendor/lib64/libcarrierconfig.so on Pixel 11 (a900a-MP).
KNOWN_UK_SBPID_NAMES: dict[int, tuple[str, str, list[str]]] = {
    6: ("VF_UK", "Vodafone UK", ["23415", "23491"]),
    11: ("3_UK", "Three UK", ["23420", "23494", "23439"]),
    15: ("O2_UK", "O2 UK", ["23410", "23402"]),
    16: ("EE", "EE UK", ["23430", "23433", "23434", "23486"]),
}


def parse_mcf_bytes(data: bytes, filename: str) -> dict[str, Any]:
    """Parses header metadata, target tag, LIDs, and hash counts from a MediaTek MCF binary.

    Args:
        data: Raw bytes of a ``.mcfnwota``, ``.mcfopota``, or ``.mcfota`` file.
        filename: Original basename of the MCF file.

    Returns:
        A dictionary containing verified metadata extracted from the binary.
    """
    sha256 = hashlib.sha256(data).hexdigest()
    info: dict[str, Any] = {
        "filename": filename,
        "size_bytes": len(data),
        "sha256": sha256,
        "valid_header": False,
        "ota_type": "unknown",
        "modem_build": "",
        "target_tags": [],
        "section_count": 0,
        "combo_hash_entries": 0,
        "lid_ids": [],
    }

    if len(data) < 32:
        return info

    magic, sec_type, hdr_len = struct.unpack("<HHI", data[0:8])
    if magic != 0x0004 or sec_type != 0x0001 or hdr_len > len(data):
        return info

    info["valid_header"] = True
    hdr_bytes = data[0:hdr_len]

    if b"NW-OTA" in hdr_bytes:
        info["ota_type"] = "NW-OTA"
    elif b"OP-OTA" in hdr_bytes:
        info["ota_type"] = "OP-OTA"
    else:
        info["ota_type"] = "OTA"

    # Extract the embedded baseband build string (e.g. a900a-MP_260716-260716-M-15880348...).
    build_match = re.search(rb"(a\d+[a-z]?-[A-Za-z0-9._-]+)", hdr_bytes)
    if build_match:
        info["modem_build"] = build_match.group(1).decode("ascii", errors="ignore")

    # Walk TLV-style sections (magic=4, type=u16, length=u32).
    pos = 0
    lids: set[str] = set()
    tags: list[str] = []
    sections = 0
    combo_hash_entries = 0

    while pos + 8 <= len(data):
        s_magic, s_type, s_len = struct.unpack("<HHI", data[pos : pos + 8])
        if s_magic != 0x0004 or s_len < 8 or pos + s_len > len(data):
            break
        sections += 1
        body = data[pos + 8 : pos + s_len]
        if s_type == 0x0002 and len(body) >= 32:
            lid_id = struct.unpack("<I", body[16:20])[0]
            lids.add(f"0x{lid_id:04x}")
            # Extract ASCII target tag such as 16_NA_NA, 15_234_NA, 6_234_NA, 11_234_NA.
            tag_match = re.search(rb"(\d+_(?:NA|\d{3})_(?:NA|\d{2,3})|NA_NA_NA)", body[24:64])
            if tag_match:
                tag_str = tag_match.group(1).decode("ascii", errors="ignore")
                if tag_str not in tags:
                    tags.append(tag_str)
            # Count pruned "<index>$" hash records inside NW-OTA combo-filter LID 0xe068.
            if lid_id == 0xE068 and info["ota_type"] == "NW-OTA":
                combo_hash_entries += len(re.findall(rb"\d{1,5}\$", body))
        pos += s_len

    info["section_count"] = sections
    info["lid_ids"] = sorted(lids)
    info["target_tags"] = tags
    info["combo_hash_entries"] = combo_hash_entries
    return info


def _sbpid_from_filename_or_tags(filename: str, target_tags: list[str]) -> int | None:
    """Extracts the numeric MediaTek SBPID from filename or payload target tags."""
    m = re.search(r"SBPID_(\d+)(?:\.|$)", filename, re.IGNORECASE)
    if m:
        return int(m.group(1))
    for tag in target_tags:
        parts = tag.split("_")
        if parts and parts[0].isdigit():
            return int(parts[0])
    return None


def build_mdota_manifest(files: dict[str, bytes], *, device_name: str = "", codename: str = "") -> dict[str, Any]:
    """Builds a structured manifest dictionary from a collection of MediaTek mdota files.

    Args:
        files: Mapping of basename to raw bytes from ``vendor/etc/mdota/custom/``.
        device_name: Optional friendly device name (e.g. ``"Pixel 11 Pro"``).
        codename: Optional device codename (e.g. ``"grizzly"``).

    Returns:
        A JSON/TOML-serializable manifest dictionary with verified MCF metadata.
    """
    modem_build = ""
    carrier_config_text = ""
    parsed_files: list[dict[str, Any]] = []
    uk_operators: dict[str, dict[str, Any]] = {}

    for fname in sorted(files.keys()):
        raw = files[fname]
        if fname.startswith("carrier_config_"):
            carrier_config_text = raw.decode("utf-8", errors="replace").strip()
            if not modem_build:
                modem_build = fname.removeprefix("carrier_config_")
            continue
        if not fname.lower().endswith((".mcfnwota", ".mcfopota", ".mcfota")):
            continue
        entry = parse_mcf_bytes(raw, fname)
        parsed_files.append(entry)
        if entry["modem_build"] and not modem_build:
            modem_build = entry["modem_build"]

        sbpid = _sbpid_from_filename_or_tags(fname, entry["target_tags"])
        if sbpid in KNOWN_UK_SBPID_NAMES:
            profile_key, friendly, plmns = KNOWN_UK_SBPID_NAMES[sbpid]
            op_entry = uk_operators.setdefault(
                profile_key,
                {
                    "profile": profile_key,
                    "friendly_name": friendly,
                    "sbpid": sbpid,
                    "plmns": plmns,
                    "nwota_files": [],
                    "opota_files": [],
                    "nwota_combo_hash_entries": 0,
                    "nwota_sha256": "",
                    "opota_sha256": "",
                    "modem_build": entry["modem_build"] or modem_build,
                },
            )
            if entry["ota_type"] == "NW-OTA":
                op_entry["nwota_files"].append(fname)
                op_entry["nwota_combo_hash_entries"] += entry["combo_hash_entries"]
                op_entry["nwota_sha256"] = entry["sha256"]
            elif entry["ota_type"] == "OP-OTA":
                op_entry["opota_files"].append(fname)
                op_entry["opota_sha256"] = entry["sha256"]

    return {
        "format": "mediatek_mcf",
        "note": (
            "MediaTek MCF containers hold pruned 32-bit combo hashes referencing compiled "
            "modem.img tables; cleartext 3GPP band combinations are not present in vendor.img."
        ),
        "device": device_name,
        "codename": codename,
        "modem_build": modem_build,
        "carrier_config_meta": carrier_config_text,
        "total_mcf_files": len(parsed_files),
        "uk_operators": sorted(uk_operators.values(), key=lambda x: x["sbpid"]),
        "files": parsed_files,
    }


def _toml_quote(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    return f'"{escaped}"'


def _toml_list(items: list[str]) -> str:
    if not items:
        return "[]"
    return "[ " + ", ".join(_toml_quote(x) for x in items) + " ]"


def serialize_mdota_manifest_toml(manifest: dict[str, Any]) -> str:
    """Serializes an mdota manifest dictionary into clean, deterministic TOML.

    Args:
        manifest: Dictionary returned by :func:`build_mdota_manifest`.

    Returns:
        TOML text safe to track in git and parse with ``tomllib``.
    """
    lines: list[str] = [
        "# Verified MediaTek MCF (mdota) manifest extracted from vendor/etc/mdota/custom/",
        "# Do not edit manually; regenerate via pixel-extractor.",
        "",
        f"format = {_toml_quote(str(manifest.get('format', 'mediatek_mcf')))}",
        f"note = {_toml_quote(str(manifest.get('note', '')))}",
        f"device = {_toml_quote(str(manifest.get('device', '')))}",
        f"codename = {_toml_quote(str(manifest.get('codename', '')))}",
        f"modem_build = {_toml_quote(str(manifest.get('modem_build', '')))}",
        f"carrier_config_meta = {_toml_quote(str(manifest.get('carrier_config_meta', '')))}",
        f"total_mcf_files = {int(manifest.get('total_mcf_files', 0))}",
        "",
    ]

    for op in manifest.get("uk_operators", []):
        lines.extend(
            [
                "[[uk_operators]]",
                f"profile = {_toml_quote(op['profile'])}",
                f"friendly_name = {_toml_quote(op['friendly_name'])}",
                f"sbpid = {int(op['sbpid'])}",
                f"plmns = {_toml_list(op['plmns'])}",
                f"nwota_files = {_toml_list(op['nwota_files'])}",
                f"opota_files = {_toml_list(op['opota_files'])}",
                f"nwota_combo_hash_entries = {int(op['nwota_combo_hash_entries'])}",
                f"nwota_sha256 = {_toml_quote(op['nwota_sha256'])}",
                f"opota_sha256 = {_toml_quote(op['opota_sha256'])}",
                f"modem_build = {_toml_quote(op['modem_build'])}",
                "",
            ]
        )

    for entry in manifest.get("files", []):
        lines.extend(
            [
                "[[files]]",
                f"filename = {_toml_quote(entry['filename'])}",
                f"ota_type = {_toml_quote(entry['ota_type'])}",
                f"size_bytes = {int(entry['size_bytes'])}",
                f"sha256 = {_toml_quote(entry['sha256'])}",
                f"modem_build = {_toml_quote(entry['modem_build'])}",
                f"target_tags = {_toml_list(entry['target_tags'])}",
                f"section_count = {int(entry['section_count'])}",
                f"combo_hash_entries = {int(entry['combo_hash_entries'])}",
                f"lid_ids = {_toml_list(entry['lid_ids'])}",
                "",
            ]
        )

    return "\n".join(lines)


def build_manifest_from_directory(directory: str, *, device_name: str = "", codename: str = "") -> dict[str, Any]:
    """Reads all MCF files inside a local directory and builds a manifest dictionary."""
    files: dict[str, bytes] = {}
    for fname in sorted(os.listdir(directory)):
        fpath = os.path.join(directory, fname)
        if os.path.isfile(fpath) and (
            fname.startswith("carrier_config_") or fname.lower().endswith((".mcfnwota", ".mcfopota", ".mcfota"))
        ):
            with open(fpath, "rb") as f:
                files[fname] = f.read()
    return build_mdota_manifest(files, device_name=device_name, codename=codename)
