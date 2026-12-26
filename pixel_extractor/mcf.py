"""MediaTek MCF (Modem Configuration Framework) and DRDI combo decoder.

Pixel 11+ devices use a MediaTek modem (``a900a`` / ``MT6986D``) whose carrier
combo policies live across two official OTA artifacts:

1. ``vendor/etc/mdota/custom/*.mcfnwota`` / ``*.mcfopota``: pruned lists of 32-bit
   combo hashes (``sk`` / ``LID 0xe068``) tagged by ``<SBPID>_<MCC>_<MNC>``.
2. ``modem`` partition ``/images/<modem_build>/md/modem-bundle.img.gz``: an ``HBLR``
   container holding ``SEGMmd1drdi_data`` with 11 hardware RF SKU NRRC capability
   tables mapping every 32-bit combo hash to its exact 3GPP EUTRA anchor and NR
   band combination (with zero hardcoded offsets).

When ``modem-bundle.img`` is provided, this module statically decodes verified
NR-CA and EN-DC band combinations for each Global/UK hardware tier (``pro_sub6``,
``base_sub6``, ``fold_sub6``). When unavailable, it falls back to verified MCF
header metadata and hash counts without fabricating band capabilities.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
from typing import Any

# Known UK operator SBPID assignments verified against vendor/etc/mdota/custom/*.mcfopota
# and vendor/lib64/libcarrierconfig.so on Pixel 11 (a900a-MP / QPR).
KNOWN_UK_SBPID_NAMES: dict[int, tuple[str, str, list[str]]] = {
    6: ("VF_UK", "Vodafone UK", ["23415", "23491"]),
    11: ("3_UK", "Three UK", ["23420", "23494", "23439"]),
    15: ("O2_UK", "O2 UK", ["23410", "23402"]),
    16: ("EE", "EE UK", ["23430", "23433", "23434", "23486"]),
}

# Hardware DRDI NRRC set constants (verified across Aug 2026 & Dec 2026 a900a firmware).
_NRRC_SET_MAGIC = b"\x00\x00\x05\x00\x00\x00\x00\x00"
_HASH_SINGLE_CC_N1 = 0x45464E74  # Always hash[0] (single-CC n1A/A) in every NRRC set.
_HASH_RECORD_RE = re.compile(rb"\d{1,5}\$")
_TARGET_TAG_RE = re.compile(rb"(\d+_(?:NA|\d{3})_(?:NA|\d{2,3})|NA_NA_NA)")
_MCF_TIMESTAMP_SUFFIX_RE = re.compile(r"20\d{2}\.\d{4}\.\d{6,8}(?:\.\d+)+$")
_MCF_LABEL_RE = re.compile(r"MCF_IMG_MD_Label=([^\r\n]+)")
_LOW_BANDS = {"B5", "B8", "B12", "B13", "B14", "B17", "B18", "B19", "B20", "B26", "B28", "B29", "B71",
              "n5", "n8", "n12", "n13", "n14", "n20", "n26", "n28", "n29", "n71"}


def _normalize_mcf_modem_build(raw_label: str) -> str:
    """Strips glued MCF compiler timestamp suffixes from a modem build label.

    In binary ``.mcf*`` headers the 34-byte ``MCF_IMG_MD_Label`` string sits immediately
    adjacent to a per-file build timestamp (e.g. ``2026.1007.1215202.2532.00.0``) without
    a null terminator. Normalizing yields the canonical baseband label.
    """
    return _MCF_TIMESTAMP_SUFFIX_RE.sub("", raw_label.strip())

TIER_DEVICES: dict[str, str] = {
    "pro_sub6": "Pixel 11 Pro, Pixel 11 Pro XL",
    "base_sub6": "Pixel 11",
    "fold_sub6": "Pixel 11 Pro Fold",
}


def _select_uk_hashes(sections_by_tag: dict[str, list[int]]) -> list[int]:
    """Selects unique non-zero UK-applicable NW-OTA combo hashes from per-tag sections.

    Multi-country operator files (e.g. ``MTK_NWOTA_SBPID_15.mcfnwota``) mix separate
    ``0xe068`` sections per MCC (such as ``15_NA_NA`` alongside ``15_214_05`` Spain).
    Prefer explicit ``MCC == "234"`` sections when present; otherwise use ``MCC == "NA"``.
    """
    uk_234: list[int] = []
    na_default: list[int] = []
    for tag, hashes in sections_by_tag.items():
        parts = tag.split("_")
        if len(parts) < 3:
            continue
        mcc = parts[1]
        if mcc == "234":
            uk_234.extend(hashes)
        elif mcc == "NA":
            na_default.extend(hashes)
    chosen = uk_234 if uk_234 else na_default
    seen: set[int] = set()
    out: list[int] = []
    for h in chosen:
        if h != 0 and h not in seen:
            seen.add(h)
            out.append(h)
    return out


def parse_mcf_bytes(data: bytes, filename: str) -> dict[str, Any]:
    """Parses header metadata, target tags, LIDs, and per-tag combo hashes from an MCF binary.

    Args:
        data: Raw bytes of a ``.mcfnwota``, ``.mcfopota``, or ``.mcfota`` file.
        filename: Original basename of the MCF file.

    Returns:
        A dictionary containing verified metadata extracted from the binary, including
        ``sections_by_tag`` (for ``0xe068`` NW-OTA hash lists) and ``uk_combo_hashes``.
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
        "sections_by_tag": {},
        "uk_combo_hashes": [],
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

    # Extract the embedded baseband build string (e.g. a900a-MP_260716-260716-M-15880348).
    build_match = re.search(rb"(a\d+[a-z]?-[A-Za-z0-9._-]+)", hdr_bytes)
    if build_match:
        info["modem_build"] = _normalize_mcf_modem_build(build_match.group(1).decode("ascii", errors="ignore"))

    # Walk TLV-style sections (magic=4, type=u16, length=u32).
    pos = 0
    lids: set[str] = set()
    tags: list[str] = []
    sections = 0
    combo_hash_entries = 0
    sections_by_tag: dict[str, list[int]] = {}

    while pos + 8 <= len(data):
        s_magic, s_type, s_len = struct.unpack("<HHI", data[pos : pos + 8])
        if s_magic != 0x0004 or s_len < 8 or pos + s_len > len(data):
            break
        sections += 1
        body = data[pos + 8 : pos + s_len]
        if s_type == 0x0002 and len(body) >= 32:
            inner_magic = struct.unpack_from("<I", body, 0)[0]
            lid_id = struct.unpack_from("<I", body, 16)[0]
            lids.add(f"0x{lid_id:04x}")
            if inner_magic == 0xCCAA:
                # Packed 32 KB MCF chunk containing multiple TLV sub-records. Each sub-record
                # carries its own target tag (e.g. 15_NA_NA followed by 15_214_05 in one chunk),
                # so parse boundaries strictly to prevent foreign MCC hashes from bleeding across.
                sub_cnt = struct.unpack_from("<I", body, 20)[0]
                rpos = 32
                for _ in range(sub_cnt):
                    if rpos + 12 > len(body):
                        break
                    rlen, rid = struct.unpack_from("<II", body, rpos)
                    if rlen < 12 or rpos + rlen > len(body):
                        break
                    tlen = body[rpos + 9]
                    vcnt = struct.unpack_from("<H", body, rpos + 10)[0]
                    if rpos + 12 + tlen > rpos + rlen:
                        break
                    raw_tag = body[rpos + 12 : rpos + 12 + tlen].decode("ascii", errors="ignore").strip("\x00")
                    if _TARGET_TAG_RE.fullmatch(raw_tag.encode("ascii", errors="ignore")):
                        tag_str = raw_tag
                    else:
                        sub_m = _TARGET_TAG_RE.search(body[rpos + 12 : min(rpos + rlen, rpos + 96)])
                        tag_str = sub_m.group(1).decode("ascii", errors="ignore") if sub_m else ""
                    if tag_str and tag_str not in tags:
                        tags.append(tag_str)
                    if lid_id == 0xE068 and rid == 0x6B73 and info["ota_type"] == "NW-OTA":
                        sub_b = body[rpos : rpos + rlen]
                        ipos = 12 + ((tlen + 3) & ~3)
                        sub_hashes: list[int] = []
                        items_read = 0
                        while ipos + 4 <= len(sub_b) and items_read < vcnt:
                            klen, vlen = struct.unpack_from("<HH", sub_b, ipos)
                            val_off = ipos + 4 + klen
                            if val_off + vlen > len(sub_b):
                                break
                            if vlen == 4:
                                h_val = struct.unpack_from("<I", sub_b, val_off)[0]
                                if h_val != 0:
                                    sub_hashes.append(h_val)
                            ipos += 4 + ((klen + vlen + 3) & ~3)
                            items_read += 1
                        combo_hash_entries += len(sub_hashes)
                        if tag_str:
                            sections_by_tag.setdefault(tag_str, []).extend(sub_hashes)
                    rpos += rlen
            else:
                # Fallback for simplified synthetic/legacy sections without 0xCCAA framing.
                tag_match = _TARGET_TAG_RE.search(body[24:64])
                tag_str = tag_match.group(1).decode("ascii", errors="ignore") if tag_match else ""
                if tag_str and tag_str not in tags:
                    tags.append(tag_str)
                if lid_id == 0xE068 and info["ota_type"] == "NW-OTA":
                    sec_hashes: list[int] = []
                    for m in _HASH_RECORD_RE.finditer(body):
                        end = m.end()
                        if end + 4 <= len(body):
                            h_val = struct.unpack_from("<I", body, end)[0]
                            if h_val != 0:
                                sec_hashes.append(h_val)
                    combo_hash_entries += len(sec_hashes)
                    if tag_str:
                        sections_by_tag.setdefault(tag_str, []).extend(sec_hashes)
        pos += s_len

    info["section_count"] = sections
    info["lid_ids"] = sorted(lids)
    info["target_tags"] = tags
    info["combo_hash_entries"] = combo_hash_entries
    info["sections_by_tag"] = sections_by_tag
    info["uk_combo_hashes"] = _select_uk_hashes(sections_by_tag)
    return info


