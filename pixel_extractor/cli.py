"""Orchestrate Pixel Carrier Settings, UE capabilities, OTA sync, and diff commands."""

from __future__ import annotations

import argparse
import glob
import http.server
import os
import sys
from pathlib import Path

from . import __version__, compiler, differ, extractor
from .common import DEFAULT_SYNC_DEVICES, get_modem_family, parse_image_name
from .ota import fetch_ota_catalog, is_ota_source, open_source_archive, select_missing_otas


def get_factory_images(image_path: str | None = None) -> list[str]:
    """Locates target factory ZIPs, local OTA ZIPs, or remote HTTPS OTA URLs.

    Args:
        image_path: Path or HTTPS URL to a specific image, if provided by the user.

    Returns:
        A list of target image paths or URLs.
    """
    if image_path:
        if image_path.startswith(("http://", "https://")):
            return [image_path]
        if not os.path.exists(image_path):
            print(f"Error: The specified file '{image_path}' does not exist.")
            sys.exit(1)
        return [image_path]

    print("Scanning current directory for factory/OTA image ZIPs...")
    images = sorted(glob.glob("*-factory-*.zip") + glob.glob("*-ota-*.zip"))
    if not images:
        print("No factory or OTA image ZIP files found in the current directory.")
        print("Use 'sync-otas' to stream the latest OTAs directly from Google, or pass --image.")
        sys.exit(1)
    return images


def handle_extract_all(args: argparse.Namespace) -> None:
    """Runs the full end-to-end extraction pipeline for local images or OTA URLs."""
    images = get_factory_images(args.image)
    countries = [c.strip().lower() for c in args.country.split(",")]
    out_base_dir = os.path.abspath(args.output)

    for src in images:
        info = parse_image_name(src)
        archive = open_source_archive(src) if is_ota_source(src) else None
        print(f"\nRunning full extraction for: {src}")
        print("=================== 1. Extracting Carrier Settings (.pb + .toml) ===================")
        extractor.extract_carrier_settings(src, countries, out_base_dir, image_info=info, archive=archive)

        print("\n=================== 2. Extracting Modem Config / MCF Manifest ===================")
        extractor.extract_cfg_db(src, out_base_dir, image_info=info, archive=archive)

        print("\n=================== 3. Extracting UE Radio Capabilities ===================")
        extractor.extract_uecaps(src, countries, "markdown", True, out_base_dir, image_info=info, archive=archive)

    print("\nUnified extraction job completed successfully!")


def handle_sync_otas(args: argparse.Namespace) -> None:
    """Discovers new full OTAs on developers.google.com/android/ota and streams needed files."""
    devices = [d.strip().lower() for d in args.devices.split(",") if d.strip()]
    countries = [c.strip().lower() for c in args.country.split(",") if c.strip()]
    out_base_dir = os.path.abspath(args.output)

    print("Fetching Pixel full OTA catalog from developers.google.com/android/ota...")
    catalog = fetch_ota_catalog()
    print(f"Catalog contains {len(catalog)} total OTA entries.")

    missing = select_missing_otas(
        catalog,
        out_base_dir,
        devices=devices,
        latest_only=not args.all_new,
        include_carrier_forks=args.include_carrier_forks,
        build_filter=args.build_filter,
    )

    if not missing:
        print("All selected devices are already up to date!")
        if args.compile:
            compiler.main()
        return

    print(f"\nSelected {len(missing)} OTA(s) to sync:")
    for entry in missing:
        fam = get_modem_family(entry.codename)
        print(f"  - {entry.codename:10s} [{fam:12s}] {entry.version_label} -> {entry.dir_name}")

    if args.dry_run:
        print("\nDry run complete; no files were downloaded or modified.")
        return

    # Deduplicate vendor extraction (uecaps / mdota / cfg.db) once per (dir_name, modem_family).
    vendor_extracted: set[tuple[str, str]] = set()
    failures: list[tuple[str, str]] = []

    for entry in missing:
        info = parse_image_name(
            entry.url,
            android_version_hint=entry.android_version,
            release_month_hint=entry.release_month,
        )
        modem_fam = info["modem_family"]
        vendor_key = (info["dir_name"], modem_fam)
        print(f"\n>>> Syncing {info['device']} ({entry.codename}) — {entry.build_id.upper()} [{modem_fam}]")
        try:
            archive = open_source_archive(entry.url)
            extractor.extract_carrier_settings(
                entry.url,
                countries,
                out_base_dir,
                image_info=info,
                archive=archive,
            )
            if vendor_key not in vendor_extracted:
                extractor.extract_uecaps(
                    entry.url,
                    countries,
                    "markdown",
                    True,
                    out_base_dir,
                    image_info=info,
                    archive=archive,
                )
                vendor_extracted.add(vendor_key)
            else:
                print(f"  Skipping vendor extraction (already synced for {info['dir_name']} / {modem_fam}).")
        except Exception as exc:
            print(f"  ERROR syncing {entry.codename} ({entry.build_id}): {exc}")
            failures.append((entry.codename, str(exc)))

    if args.compile:
        print("\nCompiling updated web dashboard...")
        compiler.main()

    if failures:
        print(f"\nCompleted with {len(failures)} failure(s):")
        for cn, msg in failures:
            print(f"  - {cn}: {msg}")
        sys.exit(1)

    print(f"\nSuccessfully synced {len(missing)} OTA(s)!")


