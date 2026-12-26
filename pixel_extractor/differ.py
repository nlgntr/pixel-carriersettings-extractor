#!/usr/bin/env python3
"""Semantic differ module to compare carrier configs, UE capabilities, MCF manifests, and cfg.db across builds."""

from __future__ import annotations

import glob
import json
import os
import sqlite3
import sys
import tomllib
from typing import Any

from .common import get_friendly_build_name


def find_extracted_builds(extracted_dir: str = "extracted") -> list[str]:
    """Finds all extracted build directories under ``extracted_dir``, sorted newest first.

    Args:
        extracted_dir: Root directory containing extracted build folders.

    Returns:
        A sorted list of directory paths corresponding to extracted Android builds.
    """
    builds = [b for b in glob.glob(os.path.join(extracted_dir, "android_*")) if os.path.isdir(b)]
    return sorted(builds, reverse=True)


def get_devices_in_build(build_path: str) -> list[str]:
    """Locates all device variant subdirectories for a given build path."""
    cs_path = os.path.join(build_path, "carrier_settings")
    if not os.path.exists(cs_path):
        return []
    return sorted(
        os.path.join(cs_path, d) for d in os.listdir(cs_path) if os.path.isdir(os.path.join(cs_path, d))
    )


def load_toml_config(filepath: str, *, strip_version: bool = True) -> dict[str, Any] | None:
    """Loads a TOML configuration file and optionally strips volatile metadata like version strings."""
    try:
        with open(filepath, encoding="utf-8") as f:
            data = tomllib.loads(f.read())
        if strip_version and "settings" in data and isinstance(data["settings"], dict):
            data["settings"].pop("version", None)
        return data
    except Exception as e:
        print(f"Error parsing {filepath}: {e}")
        return None


def _flatten_config(obj: Any, prefix: str = "") -> dict[str, Any]:
    """Flattens nested config dictionaries into dotted key-path maps for semantic diffing."""
    flat: dict[str, Any] = {}
    if isinstance(obj, dict) and not ("value" in obj and len(obj) == 1):
        if not obj and prefix:
            flat[prefix] = {}
            return flat
        for k in sorted(obj.keys()):
            path = f"{prefix}.{k}" if prefix else str(k)
            val = obj[k]
            if isinstance(val, dict) and not ("value" in val and len(val) == 1):
                flat.update(_flatten_config(val, path))
            else:
                flat[path] = val
    else:
        if prefix:
            flat[prefix] = obj
    return flat


