"""Common utilities and mappings for Google Pixel device codenames, modems, and image parsing."""

import os
import re
import zipfile
from typing import Any

# Explicit modem architecture families used to prevent cross-platform profile leakage.
MODEM_MEDIATEK_M90 = "mediatek_m90"
MODEM_EXYNOS_5400 = "exynos_5400"
MODEM_EXYNOS_5300 = "exynos_5300"
MODEM_EXYNOS_5123 = "exynos_5123"
MODEM_UNKNOWN = "unknown"

# Mapping of Pixel codenames to friendly names.
CODENAMES: dict[str, str] = {
    "grizzly": "Pixel 11 Pro",
    "cubs": "Pixel 11",
    "yogi": "Pixel 11 Pro Fold",
    "kodiak": "Pixel 11 Pro XL",
    "blazer": "Pixel 10 Pro",
    "stallion": "Pixel 10a",
    "frankel": "Pixel 10",
    "mustang": "Pixel 10 Pro XL",
    "rango": "Pixel 10 Pro Fold",
    "tegu": "Pixel 9a",
    "tokay": "Pixel 9",
    "caiman": "Pixel 9 Pro",
    "komodo": "Pixel 9 Pro XL",
    "comet": "Pixel 9 Pro Fold",
    "husky": "Pixel 8 Pro",
    "shiba": "Pixel 8",
    "akita": "Pixel 8a",
    "felix": "Pixel Fold",
    "tangorpro": "Pixel Tablet",
    "lynx": "Pixel 7a",
    "cheetah": "Pixel 7 Pro",
    "panther": "Pixel 7",
    "bluejay": "Pixel 6a",
    "raven": "Pixel 6 Pro",
    "oriole": "Pixel 6",
    "redfin": "Pixel 5",
}

# Mapping of Pixel codenames to their physical baseband modem family.
CODENAME_MODEM_FAMILY: dict[str, str] = {
    # Pixel 11 series (MediaTek M90 / a900a-MP)
    "grizzly": MODEM_MEDIATEK_M90,
    "cubs": MODEM_MEDIATEK_M90,
    "yogi": MODEM_MEDIATEK_M90,
    "kodiak": MODEM_MEDIATEK_M90,
    # Pixel 10 series & Pixel 9 flagship series (Exynos 5400)
    "blazer": MODEM_EXYNOS_5400,
    "mustang": MODEM_EXYNOS_5400,
    "frankel": MODEM_EXYNOS_5400,
    "rango": MODEM_EXYNOS_5400,
    "stallion": MODEM_EXYNOS_5400,
    "caiman": MODEM_EXYNOS_5400,
    "komodo": MODEM_EXYNOS_5400,
    "tokay": MODEM_EXYNOS_5400,
    "comet": MODEM_EXYNOS_5400,
    # Pixel 9a, Pixel 8 series, Pixel 7 series, Fold, Tablet (Exynos 5300)
    "tegu": MODEM_EXYNOS_5300,
    "husky": MODEM_EXYNOS_5300,
    "shiba": MODEM_EXYNOS_5300,
    "akita": MODEM_EXYNOS_5300,
    "cheetah": MODEM_EXYNOS_5300,
    "panther": MODEM_EXYNOS_5300,
    "lynx": MODEM_EXYNOS_5300,
    "felix": MODEM_EXYNOS_5300,
    "tangorpro": MODEM_EXYNOS_5300,
    # Pixel 6 series (Exynos 5123)
    "oriole": MODEM_EXYNOS_5123,
    "raven": MODEM_EXYNOS_5123,
    "bluejay": MODEM_EXYNOS_5123,
}

# Human-friendly labels for each modem family.
MODEM_FAMILY_LABELS: dict[str, str] = {
    MODEM_MEDIATEK_M90: "MediaTek M90 (a900a-MP)",
    MODEM_EXYNOS_5400: "Samsung Exynos 5400",
    MODEM_EXYNOS_5300: "Samsung Exynos 5300",
    MODEM_EXYNOS_5123: "Samsung Exynos 5123",
    MODEM_UNKNOWN: "Unknown Modem",
}