def handle_extract_carrier_settings(args: argparse.Namespace) -> None:
    """Extracts CarrierSettings protobuf files and decodes them to TOML."""
    images = get_factory_images(args.image)
    countries = [c.strip().lower() for c in args.country.split(",")]
    out_base_dir = os.path.abspath(args.output)

    for src in images:
        extractor.extract_carrier_settings(src, countries, out_base_dir)
    print("\nCarrier Settings extraction completed successfully!")


def handle_extract_cfg_db(args: argparse.Namespace) -> None:
    """Extracts Shannon cfg.db or verified MediaTek mdota manifest."""
    images = get_factory_images(args.image)
    out_base_dir = os.path.abspath(args.output)

    for src in images:
        extractor.extract_cfg_db(src, out_base_dir)
    print("\nModem config extraction completed successfully!")


def handle_extract_uecaps(args: argparse.Namespace) -> None:
    """Extracts and decodes radio capabilities (uecapconfig) or MediaTek MCF manifest."""
    images = get_factory_images(args.image)
    countries = [c.strip().lower() for c in args.country.split(",")]
    out_base_dir = os.path.abspath(args.output)
    export_bin = not args.no_bin

    for src in images:
        extractor.extract_uecaps(src, countries, args.format, export_bin, out_base_dir)
    print("\nUE Capabilities extraction completed successfully!")


def handle_compile(args: argparse.Namespace) -> None:
    """Compiles extracted build configurations into docs/carrier_data.pb."""
    print("Compiling static web showcase database...")
    compiler.main()


def handle_diff(args: argparse.Namespace) -> None:
    """Runs semantic build-to-build carrier and capability comparisons."""
    differ.main(
        build_a=args.build_a,
        build_b=args.build_b,
        device=args.device,
        carrier=args.carrier,
        output_format=args.format,
    )


def handle_diff_cfg(args: argparse.Namespace) -> None:
    """Compares two SQLite Shannon modem configuration database files."""
    differ.diff_cfg_databases(args.db1, args.db2)


def serve(args: argparse.Namespace | None = None) -> None:
    """Runs a local static web server for the compiled dashboard under docs/."""
    docs_dir = Path(__file__).resolve().parent.parent / "docs"
    if not docs_dir.is_dir():
        print(f"Error: dashboard directory not found at {docs_dir}")
        return
    os.chdir(docs_dir)
    port = 8000
    handler = http.server.SimpleHTTPRequestHandler
    print(f"Serving dashboard at http://localhost:{port}/  (Ctrl+C to stop)")
    try:
        with http.server.ThreadingHTTPServer(("", port), handler) as httpd:
            httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")