def _diff_flat_dicts(old_dict: dict[str, Any], new_dict: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Diffs two flattened config dictionaries into added, removed, and modified lists."""
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    all_keys = sorted(set(old_dict.keys()) | set(new_dict.keys()))
    for key in all_keys:
        if key not in old_dict:
            added.append({"key": key, "new_value": new_dict[key]})
        elif key not in new_dict:
            removed.append({"key": key, "old_value": old_dict[key]})
        elif old_dict[key] != new_dict[key]:
            modified.append({"key": key, "old_value": old_dict[key], "new_value": new_dict[key]})

    return {"added": added, "removed": removed, "modified": modified}


def _apn_identity(apn: dict[str, Any]) -> tuple[str, str]:
    """Returns a stable identity key for matching APNs across builds."""
    return (str(apn.get("name", "")).strip(), str(apn.get("value", "")).strip())


def _diff_apns(old_apns: list[dict[str, Any]], new_apns: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Diffs two lists of APN dicts matched by ``(name, value)``."""
    old_map = {_apn_identity(a): a for a in old_apns}
    new_map = {_apn_identity(a): a for a in new_apns}

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    for ident in sorted(set(old_map.keys()) | set(new_map.keys())):
        if ident not in old_map:
            added.append(new_map[ident])
        elif ident not in new_map:
            removed.append(old_map[ident])
        elif old_map[ident] != new_map[ident]:
            modified.append(
                {
                    "name": ident[0],
                    "value": ident[1],
                    "changes": _diff_flat_dicts(old_map[ident], new_map[ident]),
                }
            )
    return {"added": added, "removed": removed, "modified": modified}


def _aggregate_uecap_sets(uecaps: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregates normalized bands, NR-CA, EN-DC, and modem versions across capability profiles."""
    lte_bands: set[str] = set()
    nr_bands: set[str] = set()
    nr_ca: set[str] = set()
    endc: set[str] = set()
    versions: set[int] = set()
    for cap in uecaps:
        lte_bands.update(cap.get("lte_bands", []))
        nr_bands.update(cap.get("nr_bands", []))
        nr_ca.update(cap.get("nr_ca_combos", []))
        endc.update(cap.get("endc_combos", []))
        ver = cap.get("modem_config_version", 0)
        if isinstance(ver, int) and ver > 0:
            versions.add(ver)
    return {
        "lte_bands": lte_bands,
        "nr_bands": nr_bands,
        "nr_ca": nr_ca,
        "endc": endc,
        "versions": sorted(versions),
    }


def _diff_uecaps(old_caps: list[dict[str, Any]], new_caps: list[dict[str, Any]]) -> dict[str, Any]:
    """Diffs normalized radio capability bands and combinations between two carrier records."""
    o = _aggregate_uecap_sets(old_caps)
    n = _aggregate_uecap_sets(new_caps)
    added_bands = sorted((n["lte_bands"] | n["nr_bands"]) - (o["lte_bands"] | o["nr_bands"]))
    removed_bands = sorted((o["lte_bands"] | o["nr_bands"]) - (n["lte_bands"] | n["nr_bands"]))
    added_nr_ca = sorted(n["nr_ca"] - o["nr_ca"])
    removed_nr_ca = sorted(o["nr_ca"] - n["nr_ca"])
    added_endc = sorted(n["endc"] - o["endc"])
    removed_endc = sorted(o["endc"] - n["endc"])
    versions_changed = o["versions"] != n["versions"]
    has_changes = bool(
        added_bands or removed_bands or added_nr_ca or removed_nr_ca or added_endc or removed_endc or versions_changed
    )
    return {
        "has_changes": has_changes,
        "old_versions": o["versions"],
        "new_versions": n["versions"],
        "added_bands": added_bands,
        "removed_bands": removed_bands,
        "added_nr_ca": added_nr_ca,
        "removed_nr_ca": removed_nr_ca,
        "added_endc": added_endc,
        "removed_endc": removed_endc,
    }


def _diff_mdota(old_mdota: dict[str, Any] | None, new_mdota: dict[str, Any] | None) -> dict[str, Any]:
    """Diffs MediaTek MCF metadata (hashes, modem build, combo hash entry counts)."""
    if not old_mdota and not new_mdota:
        return {"has_changes": False}
    o = old_mdota or {}
    n = new_mdota or {}
    changes: dict[str, Any] = {}
    for field in ("modem_build", "nwota_sha256", "opota_sha256", "nwota_combo_hash_entries", "matched_hashes"):
        if o.get(field) != n.get(field):
            changes[field] = {"old": o.get(field), "new": n.get(field)}
    return {"has_changes": bool(changes), "changes": changes}


def diff_carrier_records(old_carrier: dict[str, Any], new_carrier: dict[str, Any]) -> dict[str, Any]:
    """Computes a structured semantic diff between two compiled carrier record dicts.

    Args:
        old_carrier: Baseline carrier entry from compiled database.
        new_carrier: Target carrier entry from compiled database.

    Returns:
        Structured dictionary describing version, config, APN, feature, uecap, and mdota changes.
    """
    old_ver = old_carrier.get("version")
    new_ver = new_carrier.get("version")
    config_diff = _diff_flat_dicts(
        _flatten_config(old_carrier.get("configs", {})),
        _flatten_config(new_carrier.get("configs", {})),
    )
    apn_diff = _diff_apns(old_carrier.get("apns", []), new_carrier.get("apns", []))
    uecap_diff = _diff_uecaps(old_carrier.get("uecaps", []), new_carrier.get("uecaps", []))
    mdota_diff = _diff_mdota(old_carrier.get("mdota"), new_carrier.get("mdota"))

    old_feats = old_carrier.get("features", {})
    new_feats = new_carrier.get("features", {})
    feature_changes = [
        {"feature": k, "old_value": old_feats.get(k), "new_value": new_feats.get(k)}
        for k in sorted(set(old_feats.keys()) | set(new_feats.keys()))
        if old_feats.get(k) != new_feats.get(k)
    ]

    total_changes = (
        len(config_diff["added"])
        + len(config_diff["removed"])
        + len(config_diff["modified"])
        + len(apn_diff["added"])
        + len(apn_diff["removed"])
        + len(apn_diff["modified"])
        + len(uecap_diff["added_bands"])
        + len(uecap_diff["removed_bands"])
        + len(uecap_diff["added_nr_ca"])
        + len(uecap_diff["removed_nr_ca"])
        + len(uecap_diff["added_endc"])
        + len(uecap_diff["removed_endc"])
        + (1 if mdota_diff["has_changes"] else 0)
    )

    return {
        "carrier_name": new_carrier.get("carrier_name") or old_carrier.get("carrier_name"),
        "version_changed": old_ver != new_ver,
        "old_version": old_ver,
        "new_version": new_ver,
        "configs": config_diff,
        "apns": apn_diff,
        "features": feature_changes,
        "uecaps": uecap_diff,
        "mdota": mdota_diff,
        "total_changes": total_changes,
    }


def _find_device_dir_in_build(build_dict: dict[str, Any], device_selector: str) -> str | None:
    """Finds a device_dir key matching either exact dir name or codename suffix."""
    devices = build_dict.get("devices", {})
    if device_selector in devices:
        return device_selector
    sel_lower = device_selector.lower()
    for dev_dir in devices:
        if dev_dir.split("_")[-1].lower() == sel_lower or sel_lower in dev_dir.lower():
            return dev_dir
    return None


def diff_builds_for_device(
    db: dict[str, Any],
    device_selector: str,
    old_build_id: str,
    new_build_id: str,
    *,
    carrier_filter: str | None = None,
) -> dict[str, Any]:
    """Produces a complete semantic changelog between two builds for a given Pixel device."""
    builds = db.get("builds", {})
    if old_build_id not in builds:
        raise ValueError(f"Baseline build '{old_build_id}' not found in compiled database.")
    if new_build_id not in builds:
        raise ValueError(f"Target build '{new_build_id}' not found in compiled database.")

    old_dev_dir = _find_device_dir_in_build(builds[old_build_id], device_selector)
    new_dev_dir = _find_device_dir_in_build(builds[new_build_id], device_selector)
    if not old_dev_dir or not new_dev_dir:
        raise ValueError(
            f"Device '{device_selector}' is not present in both {old_build_id} and {new_build_id}."
        )

    old_carriers = builds[old_build_id]["devices"][old_dev_dir]["carriers"]
    new_carriers = builds[new_build_id]["devices"][new_dev_dir]["carriers"]
    filter_lower = carrier_filter.lower() if carrier_filter else None

    added_carriers: list[str] = []
    removed_carriers: list[str] = []
    changed_carriers: dict[str, dict[str, Any]] = {}

    for cfile in sorted(set(old_carriers.keys()) | set(new_carriers.keys())):
        if filter_lower and filter_lower not in cfile.lower():
            continue
        if cfile not in old_carriers:
            added_carriers.append(cfile)
        elif cfile not in new_carriers:
            removed_carriers.append(cfile)
        else:
            d = diff_carrier_records(old_carriers[cfile], new_carriers[cfile])
            if d["total_changes"] > 0 or d["version_changed"]:
                changed_carriers[cfile] = d

    return {
        "device": builds[new_build_id]["devices"][new_dev_dir]["friendly_name"],
        "device_dir": new_dev_dir,
        "old_build": old_build_id,
        "old_build_friendly": builds[old_build_id].get("friendly_name", get_friendly_build_name(old_build_id)),
        "new_build": new_build_id,
        "new_build_friendly": builds[new_build_id].get("friendly_name", get_friendly_build_name(new_build_id)),
        "added_carriers": added_carriers,
        "removed_carriers": removed_carriers,
        "changed_carriers": changed_carriers,
        "total_changed_carriers": len(changed_carriers),
    }


def format_diff_report(diff_result: dict[str, Any], fmt: str = "text") -> str:
    """Formats a :func:`diff_builds_for_device` result as text, Markdown, or JSON."""
    if fmt == "json":
        return json.dumps(diff_result, indent=2, sort_keys=True)

    lines: list[str] = []
    if fmt == "markdown":
        lines.append(f"### {diff_result['device']}: `{diff_result['old_build']}` → `{diff_result['new_build']}`")
        lines.append("")
        if (
            not diff_result["added_carriers"]
            and not diff_result["removed_carriers"]
            and not diff_result["changed_carriers"]
        ):
            lines.append("_No carrier setting or capability changes detected._")
            return "\n".join(lines)

        if diff_result["added_carriers"]:
            lines.append(f"- **Added carriers**: {', '.join(f'`{c}`' for c in diff_result['added_carriers'])}")
        if diff_result["removed_carriers"]:
            lines.append(f"- **Removed carriers**: {', '.join(f'`{c}`' for c in diff_result['removed_carriers'])}")

        for cfile, d in sorted(diff_result["changed_carriers"].items()):
            ver_note = f" (v{d['old_version']} → v{d['new_version']})" if d["version_changed"] else ""
            lines.append(f"\n#### `{cfile}`{ver_note}")
            for item in d["configs"]["added"]:
                lines.append(f"- **+ Config** `{item['key']}` = `{json.dumps(item['new_value'])}`")
            for item in d["configs"]["removed"]:
                lines.append(f"- **- Config** `{item['key']}` (was `{json.dumps(item['old_value'])}`)")
            for item in d["configs"]["modified"]:
                lines.append(
                    f"- **~ Config** `{item['key']}`: `{json.dumps(item['old_value'])}` → "
                    f"`{json.dumps(item['new_value'])}`"
                )
            if d["uecaps"]["added_bands"]:
                lines.append(f"- **+ Bands**: {', '.join(d['uecaps']['added_bands'])}")
            if d["uecaps"]["removed_bands"]:
                lines.append(f"- **- Bands**: {', '.join(d['uecaps']['removed_bands'])}")
            if d["uecaps"]["added_nr_ca"]:
                sample_nr = ", ".join(d["uecaps"]["added_nr_ca"][:12])
                lines.append(f"- **+ NR-CA ({len(d['uecaps']['added_nr_ca'])})**: {sample_nr}")
            if d["uecaps"]["added_endc"]:
                sample_en = ", ".join(d["uecaps"]["added_endc"][:12])
                lines.append(f"- **+ EN-DC ({len(d['uecaps']['added_endc'])})**: {sample_en}")
            if d["mdota"]["has_changes"]:
                lines.append(f"- **~ MediaTek MCF**: `{json.dumps(d['mdota']['changes'])}`")
        return "\n".join(lines)

    # Plain text format
    lines.append(f"=== {diff_result['device']} ===")
    lines.append(f"Baseline: {diff_result['old_build_friendly']} ({diff_result['old_build']})")
    lines.append(f"Target:   {diff_result['new_build_friendly']} ({diff_result['new_build']})")
    lines.append("=" * 68)
    if (
        not diff_result["added_carriers"]
        and not diff_result["removed_carriers"]
        and not diff_result["changed_carriers"]
    ):
        lines.append("No semantic changes detected.")
        return "\n".join(lines)

    if diff_result["added_carriers"]:
        lines.append(f"Added carriers:   {', '.join(diff_result['added_carriers'])}")
    if diff_result["removed_carriers"]:
        lines.append(f"Removed carriers: {', '.join(diff_result['removed_carriers'])}")

    for cfile, d in sorted(diff_result["changed_carriers"].items()):
        ver_note = f" [version {d['old_version']} -> {d['new_version']}]" if d["version_changed"] else ""
        lines.append(f"\n* {cfile}{ver_note} ({d['total_changes']} change(s))")
        for item in d["configs"]["added"]:
            lines.append(f"    + config {item['key']} = {item['new_value']!r}")
        for item in d["configs"]["removed"]:
            lines.append(f"    - config {item['key']} (was {item['old_value']!r})")
        for item in d["configs"]["modified"]:
            lines.append(f"    ~ config {item['key']}: {item['old_value']!r} -> {item['new_value']!r}")
        for apn in d["apns"]["added"]:
            lines.append(f"    + APN {apn.get('name')} ({apn.get('value')})")
        for apn in d["apns"]["removed"]:
            lines.append(f"    - APN {apn.get('name')} ({apn.get('value')})")
        for apn in d["apns"]["modified"]:
            lines.append(f"    ~ APN {apn['name']} ({apn['value']})")
        if d["uecaps"]["added_bands"]:
            lines.append(f"    + bands: {', '.join(d['uecaps']['added_bands'])}")
        if d["uecaps"]["removed_bands"]:
            lines.append(f"    - bands: {', '.join(d['uecaps']['removed_bands'])}")
        if d["uecaps"]["added_nr_ca"]:
            sample_nr = ", ".join(d["uecaps"]["added_nr_ca"][:8])
            lines.append(f"    + NR-CA ({len(d['uecaps']['added_nr_ca'])}): {sample_nr}")
        if d["uecaps"]["added_endc"]:
            sample_en = ", ".join(d["uecaps"]["added_endc"][:8])
            lines.append(f"    + EN-DC ({len(d['uecaps']['added_endc'])}): {sample_en}")
        if d["mdota"]["has_changes"]:
            lines.append(f"    ~ MediaTek MCF: {d['mdota']['changes']}")
    return "\n".join(lines)


def print_dict_diff(d1: Any, d2: Any, path: str = "") -> None:
    """Recursively compares two parsed TOML objects and prints structural/value diffs."""
    if isinstance(d1, dict) and isinstance(d2, dict):
        all_keys = sorted(set(d1.keys()) | set(d2.keys()))
        for k in all_keys:
            new_path = f"{path}.{k}" if path else k
            if k not in d1:
                print(f"  * Key '{new_path}' is missing in baseline")
            elif k not in d2:
                print(f"  * Key '{new_path}' is missing in target")
            else:
                print_dict_diff(d1[k], d2[k], new_path)
    elif isinstance(d1, list) and isinstance(d2, list):
        if len(d1) != len(d2):
            print(f"  * List at '{path}' has different lengths: baseline={len(d1)}, target={len(d2)}")
        else:
            for idx, (item1, item2) in enumerate(zip(d1, d2)):
                print_dict_diff(item1, item2, f"{path}[{idx}]")
    else:
        if d1 != d2:
            print(f"  * Difference at '{path}':")
            print(f"    - Baseline: {d1}")
            print(f"    - Target:   {d2}")


def diff_cfg_databases(db1_path: str, db2_path: str) -> None:
    """Compares two SQLite baseband modem databases and logs differences in configs."""
    if not os.path.exists(db1_path):
        print(f"Error: Database 1 not found at '{db1_path}'")
        return
    if not os.path.exists(db2_path):
        print(f"Error: Database 2 not found at '{db2_path}'")
        return

    print("Comparing Modem Databases:")
    print(f"  DB 1: {os.path.abspath(db1_path)}")
    print(f"  DB 2: {os.path.abspath(db2_path)}")
    print("=" * 60)

    conn1 = sqlite3.connect(db1_path)
    conn2 = sqlite3.connect(db2_path)
    try:
        c1 = conn1.cursor()
        c2 = conn2.cursor()

        c1.execute("SELECT carrier_id, name FROM confnames")
        names1 = {row[0]: row[1] for row in c1.fetchall()}
        c2.execute("SELECT carrier_id, name FROM confnames")
        names2 = {row[0]: row[1] for row in c2.fetchall()}

        added_carriers = {cid: names2[cid] for cid in names2 if cid not in names1}
        removed_carriers = {cid: names1[cid] for cid in names1 if cid not in names2}

        print("\nAdded Carriers:", added_carriers or "None")
        print("Removed Carriers:", removed_carriers or "None")

        c1.execute("SELECT carrier_id, iccid_prefix FROM iin")
        iin1: dict[Any, set[str]] = {}
        for cid, prefix in c1.fetchall():
            iin1.setdefault(cid, set()).add(prefix)

        c2.execute("SELECT carrier_id, iccid_prefix FROM iin")
        iin2: dict[Any, set[str]] = {}
        for cid, prefix in c2.fetchall():
            iin2.setdefault(cid, set()).add(prefix)

        iin_changes = []
        for cid in sorted(set(iin1.keys()) | set(iin2.keys())):
            added_p = iin2.get(cid, set()) - iin1.get(cid, set())
            removed_p = iin1.get(cid, set()) - iin2.get(cid, set())
            if added_p or removed_p:
                iin_changes.append((cid, names2.get(cid) or names1.get(cid) or f"Unknown ({cid})", added_p, removed_p))

        if iin_changes:
            print("\nICCID/IIN Rule Changes:")
            for cid, name, added_p, removed_p in iin_changes:
                print(f"  * {name} (ID {cid}): +{sorted(added_p)} -{sorted(removed_p)}")
        else:
            print("\nICCID/IIN Rule Changes: None")

        c1.execute("SELECT carrier_id, confman FROM confmap")
        hash1 = {row[0]: row[1] for row in c1.fetchall()}
        c2.execute("SELECT carrier_id, confman FROM confmap")
        hash2 = {row[0]: row[1] for row in c2.fetchall()}

        changed = [
            (cid, names2.get(cid) or names1.get(cid) or f"Unknown ({cid})", hash1[cid], hash2[cid])
            for cid in sorted(hash1.keys())
            if cid in hash2 and hash1[cid] != hash2[cid]
        ]
        if changed:
            print("\nChanged Baseband Config Tables:")
            for cid, name, h1, h2 in changed:
                print(f"  * {name} (ID {cid}): {h1} -> {h2}")
        else:
            print("\nChanged Baseband Config Tables: None")
    except sqlite3.Error as ex:
        print(f"SQLite Error during comparison: {ex}")
    finally:
        conn1.close()
        conn2.close()


def main(
    *,
    build_a: str | None = None,
    build_b: str | None = None,
    device: str | None = None,
    carrier: str | None = None,
    output_format: str = "text",
) -> None:
    """Entry point for CLI semantic build-to-build or cross-device comparisons."""
    from .compiler import compile_database

    db = compile_database(write_indexes=False)
    builds = db.get("builds", {})
    if not builds:
        print("No extracted builds found in 'extracted/'. Run sync-otas or extract-all first.")
        sys.exit(1)

    if build_a and build_b and device:
        result = diff_builds_for_device(db, device, build_a, build_b, carrier_filter=carrier)
        print(format_diff_report(result, output_format))
        return

    # Auto-pick the two newest builds sharing the requested device (or any device).
    devices_index = db.get("devices_index", {})
    if device:
        dev_key = None
        for k, meta in devices_index.items():
            if k == device or meta["codename"].lower() == device.lower():
                dev_key = k
                break
        if not dev_key:
            print(f"Error: Device '{device}' not found in extracted builds.")
            sys.exit(1)
        dev_builds = devices_index[dev_key]["builds"]
        if len(dev_builds) < 2 and not (build_a and build_b):
            print(f"Device '{dev_key}' only has {len(dev_builds)} extracted build(s): {dev_builds}")
            sys.exit(0)
        b_new = build_b or dev_builds[0]
        b_old = build_a or dev_builds[1]
        result = diff_builds_for_device(db, dev_key, b_old, b_new, carrier_filter=carrier)
        print(format_diff_report(result, output_format))
        return

    # Default: report diffs across every device that has at least two extracted builds (latest vs previous).
    reports = []
    for dev_key, meta in sorted(devices_index.items(), key=lambda item: (-item[1]["generation"], item[0])):
        dev_builds = meta["builds"]
        if len(dev_builds) < 2:
            continue
        b_new = build_b or dev_builds[0]
        b_old = build_a or dev_builds[1]
        if b_new in dev_builds and b_old in dev_builds and b_new != b_old:
            res = diff_builds_for_device(db, dev_key, b_old, b_new, carrier_filter=carrier)
            if res["changed_carriers"] or res["added_carriers"] or res["removed_carriers"]:
                reports.append(res)

    if output_format == "json":
        print(json.dumps(reports, indent=2, sort_keys=True))
    elif not reports:
        print("No carrier setting or capability changes detected between the latest two builds.")
    else:
        for idx, rep in enumerate(reports):
            if idx > 0:
                print("\n" + ("---\n" if output_format == "markdown" else ""))
            print(format_diff_report(rep, output_format))


if __name__ == "__main__":
    main()