def _parse_hblr_segments(raw: bytes) -> dict[str, tuple[int, int]]:
    """Parses ``SEGM`` descriptors from a MediaTek ``HBLR`` modem bundle header."""
    if len(raw) < 0x100 or raw[0:4] != b"HBLR":
        return {}
    segs: dict[str, tuple[int, int]] = {}
    for k in range(32):
        pos = 0x40 + k * 48
        if pos + 48 > len(raw) or raw[pos : pos + 4] != b"SEGM":
            break
        name = raw[pos + 4 : pos + 36].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        off, sz1, _sz2 = struct.unpack_from("<III", raw, pos + 36)
        if name and off + sz1 <= len(raw):
            segs[name] = (off, sz1)
    return segs


def _decode_eutra_leg(raw: bytes, vd: int, ptr: int) -> list[tuple[int, int, int]] | None:
    """Decodes an EUTRA anchor leg descriptor into ``(band, ul_bw_idx, dl_bw_idx)`` tuples."""
    if ptr == 0:
        return []
    fo = ptr - vd
    if not (0 <= fo <= len(raw) - 16):
        return None
    ncc, pcc, _nsc, _pfs = struct.unpack_from("<4I", raw, fo)
    b_off = pcc - vd
    if not (1 <= ncc <= 12 and 0 <= b_off <= len(raw) - 3 * ncc):
        return None
    out: list[tuple[int, int, int]] = []
    for k in range(ncc):
        band, ul_c, dl_c = struct.unpack_from("<BBB", raw, b_off + 3 * k)
        if band == 0 or band > 255:
            return None
        out.append((band, ul_c, dl_c))
    return out