# Default devices targeted by automated OTA synchronization.
DEFAULT_SYNC_DEVICES: list[str] = [
    "grizzly",
    "cubs",
    "yogi",
    "kodiak",
    "blazer",
    "mustang",
    "frankel",
    "rango",
    "stallion",
    "caiman",
    "komodo",
    "tokay",
    "comet",
    "tegu",
    "husky",
    "shiba",
    "akita",
]

MONTHS: dict[str, str] = {
    "01": "january",
    "02": "february",
    "03": "march",
    "04": "april",
    "05": "may",
    "06": "june",
    "07": "july",
    "08": "august",
    "09": "september",
    "10": "october",
    "11": "november",
    "12": "december",
}

MONTH_ABBR_TO_NUM: dict[str, str] = {
    "jan": "01",
    "feb": "02",
    "mar": "03",
    "apr": "04",
    "may": "05",
    "jun": "06",
    "jul": "07",
    "aug": "08",
    "sep": "09",
    "oct": "10",
    "nov": "11",
    "dec": "12",
}


def get_modem_family(codename: str) -> str:
    """Returns the baseband modem family identifier for a Pixel codename.

    Args:
        codename: The internal device codename (e.g. "grizzly" or "blazer").

    Returns:
        A modem family constant (e.g. ``MODEM_MEDIATEK_M90``), or ``MODEM_UNKNOWN``.
    """
    return CODENAME_MODEM_FAMILY.get(codename.lower(), MODEM_UNKNOWN)


def get_devices_for_modem_family(modem_family: str) -> list[str]:
    """Returns all registered Pixel codenames belonging to a modem family.

    Args:
        modem_family: The modem family identifier (e.g. ``MODEM_EXYNOS_5400``).

    Returns:
        A list of matching device codenames.
    """
    return [cn for cn, fam in CODENAME_MODEM_FAMILY.items() if fam == modem_family]


def parse_android_version(build_id: str | None) -> str:
    """Deduces the major Android OS version from the build ID prefix letter and branch codes.

    Args:
        build_id: The Android build ID string (e.g. "CP4A.261205.008.B2").

    Returns:
        The deduced major version string (e.g. "17", "16", "15", "14"), or "unknown".
    """
    if not build_id:
        return "unknown"
    build_upper = build_id.upper()

    # Android 17 branches: CP2A/CP3A/CP4A and CD1A+ launch branches.
    # Android 16 branches: CP1A, BP*, B*.
    if build_upper.startswith(("CP2", "CP3", "CP4", "CD", "D")):
        return "17"
    elif build_upper.startswith(("CP1", "BP", "B")):
        return "16"
    elif build_upper.startswith(("AP", "A", "V")):
        return "15"
    elif build_upper.startswith(("UP", "U")):
        return "14"
    elif build_upper.startswith(("TP", "T")):
        return "13"
    elif build_upper.startswith(("SP", "S")):
        return "12"

    first_char = build_upper[0]
    if first_char == "C":
        return "17"
    elif first_char == "B":
        return "16"
    elif first_char in ("A", "V"):
        return "15"
    elif first_char == "U":
        return "14"
    elif first_char == "T":
        return "13"
    elif first_char == "S":
        return "12"
    return "unknown"