def main() -> None:
    """Main CLI command dispatcher."""
    parser = argparse.ArgumentParser(
        description="Google Pixel Carrier Settings, UE Capabilities & Automated OTA Sync CLI."
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(
        dest="command",
        title="commands",
        description="Available subcommands",
        required=True,
    )

    # Subcommand: sync-otas
    p_sync = subparsers.add_parser(
        "sync-otas",
        help="Check developers.google.com/android/ota and stream missing full OTAs via HTTP Range requests.",
    )
    p_sync.add_argument(
        "-d",
        "--devices",
        default=",".join(DEFAULT_SYNC_DEVICES),
        help="Comma-separated Pixel codenames to check (default: active Pixel 8–11 series).",
    )
    p_sync.add_argument(
        "-c",
        "--country",
        default="gb",
        help="Comma-separated country code(s) to extract (default: 'gb').",
    )
    p_sync.add_argument(
        "--all-new",
        action="store_true",
        help="Extract all missing global OTAs per device instead of only the latest build.",
    )
    p_sync.add_argument(
        "--include-carrier-forks",
        action="store_true",
        help="Include regional/carrier-specific OTA forks (Verizon, CA carriers, JP, etc.).",
    )
    p_sync.add_argument(
        "--build-filter",
        help="Only consider OTA builds whose build ID contains this substring.",
    )
    p_sync.add_argument(
        "--dry-run",
        action="store_true",
        help="List OTAs that would be synced without downloading any partition blocks.",
    )
    p_sync.add_argument(
        "--compile",
        action="store_true",
        help="Recompile docs/carrier_data.pb after extraction finishes.",
    )
    p_sync.add_argument("-o", "--output", default="extracted", help="Output base directory. Default is 'extracted'.")
    p_sync.set_defaults(func=handle_sync_otas)

    # Subcommand: extract-all
    p_all = subparsers.add_parser(
        "extract-all",
        help="Extract CarrierSettings, modem configs/MCF manifest, and UE capabilities sequentially.",
    )
    p_all.add_argument(
        "-i",
        "--image",
        help="Path or HTTPS URL to a factory ZIP or full OTA ZIP. If omitted, scans current directory.",
    )
    p_all.add_argument(
        "-c",
        "--country",
        default="gb",
        help="Comma-separated country code(s) of carriers to extract (e.g. 'gb', 'us,de'). Default is 'gb'.",
    )
    p_all.add_argument("-o", "--output", default="extracted", help="Output base directory. Default is 'extracted'.")
    p_all.set_defaults(func=handle_extract_all)

    # Subcommand: extract-carrier-settings
    p_cs = subparsers.add_parser(
        "extract-carrier-settings",
        help="Extract framework carrier settings (.pb + .toml) from product partition.",
    )
    p_cs.add_argument("-i", "--image", help="Path or HTTPS URL to factory ZIP or OTA ZIP.")
    p_cs.add_argument("-c", "--country", default="gb", help="Comma-separated country code(s). Default is 'gb'.")
    p_cs.add_argument("-o", "--output", default="extracted", help="Output base directory.")
    p_cs.set_defaults(func=handle_extract_carrier_settings)

    # Subcommand: extract-cfg-db
    p_db = subparsers.add_parser(
        "extract-cfg-db",
        help="Extract Shannon cfg.db or MediaTek mdota manifest from vendor partition.",
    )
    p_db.add_argument("-i", "--image", help="Path or HTTPS URL to factory ZIP or OTA ZIP.")
    p_db.add_argument("-o", "--output", default="extracted", help="Output base directory.")
    p_db.set_defaults(func=handle_extract_cfg_db)

    # Subcommand: extract-uecaps
    p_ue = subparsers.add_parser(
        "extract-uecaps",
        help="Extract Shannon UE radio capabilities or MediaTek MCF manifest from vendor partition.",
    )
    p_ue.add_argument("-i", "--image", help="Path or HTTPS URL to factory ZIP or OTA ZIP.")
    p_ue.add_argument("-c", "--country", default="gb", help="Comma-separated country code(s). Default is 'gb'.")
    p_ue.add_argument(
        "-f",
        "--format",
        choices=["markdown", "toml", "text", "none"],
        default="markdown",
        help="Decoded text format. Default is 'markdown'.",
    )
    p_ue.add_argument("--no-bin", action="store_true", help="Disable exporting raw binarypb/bin capability files.")
    p_ue.add_argument("-o", "--output", default="extracted", help="Output base directory.")
    p_ue.set_defaults(func=handle_extract_uecaps)

    # Subcommand: compile
    p_comp = subparsers.add_parser(
        "compile",
        help="Compile extracted configs into the static web site showcase (docs/).",
    )
    p_comp.set_defaults(func=handle_compile)

    # Subcommand: diff
    p_diff = subparsers.add_parser(
        "diff",
        help="Compare carrier settings and radio capabilities between Android builds.",
    )
    p_diff.add_argument("--build-a", help="Baseline build directory name (e.g. android_17_2026_08_cp2a.260805.005).")
    p_diff.add_argument("--build-b", help="Target build directory name (e.g. android_17_2026_12_cp4a.261205.008.b3).")
    p_diff.add_argument("--device", help="Device codename or directory name (e.g. blazer, grizzly).")
    p_diff.add_argument("--carrier", help="Optional carrier filename filter (e.g. ee_gb, o2postpaid).")
    p_diff.add_argument(
        "--format",
        choices=["text", "markdown", "json"],
        default="text",
        help="Output format (default: text).",
    )
    p_diff.set_defaults(func=handle_diff)

    # Subcommand: diff-cfg
    p_diff_cfg = subparsers.add_parser(
        "diff-cfg",
        help="Compare Shannon policy database files (cfg.db) across device variants.",
    )
    p_diff_cfg.add_argument("db1", help="Path to the first cfg.db database.")
    p_diff_cfg.add_argument("db2", help="Path to the second cfg.db database.")
    p_diff_cfg.set_defaults(func=handle_diff_cfg)

    # Subcommand: serve
    p_serve = subparsers.add_parser(
        "serve",
        help="Serve the compiled static web dashboard (docs/) over HTTP for local preview.",
    )
    p_serve.set_defaults(func=serve)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