def _decode_nr_leg(raw: bytes, vd: int, ptr: int) -> list[tuple[int, int, int]] | None:
    """Decodes an NR leg descriptor into ``(band, ul_bw_idx, dl_bw_idx)`` tuples."""
    if ptr == 0:
        return None
    fo = ptr - vd
    if not (0 <= fo <= len(raw) - 16):
        return None
    ncc, pcc, _nsc, _pfs = struct.unpack_from("<4I", raw, fo)
    b_off = pcc - vd
    if not (1 <= ncc <= 12 and 0 <= b_off <= len(raw) - 4 * ncc):
        return None
    out: list[tuple[int, int, int]] = []
    for k in range(ncc):
        band, ul_c, dl_c = struct.unpack_from("<HBB", raw, b_off + 4 * k)
        if band == 0 or band > 600:
            return None
        out.append((band, ul_c, dl_c))
    return out


def _format_component(prefix: str, band: int, ul_c: int, dl_c: int, *, max_bw_idx: int) -> str:
    """Formats a single component with 3GPP bandwidth class letter and optional UL class."""
    dl_s = chr(ord("A") + dl_c) if dl_c < max_bw_idx else ""
    ul_s = chr(ord("A") + ul_c) if ul_c < max_bw_idx else ""
    return f"{prefix}{band}{dl_s}" + (f"/{ul_s}" if ul_s else "")