def parse_image_name(
    filename_or_url: str,
    *,
    android_version_hint: str | None = None,
    release_month_hint: str | None = None,
) -> dict[str, Any]:
    """Extracts device codename, build ID, modem family, and directory metadata from an image path or URL.

    Supports both factory image ZIPs (``*-factory-*.zip``) and full OTA ZIPs
    (``*-ota-*.zip``), whether local file paths or remote HTTPS URLs.

    Args:
        filename_or_url: Local path or remote URL to a Pixel factory or OTA ZIP.
        android_version_hint: Optional major Android version string from the OTA catalog
            (e.g. ``"17"``). Overrides prefix heuristics when provided.
        release_month_hint: Optional ``YYYY_MM`` release date string from the OTA catalog
            (e.g. ``"2026_12"``). Overrides build-ID date extraction when provided.

    Returns:
        A dictionary containing parsed metadata attributes:
            ``codename``, ``build_id``, ``device``, ``android_version``,
            ``modem_family``, ``dir_name``, ``device_dir``, ``image_type``.
    """
    basename = os.path.basename(filename_or_url.split("?", 1)[0])
    match = re.match(r"^([a-z0-9_]+)-(factory|ota)-([a-z0-9\.]+)-[a-f0-9]+\.zip$", basename)
    if match:
        codename = match.group(1)
        image_type = match.group(2)
        build_id = match.group(3)
    else:
        # Handle the standard Google naming: <codename>-<build_id>-factory-<hash>.zip
        # or <codename>-ota-<build_id>-<hash>.zip.
        match = re.match(r"^([a-z0-9_]+)-([a-z0-9\.]+)-(factory|ota)-[a-f0-9]+\.zip$", basename)
        if not match:
            clean_name = re.sub(r"[\.\s\-]", "_", os.path.splitext(basename)[0]).lower()
            return {
                "codename": clean_name,
                "build_id": None,
                "device": clean_name,
                "android_version": android_version_hint or "unknown",
                "modem_family": MODEM_UNKNOWN,
                "dir_name": f"extracted_{clean_name}",
                "device_dir": f"{clean_name}_{clean_name}",
                "image_type": "unknown",
            }
        codename = match.group(1)
        build_id = match.group(2)
        image_type = match.group(3)

    # Parse YYYY_MM from explicit hint or the build ID's YYMMDD token.
    if release_month_hint and re.match(r"^\d{4}_\d{2}$", release_month_hint):
        month_year_str = release_month_hint
    else:
        date_match = re.search(r"\.(\d{6})\.", build_id)
        month_year_str = "unknown_date"
        if date_match:
            date_code = date_match.group(1)
            year = "20" + date_code[0:2]
            month_code = date_code[2:4]
            # Only the Pixel 11 August 2026 launch branch (cd1a.260714.*) shipped in Aug 2026.
            if build_id.lower().startswith("cd1a.260714"):
                month_code = "08"
            month_year_str = f"{year}_{month_code}"

    device_friendly = CODENAMES.get(codename, codename)
    android_ver = android_version_hint or parse_android_version(build_id)
    dir_name = f"android_{android_ver}_{month_year_str}_{build_id}"
    device_clean = device_friendly.lower().replace(" ", "_")
    device_dir = f"{device_clean}_{codename}"

    return {
        "codename": codename,
        "build_id": build_id,
        "device": device_friendly,
        "android_version": android_ver,
        "modem_family": get_modem_family(codename),
        "dir_name": dir_name,
        "device_dir": device_dir,
        "image_type": image_type,
    }


def parse_factory_zip_name(filename: str) -> dict[str, Any]:
    """Backwards-compatible alias for :func:`parse_image_name`.

    Args:
        filename: The absolute or relative file path to a factory or OTA image zip.

    Returns:
        A dictionary containing parsed metadata attributes.
    """
    return parse_image_name(filename)