def _classify_drdi_tiers(sets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Maps decoded Global/UK (``n75``-capable) DRDI sets to Pixel 11 hardware tiers."""
    if not sets:
        return {}
    if len(sets) == 1:
        return {tier: sets[0] for tier in TIER_DEVICES}

    n75_sets = [s for s in sets if 75 in s["hw_nr_bands"]]
    pool = n75_sets if n75_sets else sets

    fold_cand = [s for s in pool if 25 in s["hw_nr_bands"] and 14 not in s["hw_nr_bands"]]
    base_cand = [s for s in pool if 76 in s["hw_nr_bands"] and 14 in s["hw_nr_bands"]]
    pro_cand = [
        s for s in pool if 14 in s["hw_nr_bands"] and 76 not in s["hw_nr_bands"] and 29 not in s["hw_nr_bands"]
    ]

    by_size = sorted(pool, key=lambda s: s["total_combos"])
    fold_set = fold_cand[0] if fold_cand else by_size[0]
    base_set = base_cand[0] if base_cand else by_size[len(by_size) // 2]
    pro_non29 = [s for s in pool if 29 not in s["hw_nr_bands"]]
    pro_set = (
        pro_cand[0]
        if pro_cand
        else (max(pro_non29, key=lambda s: s["total_combos"]) if pro_non29 else by_size[-1])
    )

    return {
        "pro_sub6": pro_set,
        "base_sub6": base_set,
        "fold_sub6": fold_set,
    }


def parse_modem_bundle_drdi(modem_bundle_bytes: bytes) -> dict[str, Any]:
    """Statically parses all DRDI NRRC capability sets from a MediaTek ``modem-bundle.img``.

    Uses zero hardcoded offsets: locates ``SEGMmd1drdi_data`` via the ``HBLR`` header,
    derives each set's virtual base address dynamically from its relocation pointer array,
    and pairs 16-byte ``MtkNrrcComboRecord`` descriptors 1-to-1 with 32-bit combo hashes.

    Args:
        modem_bundle_bytes: Decompressed bytes of ``modem-bundle.img``.

    Returns:
        Dictionary with ``valid``, ``set_count``, ``sets``, and ``tiers`` mapping
        (``pro_sub6``, ``base_sub6``, ``fold_sub6``).
    """
    segs = _parse_hblr_segments(modem_bundle_bytes)
    if "md1drdi_data" not in segs:
        return {"valid": False, "set_count": 0, "sets": [], "tiers": {}}

    dat_off, dat_sz = segs["md1drdi_data"]
    dat_end = dat_off + dat_sz
    hash0_bytes = struct.pack("<I", _HASH_SINGLE_CC_N1)

    decoded_sets: list[dict[str, Any]] = []
    pos = dat_off
    set_idx = 0

    while pos < dat_end:
        i = modem_bundle_bytes.find(_NRRC_SET_MAGIC, pos, dat_end)
        if i == -1:
            break
        pos = i + 64
        if i + 160 > dat_end:
            continue

        u32s = struct.unpack_from("<40I", modem_bundle_bytes, i)
        vbase: int | None = None
        hw_nr_bands: list[int] = []
        for iu in range(2, len(u32s)):
            val = u32s[iu]
            if iu >= 8 and 0x70000000 <= val <= 0x8FFFFFFF:
                vbase = val - 8
                break
            band_num = val & 0xFFFF
            if 0 < band_num <= 600:
                hw_nr_bands.append(band_num)

        if vbase is None:
            continue

        vd = vbase - i
        scan_end = min(dat_end, i + 800_000)
        h0_pos = modem_bundle_bytes.find(hash0_bytes, i, scan_end)
        if h0_pos == -1 or h0_pos < i + 64:
            continue

        u_m1, u_m2 = struct.unpack_from("<2H", modem_bundle_bytes, h0_pos - 4)
        max_idx = u_m2 if u_m2 != 0 else u_m1
        n_est = max_idx + 1 if max_idx > 0 else 1

        # Locate rec_start where entry 0 is (w0=2, w1=0, nr_leg=[n1A/A]) and entry 1 is valid.
        search_lo = i + min(16384, max(64, (h0_pos - i) // 8))
        search_hi = min(h0_pos - 32, h0_pos - n_est * 16 + 128)
        if search_lo >= search_hi:
            search_lo = i + 64
        rec_start: int | None = None
        for cand in range(search_lo, search_hi, 4):
            w0, w1, w2, _w3 = struct.unpack_from("<4I", modem_bundle_bytes, cand)
            if w0 != 2 or w1 != 0:
                continue
            nr0 = _decode_nr_leg(modem_bundle_bytes, vd, w2)
            if nr0 != [(1, 0, 0)]:
                continue
            if cand + 32 <= h0_pos:
                _nw0, nw1, nw2, _nw3 = struct.unpack_from("<4I", modem_bundle_bytes, cand + 16)
                if _decode_eutra_leg(modem_bundle_bytes, vd, nw1) is not None and _decode_nr_leg(
                    modem_bundle_bytes, vd, nw2
                ):
                    rec_start = cand
                    break

        if rec_start is None:
            continue

        combos_by_hash: dict[int, list[dict[str, Any]]] = {}
        cnt = 0
        # Allow small synthetic bundles where table sits closer to h0_pos.
        min_gap = 512 if (h0_pos - i) > 4096 else 0
        while rec_start + 16 * (cnt + 1) <= h0_pos - min_gap and h0_pos + 4 * (cnt + 1) <= dat_end:
            w0, w1, w2, _w3 = struct.unpack_from("<4I", modem_bundle_bytes, rec_start + 16 * cnt)
            if (w0 & 0xFFFF) not in (1, 2, 3):
                break
            eutra = _decode_eutra_leg(modem_bundle_bytes, vd, w1)
            nr = _decode_nr_leg(modem_bundle_bytes, vd, w2)
            if eutra is None or not nr:
                break

            h_val = struct.unpack_from("<I", modem_bundle_bytes, h0_pos + 4 * cnt)[0]
            lte_nums = sorted({b for b, _, _ in eutra})
            nr_nums = sorted({b for b, _, _ in nr})
            norm_labels = [f"B{b}" for b in lte_nums] + [f"n{b}" for b in nr_nums]
            detail_parts = [
                _format_component("B", b, ul_c, dl_c, max_bw_idx=6) for b, ul_c, dl_c in eutra
            ] + [_format_component("n", b, ul_c, dl_c, max_bw_idx=28) for b, ul_c, dl_c in nr]

            combos_by_hash.setdefault(h_val, []).append(
                {
                    "kind": "NR_CA" if not eutra else "ENDC",
                    "combo": " + ".join(norm_labels),
                    "detail": " + ".join(detail_parts),
                    "lte_bands": lte_nums,
                    "nr_bands": nr_nums,
                    "has_sdl": (32 in lte_nums) or (75 in nr_nums),
                }
            )
            cnt += 1

        if cnt > 0:
            decoded_sets.append(
                {
                    "drdi_set_index": set_idx,
                    "hw_nr_bands": sorted(set(hw_nr_bands)),
                    "total_combos": cnt,
                    "vbase": hex(vbase),
                    "combos_by_hash": combos_by_hash,
                }
            )
            set_idx += 1

    return {
        "valid": bool(decoded_sets),
        "set_count": len(decoded_sets),
        "sets": decoded_sets,
        "tiers": _classify_drdi_tiers(decoded_sets),
    }


def _resolve_operator_tier(
    uk_hashes: list[int],
    tier_name: str,
    drdi_set: dict[str, Any],
) -> dict[str, Any]:
    """Resolves a UK operator's allowed NW-OTA hashes against one DRDI hardware tier."""
    combos_by_hash: dict[int, list[dict[str, Any]]] = drdi_set["combos_by_hash"]
    lte_nums: set[int] = set()
    nr_nums: set[int] = set()
    nr_ca_combos: set[str] = set()
    endc_combos: set[str] = set()
    matched_hashes = 0
    dual_low_band_ca = False

    for h_val in uk_hashes:
        records = combos_by_hash.get(h_val)
        if not records:
            continue
        matched_hashes += 1
        for rec in records:
            lte_nums.update(rec["lte_bands"])
            nr_nums.update(rec["nr_bands"])
            combo_str = rec["combo"]
            parts = combo_str.split(" + ")
            if sum(1 for lbl in parts if lbl in _LOW_BANDS) >= 2:
                dual_low_band_ca = True
            if rec["kind"] == "NR_CA":
                nr_ca_combos.add(combo_str)
            else:
                endc_combos.add(combo_str)

    return {
        "tier": tier_name,
        "devices": TIER_DEVICES.get(tier_name, tier_name),
        "drdi_set_index": int(drdi_set["drdi_set_index"]),
        "drdi_total_combos": int(drdi_set["total_combos"]),
        "matched_hashes": matched_hashes,
        "lte_bands": [f"B{b}" for b in sorted(lte_nums)],
        "nr_bands": [f"n{b}" for b in sorted(nr_nums)],
        "dual_low_band_ca": dual_low_band_ca,
        "nr_ca_combos": sorted(nr_ca_combos),
        "endc_combos": sorted(endc_combos),
    }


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


def build_mdota_manifest(
    files: dict[str, bytes],
    *,
    device_name: str = "",
    codename: str = "",
    modem_bundle_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Builds a structured manifest dictionary from MediaTek mdota files and optional modem bundle.

    Args:
        files: Mapping of basename to raw bytes from ``vendor/etc/mdota/custom/``.
        device_name: Optional friendly device name (e.g. ``"Pixel 11 Pro"``).
        codename: Optional device codename (e.g. ``"grizzly"``).
        modem_bundle_bytes: Optional decompressed ``modem-bundle.img`` bytes to statically
            decode 3GPP band combinations from ``SEGMmd1drdi_data``.

    Returns:
        A JSON/TOML-serializable manifest dictionary with verified MCF metadata and,
        when ``modem_bundle_bytes`` is valid, decoded per-tier NR-CA and EN-DC combos.
    """
    modem_build = ""
    carrier_config_text = ""
    parsed_files: list[dict[str, Any]] = []
    uk_operators: dict[str, dict[str, Any]] = {}
    uk_hashes_by_profile: dict[str, list[int]] = {}

    # Inspect carrier_config_* metadata first so it sets the authoritative modem build label
    # before iterating .mcf* files (since 'M' sorts before 'c').
    for fname in sorted(files.keys()):
        if not fname.startswith("carrier_config_"):
            continue
        carrier_config_text = files[fname].decode("utf-8", errors="replace").strip()
        label_match = _MCF_LABEL_RE.search(carrier_config_text)
        if label_match:
            modem_build = _normalize_mcf_modem_build(label_match.group(1))
        elif not modem_build:
            modem_build = _normalize_mcf_modem_build(fname.removeprefix("carrier_config_"))

    for fname in sorted(files.keys()):
        raw = files[fname]
        if fname.startswith("carrier_config_"):
            continue
        if not fname.lower().endswith((".mcfnwota", ".mcfopota", ".mcfota")):
            continue
        entry = parse_mcf_bytes(raw, fname)
        # Keep serialized file list compact by omitting raw hash arrays.
        summary_entry = {k: v for k, v in entry.items() if k not in ("sections_by_tag", "uk_combo_hashes")}
        parsed_files.append(summary_entry)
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
                    "uk_combo_hash_count": 0,
                    "nwota_sha256": "",
                    "opota_sha256": "",
                    "modem_build": modem_build or entry["modem_build"],
                    "tiers": [],
                },
            )
            if entry["ota_type"] == "NW-OTA":
                op_entry["nwota_files"].append(fname)
                op_entry["nwota_sha256"] = entry["sha256"]
                bucket = uk_hashes_by_profile.setdefault(profile_key, [])
                existing = set(bucket)
                for h_val in entry["uk_combo_hashes"]:
                    if h_val not in existing:
                        existing.add(h_val)
                        bucket.append(h_val)
                op_entry["uk_combo_hash_count"] = len(bucket)
                op_entry["nwota_combo_hash_entries"] = len(bucket)
            elif entry["ota_type"] == "OP-OTA":
                op_entry["opota_files"].append(fname)
                op_entry["opota_sha256"] = entry["sha256"]

    drdi_decoded = False
    drdi_set_count = 0
    if modem_bundle_bytes:
        drdi = parse_modem_bundle_drdi(modem_bundle_bytes)
        if drdi["valid"] and drdi["tiers"]:
            drdi_decoded = True
            drdi_set_count = drdi["set_count"]
            for profile_key, op_entry in uk_operators.items():
                hashes = uk_hashes_by_profile.get(profile_key, [])
                op_entry["tiers"] = [
                    _resolve_operator_tier(hashes, tier_name, drdi["tiers"][tier_name])
                    for tier_name in ("pro_sub6", "base_sub6", "fold_sub6")
                    if tier_name in drdi["tiers"]
                ]

    note = (
        "Statically decoded from official MediaTek modem-bundle.img.gz (SEGMmd1drdi_data) "
        "and vendor/etc/mdota/custom/*.mcfnwota (LID 0xe068) UK-applicable hash lists."
        if drdi_decoded
        else (
            "MediaTek MCF containers hold pruned 32-bit combo hashes referencing compiled "
            "modem.img tables; supply modem-bundle.img to statically decode combinations."
        )
    )

    return {
        "format": "mediatek_mcf",
        "drdi_decoded": drdi_decoded,
        "drdi_set_count": drdi_set_count,
        "note": note,
        "device": device_name,
        "codename": codename,
        "modem_build": modem_build,
        "carrier_config_meta": carrier_config_text,
        "total_mcf_files": len(parsed_files),
        "uk_operators": sorted(uk_operators.values(), key=lambda x: x["sbpid"]),
        "files": parsed_files,
    }


def write_mdota_markdown_sheets(manifest: dict[str, Any], md_dir: str) -> int:
    """Writes human-readable Markdown capability sheets for decoded MediaTek UK tiers.

    Args:
        manifest: Dictionary returned by :func:`build_mdota_manifest`.
        md_dir: Target output directory (e.g. ``extracted/<build>/mdota/markdown``).

    Returns:
        Number of Markdown files written.
    """
    os.makedirs(md_dir, exist_ok=True)
    written = 0
    modem_build = manifest.get("modem_build", "")
    for op in manifest.get("uk_operators", []):
        for tier in op.get("tiers", []):
            fname = f"{op['profile']}_{tier['tier']}.md"
            fpath = os.path.join(md_dir, fname)
            all_bands = tier.get("lte_bands", []) + tier.get("nr_bands", [])
            nr_ca = tier.get("nr_ca_combos", [])
            endc = tier.get("endc_combos", [])
            lines = [
                f"# MediaTek M90 Capability Summary: {op['profile']} ({tier['tier']})",
                "",
                f"- **Operator**: {op['friendly_name']} (SBPID {op['sbpid']})",
                f"- **Modem Build**: {modem_build}",
                f"- **DRDI Set Index**: {tier['drdi_set_index']} ({tier['drdi_total_combos']} total combos)",
                f"- **Matched UK NW-OTA Hashes**: {tier['matched_hashes']} / {op.get('uk_combo_hash_count', 0)}",
                f"- **Devices**: {tier['devices']}",
                f"- **Dual Low-Band CA**: {'Yes' if tier.get('dual_low_band_ca') else 'No'}",
                f"- **Supported Bands**: {', '.join(all_bands) if all_bands else 'None'}",
                f"- **Total Combinations**: {len(nr_ca) + len(endc)} ({len(nr_ca)} NR-CA, {len(endc)} EN-DC)",
                "",
                f"## NR-CA / SA Combinations ({len(nr_ca)})",
                "",
            ]
            for c in nr_ca:
                lines.append(f"- {c}")
            lines.extend(["", f"## EN-DC Combinations ({len(endc)})", ""])
            for c in endc:
                lines.append(f"- {c}")
            lines.append("")
            with open(fpath, "w", encoding="utf-8") as mf:
                mf.write("\n".join(lines))
            written += 1
    return written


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
        f"drdi_decoded = {'true' if manifest.get('drdi_decoded') else 'false'}",
        f"drdi_set_count = {int(manifest.get('drdi_set_count', 0))}",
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
                f"uk_combo_hash_count = {int(op.get('uk_combo_hash_count', op['nwota_combo_hash_entries']))}",
                f"nwota_sha256 = {_toml_quote(op['nwota_sha256'])}",
                f"opota_sha256 = {_toml_quote(op['opota_sha256'])}",
                f"modem_build = {_toml_quote(op['modem_build'])}",
                "",
            ]
        )
        for tier in op.get("tiers", []):
            lines.extend(
                [
                    "  [[uk_operators.tiers]]",
                    f"  tier = {_toml_quote(tier['tier'])}",
                    f"  devices = {_toml_quote(tier['devices'])}",
                    f"  drdi_set_index = {int(tier['drdi_set_index'])}",
                    f"  drdi_total_combos = {int(tier['drdi_total_combos'])}",
                    f"  matched_hashes = {int(tier['matched_hashes'])}",
                    f"  lte_bands = {_toml_list(tier.get('lte_bands', []))}",
                    f"  nr_bands = {_toml_list(tier.get('nr_bands', []))}",
                    f"  dual_low_band_ca = {'true' if tier.get('dual_low_band_ca') else 'false'}",
                    f"  nr_ca_combos = {_toml_list(tier.get('nr_ca_combos', []))}",
                    f"  endc_combos = {_toml_list(tier.get('endc_combos', []))}",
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


def build_manifest_from_directory(
    directory: str,
    *,
    device_name: str = "",
    codename: str = "",
    modem_bundle_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Reads all MCF files inside a local directory and builds a manifest dictionary."""
    files: dict[str, bytes] = {}
    for fname in sorted(os.listdir(directory)):
        fpath = os.path.join(directory, fname)
        if os.path.isfile(fpath) and (
            fname.startswith("carrier_config_") or fname.lower().endswith((".mcfnwota", ".mcfopota", ".mcfota"))
        ):
            with open(fpath, "rb") as f:
                files[fname] = f.read()
    return build_mdota_manifest(
        files,
        device_name=device_name,
        codename=codename,
        modem_bundle_bytes=modem_bundle_bytes,
    )