def get_friendly_build_name(build_id_dir: str) -> str:
    """Generates a highly polished, human-friendly title for the Android build folder name.

    Example: "android_17_2026_07_cp2a.260705.006" -> "Android 17 - July 2026 (CP2A.260705.006)"

    Args:
        build_id_dir: The directory name of the build (e.g., "android_17_2026_07_cp2a.260705.006").

    Returns:
        The formatted friendly build title string.
    """
    parts = build_id_dir.split("_")
    if len(parts) >= 5:
        ver = parts[1]
        year = parts[2]
        month_code = parts[3]
        build_id = "_".join(parts[4:])

        month_names = {
            "01": "January", "02": "February", "03": "March", "04": "April",
            "05": "May", "06": "June", "07": "July", "08": "August",
            "09": "September", "10": "October", "11": "November", "12": "December"
        }
        month_name = month_names.get(month_code, "Unknown")
        return f"Android {ver} - {month_name} {year} ({build_id.upper()})"

    # Fallback to older naming format: "android_17_july_2026_cp2a.260705.006"
    # -> "Android 17 - July 2026 (cp2a.260705.006)"
    if build_id_dir.startswith("android_"):
        temp = build_id_dir.replace("android_", "Android ")
        # Try to split by month/year strings
        temp_parts = temp.split("_")
        if len(temp_parts) >= 5:
            ver = temp_parts[1]
            month = temp_parts[2].title()
            year = temp_parts[3]
            build_id = "_".join(temp_parts[4:])
            return f"Android {ver} - {month} {year} ({build_id.upper()})"

    return build_id_dir.replace("android_", "Android ").replace("_", " ").title()


def extract_partition_img(fz: str, codename: str, partition_name: str, temp_img_path: str) -> bool:
    """Extracts a target partition image file (e.g.

    product.img, vendor.img) from the nested structures of a factory ZIP.

    Args:
        fz: Absolute path to the outer factory image ZIP.
        codename: The target device codename (e.g. "blazer").
        partition_name: The partition image filename to extract (e.g. "product.img").
        temp_img_path: Output target path for the extracted partition image file.

    Returns:
        True if extraction was successful, False otherwise.
    """
    inner_zip_name = None
    try:
        with zipfile.ZipFile(fz) as outer:
            namelist = outer.namelist()
            for name in namelist:
                if name.endswith(".zip") and f"image-{codename}" in name:
                    inner_zip_name = name
                    break
            # Fallback if the codename matching doesn't find it directly
            if not inner_zip_name:
                for name in namelist:
                    if name.endswith(".zip") and "image-" in name:
                        inner_zip_name = name
                        break
    except zipfile.BadZipFile:
        print(f"Error: '{fz}' is not a valid zip file or is corrupted.")
        return False

    if not inner_zip_name:
        print(f"Error: Could not find inner image ZIP in {fz}.")
        return False

    print(f"Extracting {partition_name} from {inner_zip_name}...")
    try:
        with zipfile.ZipFile(fz) as outer:
            with outer.open(inner_zip_name) as inner_file:
                with zipfile.ZipFile(inner_file) as inner_zip:
                    if partition_name not in inner_zip.namelist():
                        print(f"Error: {partition_name} not found inside the inner image ZIP.")
                        return False
                    with inner_zip.open(partition_name) as source, open(temp_img_path, "wb") as target:
                        while True:
                            chunk = source.read(4 * 1024 * 1024)
                            if not chunk:
                                break
                            target.write(chunk)
        print(f"Extracted {partition_name} successfully.")
        return True
    except Exception as e:
        print(f"Error during {partition_name} extraction: {e}")
        if os.path.exists(temp_img_path):
            os.remove(temp_img_path)
        return False


def get_device_sort_rank(codename: str) -> int:
    """Returns a sorting rank for a Pixel device codename based on release generation.

    Args:
        codename: The internal device codename (e.g. "blazer").

    Returns:
        An integer rank value (larger values represent newer generations).
    """
    cn = codename.lower()
    if cn in ("grizzly", "cubs", "yogi", "kodiak"):
        return 11
    elif cn in ("blazer", "stallion", "frankel", "mustang", "rango"):
        return 10
    elif cn in ("tokay", "caiman", "komodo", "comet", "tegu"):
        return 9
    elif cn in ("husky", "shiba", "akita"):
        return 8
    elif cn in ("cheetah", "panther", "lynx", "felix", "tangorpro"):
        return 7
    elif cn in ("oriole", "raven", "bluejay"):
        return 6
    elif cn in ("redfin",):
        return 5
    return 0

