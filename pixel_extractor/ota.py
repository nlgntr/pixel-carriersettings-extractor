"""OTA catalog scraper and surgical HTTP-Range / local payload.bin partition reader.

Streams individual files (CarrierSettings, uecapconfig, cfg.db, mdota) directly from
Google Pixel full OTA ZIP archives (local or remote HTTPS URLs) without downloading
multi-gigabyte images. Supports both ext4 (Pixel 6–10) and uncompressed EROFS
(Pixel 11+) partitions, with an optional ``fsck.erofs`` fallback for compressed EROFS.
"""

from __future__ import annotations

import bisect
import bz2
import io
import lzma
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Protocol

from .common import MONTH_ABBR_TO_NUM, parse_image_name

OTA_INDEX_URL = "https://developers.google.com/android/ota"
OTA_TOS_COOKIE = "devsite_wall_acks=nexus-ota-tos"
USER_AGENT = "Mozilla/5.0 (compatible; pixel-carriersettings-extractor/2.0)"

# AOSP update_metadata.proto InstallOperation types
OP_REPLACE = 0
OP_REPLACE_BZ = 1
OP_ZERO = 6
OP_REPLACE_XZ = 8
OP_REPLACE_ZSTD = 14

# EROFS constants
EROFS_SUPER_OFFSET = 1024
EROFS_MAGIC = 0xE0F5E1E2
EROFS_LAYOUT_FLAT_PLAIN = 0
EROFS_LAYOUT_FLAT_INLINE = 2
EROFS_LAYOUT_CHUNK_BASED = 4
EROFS_CHUNK_FORMAT_INDEXES = 0x0020
EROFS_NULL_ADDR = 0xFFFFFFFF

# ext4 constants
EXT4_SUPER_MAGIC = 0xEF53

# Carrier/regional fork keywords in Google OTA table labels.
CARRIER_FORK_TOKENS = (
    "verizon",
    "vzw",
    "t-mobile",
    "tmo",
    "at&t",
    "att",
    "sprint",
    "rogers",
    "telus",
    "bell",
    "freedom",
    "videotron",
    "ca carriers",
    "jp",
    "docomo",
    "kddi",
    "softbank",
    "sb",
    "rakuten",
    "au",
    "tw",
    "telstra",
    "optus",
    "fi",
    "google fi",
    "orange",
    "swisscom",
    "na carriers",
    "us carriers",
    "emea",
)


@dataclass(frozen=True)
class OtaEntry:
    """Represents a single full OTA entry listed on developers.google.com/android/ota."""

    codename: str
    version_label: str
    android_version: str
    build_id: str
    release_month: str | None
    carrier_tag: str
    url: str
    sha256: str

    @property
    def is_global_build(self) -> bool:
        """Returns True when the OTA entry is a global/unlocked build (not a carrier fork)."""
        tag = self.carrier_tag.strip().lower()
        if not tag:
            return True
        if tag in ("global", "row", "all carriers", "uk", "eu", "gb"):
            return True
        return not any(tok in tag for tok in CARRIER_FORK_TOKENS)

    @property
    def dir_name(self) -> str:
        """Returns the normalized extracted/<dir_name> directory name for this build."""
        meta = parse_image_name(
            self.url,
            android_version_hint=self.android_version,
            release_month_hint=self.release_month,
        )
        return meta["dir_name"]

    @property
    def device_dir(self) -> str:
        """Returns the normalized device subdirectory name for this OTA entry."""
        meta = parse_image_name(
            self.url,
            android_version_hint=self.android_version,
            release_month_hint=self.release_month,
        )
        return meta["device_dir"]

    def sort_key(self) -> tuple[int, str, str]:
        """Returns a chronological sort key (major Android version, YYYY_MM, build_id)."""
        try:
            ver_num = int(self.android_version.split(".")[0])
        except ValueError:
            ver_num = 0
        return (ver_num, self.release_month or "0000_00", self.build_id.lower())


def _parse_version_label(label: str) -> tuple[str, str, str | None, str]:
    """Parses an OTA table cell label like '17.0.0 (CP4A.261205.008.B2, Dec 2026, CA carriers)'.

    Args:
        label: Plain text extracted from the first column of the OTA table row.

    Returns:
        A tuple ``(android_major, build_id, release_month_yyyy_mm, carrier_tag)``.
    """
    cleaned = re.sub(r"\s+", " ", label).strip()
    m = re.match(r"^(\d+)(?:\.\d+)*\s*\(([^)]+)\)", cleaned)
    if not m:
        return ("unknown", "", None, "")

    android_major = m.group(1)
    inner_parts = [p.strip() for p in m.group(2).split(",")]
    build_id = inner_parts[0].lower() if inner_parts else ""
    release_month: str | None = None
    carrier_parts: list[str] = []

    for part in inner_parts[1:]:
        dm = re.match(r"^([A-Za-z]{3,9})\s+(\d{4})$", part)
        if dm and release_month is None:
            abbr = dm.group(1)[:3].lower()
            month_num = MONTH_ABBR_TO_NUM.get(abbr)
            if month_num:
                release_month = f"{dm.group(2)}_{month_num}"
                continue
        carrier_parts.append(part)

    return (android_major, build_id, release_month, ", ".join(carrier_parts))


def parse_ota_catalog_html(html_text: str) -> list[OtaEntry]:
    """Parses the HTML of developers.google.com/android/ota into structured OtaEntry records.

    Args:
        html_text: Raw HTML returned by the Google Pixel OTA downloads page.

    Returns:
        A list of parsed :class:`OtaEntry` objects in table order.
    """
    entries: list[OtaEntry] = []
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.DOTALL | re.IGNORECASE)
    for row in rows:
        href_match = re.search(
            r'href="(https://dl\.google\.com/dl/android/aosp/([a-z0-9_]+)-ota-([a-z0-9.\-]+)-[a-f0-9]+\.zip)"',
            row,
            re.IGNORECASE,
        )
        if not href_match:
            continue
        url = href_match.group(1)
        codename = href_match.group(2).lower()
        url_build_id = href_match.group(3).lower()

        tds = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", td)).strip()
            for td in re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL | re.IGNORECASE)
        ]
        version_label = tds[0] if tds else ""
        sha256 = tds[2].lower() if len(tds) > 2 else ""

        android_major, label_build_id, release_month, carrier_tag = _parse_version_label(version_label)
        build_id = label_build_id or url_build_id
        if android_major == "unknown":
            android_major = parse_image_name(url)["android_version"]
        if release_month is None:
            meta = parse_image_name(url, android_version_hint=android_major)
            m_date = re.search(r"android_[^_]+_(\d{4}_\d{2})_", meta["dir_name"])
            if m_date:
                release_month = m_date.group(1)

        entries.append(
            OtaEntry(
                codename=codename,
                version_label=version_label,
                android_version=android_major,
                build_id=build_id,
                release_month=release_month,
                carrier_tag=carrier_tag,
                url=url,
                sha256=sha256,
            )
        )
    return entries


def fetch_ota_catalog(
    url: str = OTA_INDEX_URL,
    *,
    timeout: int = 30,
    retries: int = 3,
) -> list[OtaEntry]:
    """Fetches and parses the live Pixel full OTA catalog from Google Developers.

    Args:
        url: Catalog URL (defaults to ``https://developers.google.com/android/ota``).
        timeout: Socket timeout per HTTP request in seconds.
        retries: Number of attempts on transient network failures.

    Returns:
        List of all discovered :class:`OtaEntry` objects.

    Raises:
        RuntimeError: If the catalog cannot be fetched or contains no OTA links.
    """
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "Cookie": OTA_TOS_COOKIE,
                    "User-Agent": USER_AGENT,
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                html_text = resp.read().decode("utf-8", errors="replace")
            entries = parse_ota_catalog_html(html_text)
            if not entries:
                raise RuntimeError("OTA catalog page returned zero downloadable OTA entries.")
            return entries
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.5 ** attempt)
    raise RuntimeError(f"Failed to fetch OTA catalog from {url}: {last_err}") from last_err


def _existing_build_device_pairs(extracted_dir: str) -> set[tuple[str, str]]:
    """Scans extracted/ for already-present ``(build_id_lower, codename_lower)`` pairs."""
    present: set[tuple[str, str]] = set()
    if not os.path.isdir(extracted_dir):
        return present
    for entry in os.listdir(extracted_dir):
        if not entry.startswith("android_"):
            continue
        build_path = os.path.join(extracted_dir, entry)
        if not os.path.isdir(build_path):
            continue
        parts = entry.split("_")
        build_id = "_".join(parts[4:]).lower() if len(parts) >= 5 else entry.lower()
        cs_dir = os.path.join(build_path, "carrier_settings")
        if os.path.isdir(cs_dir):
            for dev_dir in os.listdir(cs_dir):
                if os.path.isdir(os.path.join(cs_dir, dev_dir)):
                    codename = dev_dir.split("_")[-1].lower()
                    toml_dir = os.path.join(cs_dir, dev_dir, "toml")
                    if os.path.isdir(toml_dir) and any(f.endswith(".toml") for f in os.listdir(toml_dir)):
                        present.add((build_id, codename))
    return present


def select_missing_otas(
    catalog: list[OtaEntry],
    extracted_dir: str = "extracted",
    *,
    devices: list[str] | None = None,
    latest_only: bool = True,
    include_carrier_forks: bool = False,
    build_filter: str | None = None,
) -> list[OtaEntry]:
    """Selects OTA entries that have not yet been extracted into ``extracted_dir``.

    Args:
        catalog: Full list of OTA entries returned by :func:`fetch_ota_catalog`.
        extracted_dir: Root directory containing extracted build folders.
        devices: Optional allowlist of device codenames.
        latest_only: If True, keep only the newest matching OTA per device.
        include_carrier_forks: If False, exclude carrier/region-specific builds.
        build_filter: Optional case-insensitive substring required in ``build_id``.

    Returns:
        A sorted list of :class:`OtaEntry` objects to extract.
    """
    allowed = {d.strip().lower() for d in devices if d.strip()} if devices else None
    needle = build_filter.strip().lower() if build_filter else None
    present = _existing_build_device_pairs(extracted_dir)

    candidates_by_device: dict[str, list[OtaEntry]] = {}
    for entry in catalog:
        if allowed is not None and entry.codename not in allowed:
            continue
        if not include_carrier_forks and not entry.is_global_build:
            continue
        if needle and needle not in entry.build_id.lower():
            continue
        candidates_by_device.setdefault(entry.codename, []).append(entry)

    selected: list[OtaEntry] = []
    for codename in sorted(candidates_by_device.keys()):
        dev_entries = sorted(candidates_by_device[codename], key=lambda e: e.sort_key())
        if latest_only:
            dev_entries = [dev_entries[-1]]
        for entry in dev_entries:
            if (entry.build_id.lower(), entry.codename) not in present:
                selected.append(entry)
    return selected


# ==============================================================================
# PROTOBUF MINIMAL READER (SELF-CONTAINED FOR CrAU MANIFEST PARSING)
# ==============================================================================


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Reads a single protobuf base-128 varint starting at ``pos``."""
    val = 0
    shift = 0
    length = len(data)
    while pos < length:
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated varint in protobuf buffer")


def _iter_pb_fields(data: bytes) -> list[tuple[int, int, Any]]:
    """Parses top-level protobuf fields as ``(field_num, wire_type, value)`` tuples."""
    pos = 0
    end = len(data)
    fields: list[tuple[int, int, Any]] = []
    while pos < end:
        tag, pos = _read_varint(data, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _read_varint(data, pos)
            fields.append((field_num, wire_type, val))
        elif wire_type == 2:
            length, pos = _read_varint(data, pos)
            if pos + length > end:
                break
            fields.append((field_num, wire_type, data[pos : pos + length]))
            pos += length
        elif wire_type == 1:
            if pos + 8 > end:
                break
            fields.append((field_num, wire_type, struct.unpack("<Q", data[pos : pos + 8])[0]))
            pos += 8
        elif wire_type == 5:
            if pos + 4 > end:
                break
            fields.append((field_num, wire_type, struct.unpack("<I", data[pos : pos + 4])[0]))
            pos += 4
        else:
            break
    return fields


# ==============================================================================
# UNIFIED RANGE SOURCE (HTTP/HTTPS & LOCAL FILES)
# ==============================================================================


class RangeSource(Protocol):
    """Protocol for random-access byte sources."""

    bytes_downloaded: int

    def total_size(self) -> int:
        """Returns the total byte size of the underlying archive."""
        ...

    def read_range(self, start: int, length: int) -> bytes:
        """Reads exactly ``length`` bytes starting at ``start``."""
        ...


class HttpRangeSource:
    """Random-access HTTP/HTTPS byte source using RFC 7233 Range requests."""

    def __init__(self, url: str, *, timeout: int = 30, retries: int = 4) -> None:
        """Initializes an HTTP Range reader for ``url``."""
        self.url = url
        self.timeout = timeout
        self.retries = retries
        self.bytes_downloaded = 0
        self._size: int | None = None

    def total_size(self) -> int:
        """Queries and caches ``Content-Length`` via HTTP HEAD (with Range fallback)."""
        if self._size is not None:
            return self._size
        last_err: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                req = urllib.request.Request(
                    self.url,
                    method="HEAD",
                    headers={"User-Agent": USER_AGENT},
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    cl = resp.headers.get("Content-Length")
                    if cl is None:
                        raise RuntimeError(f"Server did not return Content-Length for {self.url}")
                    self._size = int(cl)
                    return self._size
            except Exception as exc:
                last_err = exc
                if attempt < self.retries:
                    time.sleep(1.5 ** attempt)
        raise RuntimeError(f"Failed HEAD request for {self.url}: {last_err}") from last_err

    def read_range(self, start: int, length: int) -> bytes:
        """Downloads ``[start, start + length)`` using HTTP Range with exponential backoff."""
        if length <= 0:
            return b""
        end = start + length - 1
        last_err: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                req = urllib.request.Request(
                    self.url,
                    headers={
                        "Range": f"bytes={start}-{end}",
                        "User-Agent": USER_AGENT,
                    },
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    status = getattr(resp, "status", resp.getcode())
                    if status not in (200, 206):
                        raise RuntimeError(f"Unexpected HTTP status {status} for range {start}-{end}")
                    data = resp.read()
                    if status == 200 and len(data) > length:
                        data = data[start : start + length]
                    self.bytes_downloaded += len(data)
                    return data
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    time.sleep(2.0 ** attempt)
                    continue
                raise
            except Exception as exc:
                last_err = exc
                if attempt < self.retries:
                    time.sleep(1.5 ** attempt)
                    continue
                raise
        raise RuntimeError(f"Failed range read {start}-{end} from {self.url}: {last_err}") from last_err


class FileRangeSource:
    """Random-access byte source backed by a local file."""

    def __init__(self, path: str) -> None:
        """Opens a local file for random-access reads."""
        self.path = path
        self._size = os.path.getsize(path)
        self.bytes_downloaded = 0

    def total_size(self) -> int:
        """Returns the file size in bytes."""
        return self._size

    def read_range(self, start: int, length: int) -> bytes:
        """Reads ``length`` bytes starting at ``start``."""
        if length <= 0:
            return b""
        with open(self.path, "rb") as f:
            f.seek(start)
            data = f.read(length)
        self.bytes_downloaded += len(data)
        return data


@dataclass(frozen=True)
class ZipEntryInfo:
    """Metadata for a single entry located inside a remote or local ZIP archive."""

    name: str
    method: int
    compressed_size: int
    uncompressed_size: int
    local_header_offset: int


def parse_zip_directory(source: RangeSource) -> dict[str, ZipEntryInfo]:
    """Reads the ZIP / ZIP64 central directory from any :class:`RangeSource`.

    Args:
        source: Byte-range source pointing to a ZIP archive.

    Returns:
        Mapping of entry filename to :class:`ZipEntryInfo`.
    """
    total = source.total_size()
    tail_len = min(total, 65536 + 22)
    tail_start = total - tail_len
    tail = source.read_range(tail_start, tail_len)

    eocd_idx = tail.rfind(b"PK\x05\x06")
    if eocd_idx == -1:
        raise RuntimeError("Could not find ZIP End of Central Directory record.")

    cd_size, cd_off = struct.unpack("<II", tail[eocd_idx + 12 : eocd_idx + 20])
    if cd_size == 0xFFFFFFFF or cd_off == 0xFFFFFFFF:
        z64_loc = tail.rfind(b"PK\x06\x07", 0, eocd_idx)
        if z64_loc == -1:
            raise RuntimeError("ZIP uses 32-bit sentinel without ZIP64 EOCD locator.")
        z64_eocd_off = struct.unpack("<Q", tail[z64_loc + 8 : z64_loc + 16])[0]
        z64_eocd = source.read_range(z64_eocd_off, 56)
        if z64_eocd[:4] != b"PK\x06\x06":
            raise RuntimeError("Invalid ZIP64 EOCD signature.")
        cd_size, cd_off = struct.unpack("<QQ", z64_eocd[40:56])

    cd = source.read_range(cd_off, cd_size)
    entries: dict[str, ZipEntryInfo] = {}
    pos = 0
    while pos + 46 <= len(cd) and cd[pos : pos + 4] == b"PK\x01\x02":
        method = struct.unpack("<H", cd[pos + 10 : pos + 12])[0]
        csize, usize, fn_len, ex_len, cm_len = struct.unpack("<IIHHH", cd[pos + 20 : pos + 34])
        lh_off = struct.unpack("<I", cd[pos + 42 : pos + 46])[0]
        name = cd[pos + 46 : pos + 46 + fn_len].decode("utf-8", errors="replace")
        extra = cd[pos + 46 + fn_len : pos + 46 + fn_len + ex_len]
        if csize == 0xFFFFFFFF or usize == 0xFFFFFFFF or lh_off == 0xFFFFFFFF:
            ep = 0
            while ep + 4 <= len(extra):
                eid, elen = struct.unpack("<HH", extra[ep : ep + 4])
                edata = extra[ep + 4 : ep + 4 + elen]
                if eid == 0x0001:
                    vp = 0
                    if usize == 0xFFFFFFFF and vp + 8 <= len(edata):
                        usize = struct.unpack("<Q", edata[vp : vp + 8])[0]
                        vp += 8
                    if csize == 0xFFFFFFFF and vp + 8 <= len(edata):
                        csize = struct.unpack("<Q", edata[vp : vp + 8])[0]
                        vp += 8
                    if lh_off == 0xFFFFFFFF and vp + 8 <= len(edata):
                        lh_off = struct.unpack("<Q", edata[vp : vp + 8])[0]
                        vp += 8
                ep += 4 + elen
        entries[name] = ZipEntryInfo(
            name=name,
            method=method,
            compressed_size=csize,
            uncompressed_size=usize,
            local_header_offset=lh_off,
        )
        pos += 46 + fn_len + ex_len + cm_len
    return entries


def _payload_data_offset(source: RangeSource, entry: ZipEntryInfo) -> int:
    """Computes the exact byte offset of a ZIP_STORED entry's data."""
    if entry.method != 0:
        raise RuntimeError(f"Expected ZIP_STORED (method 0) for {entry.name}, got method {entry.method}.")
    lh = source.read_range(entry.local_header_offset, 30)
    if lh[:4] != b"PK\x03\x04":
        raise RuntimeError(f"Invalid local file header for {entry.name}.")
    fn_len, ex_len = struct.unpack("<HH", lh[26:30])
    return entry.local_header_offset + 30 + fn_len + ex_len


# ==============================================================================
# CrAU v2 PAYLOAD.BIN RANDOM-ACCESS STREAM
# ==============================================================================


@dataclass(frozen=True)
class _InstallOp:
    """Parsed CrAU InstallOperation covering one or more destination block extents."""

    op_type: int
    data_offset: int
    data_length: int
    extents: tuple[tuple[int, int], ...]  # (start_block, num_blocks)
    total_blocks: int


class PayloadPartitionStream(io.RawIOBase):
    """Seekable, read-only stream over a single partition inside an OTA payload.bin.

    Decompresses CrAU v2 operations lazily over HTTP Range requests with a bounded LRU
    cache so memory stays small while downloading only the blocks needed to traverse
    target directories and files.
    """

    def __init__(
        self,
        source: RangeSource,
        data_base_offset: int,
        block_size: int,
        partition_size: int,
        ops: list[_InstallOp],
        *,
        max_cached_ops: int = 16,
    ) -> None:
        """Initializes a stream over one decoded PartitionUpdate entry."""
        super().__init__()
        self.source = source
        self.data_base_offset = data_base_offset
        self.block_size = block_size
        self.partition_size = partition_size
        self.ops = ops
        self.max_cached_ops = max_cached_ops
        self._pos = 0
        self._cache: OrderedDict[int, bytes] = OrderedDict()

        # Build sorted extent lookup table for O(log N) block -> op resolution.
        index_items: list[tuple[int, int, int, int]] = []  # (start_blk, end_blk, op_idx, blk_offset_in_op)
        for op_idx, op in enumerate(ops):
            blk_in_op = 0
            for start_blk, num_blks in op.extents:
                index_items.append((start_blk, start_blk + num_blks, op_idx, blk_in_op))
                blk_in_op += num_blks
        index_items.sort(key=lambda item: item[0])
        self._ext_starts = [item[0] for item in index_items]
        self._ext_items = index_items

    def readable(self) -> bool:
        """Returns True because the stream supports reading."""
        return True

    def seekable(self) -> bool:
        """Returns True because the stream supports random seeking."""
        return True

    def tell(self) -> int:
        """Returns the current byte cursor offset."""
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        """Moves the read cursor relative to start, current position, or partition end."""
        if whence == io.SEEK_SET:
            self._pos = max(0, offset)
        elif whence == io.SEEK_CUR:
            self._pos = max(0, self._pos + offset)
        elif whence == io.SEEK_END:
            self._pos = max(0, self.partition_size + offset)
        else:
            raise ValueError(f"Unsupported seek whence: {whence}")
        return self._pos

    def readinto(self, b: Any) -> int:
        """Reads bytes into a writable buffer (required by ``io.BufferedReader``)."""
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n

    def _get_op_bytes(self, op_idx: int) -> bytes:
        """Returns decompressed bytes for ``op_idx``, populating the bounded LRU cache."""
        cached = self._cache.get(op_idx)
        if cached is not None:
            self._cache.move_to_end(op_idx)
            return cached

        op = self.ops[op_idx]
        if op.op_type == OP_ZERO:
            raw = bytes(op.total_blocks * self.block_size)
        else:
            blob = self.source.read_range(self.data_base_offset + op.data_offset, op.data_length)
            if op.op_type == OP_REPLACE:
                raw = blob
            elif op.op_type == OP_REPLACE_BZ:
                raw = bz2.decompress(blob)
            elif op.op_type == OP_REPLACE_XZ:
                raw = lzma.decompress(blob)
            elif op.op_type == OP_REPLACE_ZSTD:
                try:
                    import compression.zstd as zstd_mod  # type: ignore[import-not-found]
                except ImportError:
                    try:
                        import zstandard as zstd_mod  # type: ignore[import-not-found]
                    except ImportError as exc:
                        raise RuntimeError(
                            "OTA operation uses ZSTD compression (type 14) which requires "
                            "Python 3.14+ stdlib compression.zstd or the 'zstandard' package."
                        ) from exc
                if hasattr(zstd_mod, "decompress"):
                    raw = zstd_mod.decompress(blob)
                else:
                    raw = zstd_mod.ZstdDecompressor().decompress(blob)
            else:
                raise RuntimeError(f"Unsupported CrAU InstallOperation type: {op.op_type}")

        self._cache[op_idx] = raw
        if len(self._cache) > self.max_cached_ops:
            self._cache.popitem(last=False)
        return raw

    def read(self, size: int = -1) -> bytes:
        """Reads up to ``size`` bytes starting at the current stream position."""
        if self._pos >= self.partition_size:
            return b""
        if size < 0:
            size = self.partition_size - self._pos
        end = min(self.partition_size, self._pos + size)
        out = bytearray()

        while self._pos < end:
            blk = self._pos // self.block_size
            idx = bisect.bisect_right(self._ext_starts, blk) - 1
            if idx >= 0:
                start_blk, end_blk, op_idx, blk_in_op = self._ext_items[idx]
                if start_blk <= blk < end_blk:
                    raw = self._get_op_bytes(op_idx)
                    off_in_op = (blk_in_op + (blk - start_blk)) * self.block_size + (self._pos % self.block_size)
                    avail = min(end - self._pos, (end_blk - blk) * self.block_size - (self._pos % self.block_size))
                    out.extend(raw[off_in_op : off_in_op + avail])
                    self._pos += avail
                    continue

            # Unmapped blocks read as zeros per CrAU specification.
            avail = min(end - self._pos, self.block_size - (self._pos % self.block_size))
            out.extend(bytes(avail))
            self._pos += avail

        return bytes(out)


class OtaArchive:
    """High-level interface to an Android full OTA ZIP (remote URL or local file)."""

    def __init__(self, source: RangeSource) -> None:
        """Parses the ZIP directory and CrAU v2 DeltaArchiveManifest."""
        self.source = source
        self.zip_entries = parse_zip_directory(source)
        if "payload.bin" not in self.zip_entries:
            raise RuntimeError("OTA archive does not contain payload.bin.")

        self.payload_offset = _payload_data_offset(source, self.zip_entries["payload.bin"])
        header = source.read_range(self.payload_offset, 24)
        magic, version, manifest_size, sig_size = struct.unpack(">4sQQL", header)
        if magic != b"CrAU":
            raise RuntimeError(f"Invalid payload.bin magic: {magic!r}")
        if version != 2:
            raise RuntimeError(f"Unsupported payload.bin format version: {version}")

        manifest_bytes = source.read_range(self.payload_offset + 24, manifest_size)
        self.data_base_offset = self.payload_offset + 24 + manifest_size + sig_size
        self.block_size = 4096
        self.partitions: dict[str, tuple[int, list[_InstallOp]]] = {}
        self._parse_manifest(manifest_bytes)

    def _parse_manifest(self, manifest_bytes: bytes) -> None:
        """Decodes block_size and PartitionUpdate entries from DeltaArchiveManifest."""
        for fnum, wtype, val in _iter_pb_fields(manifest_bytes):
            if fnum == 3 and wtype == 0:
                self.block_size = int(val)
            elif fnum == 13 and wtype == 2:
                pname = ""
                part_size = 0
                ops: list[_InstallOp] = []
                for pfnum, pwtype, pval in _iter_pb_fields(val):
                    if pfnum == 1 and pwtype == 2:
                        pname = pval.decode("utf-8", errors="replace")
                    elif pfnum == 7 and pwtype == 2:
                        for nfnum, nwtype, nval in _iter_pb_fields(pval):
                            if nfnum == 1 and nwtype == 0:
                                part_size = int(nval)
                    elif pfnum == 8 and pwtype == 2:
                        op_type = 0
                        data_off = 0
                        data_len = 0
                        extents: list[tuple[int, int]] = []
                        for ofnum, owtype, oval in _iter_pb_fields(pval):
                            if ofnum == 1 and owtype == 0:
                                op_type = int(oval)
                            elif ofnum == 2 and owtype == 0:
                                data_off = int(oval)
                            elif ofnum == 3 and owtype == 0:
                                data_len = int(oval)
                            elif ofnum == 6 and owtype == 2:
                                sb = 0
                                nb = 0
                                for efnum, ewtype, eval_ in _iter_pb_fields(oval):
                                    if efnum == 1 and ewtype == 0:
                                        sb = int(eval_)
                                    elif efnum == 2 and ewtype == 0:
                                        nb = int(eval_)
                                extents.append((sb, nb))
                        total_blks = sum(nb for _, nb in extents)
                        ops.append(
                            _InstallOp(
                                op_type=op_type,
                                data_offset=data_off,
                                data_length=data_len,
                                extents=tuple(extents),
                                total_blocks=total_blks,
                            )
                        )
                if pname:
                    self.partitions[pname] = (part_size, ops)

    def read_metadata(self) -> dict[str, str]:
        """Reads and parses ``META-INF/com/android/metadata`` if present in the OTA ZIP."""
        entry = self.zip_entries.get("META-INF/com/android/metadata")
        if not entry or entry.method != 0:
            return {}
        off = _payload_data_offset(self.source, entry)
        text = self.source.read_range(off, entry.uncompressed_size).decode("utf-8", errors="replace")
        meta: dict[str, str] = {}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                meta[k.strip()] = v.strip()
        return meta

    def open_partition_stream(self, name: str) -> PayloadPartitionStream:
        """Opens a seekable random-access stream over partition ``name`` (e.g. ``'product'``)."""
        if name not in self.partitions:
            raise KeyError(f"Partition '{name}' not found in OTA manifest. Available: {sorted(self.partitions)}")
        part_size, ops = self.partitions[name]
        return PayloadPartitionStream(
            source=self.source,
            data_base_offset=self.data_base_offset,
            block_size=self.block_size,
            partition_size=part_size,
            ops=ops,
        )


# ==============================================================================
# UNIFIED READ-ONLY FILESYSTEM INTERFACE (EXT4 & EROFS)
# ==============================================================================


class PartitionFS(Protocol):
    """Minimal read-only filesystem interface shared across ext4 and EROFS readers."""

    fs_type: str

    def exists(self, path: str) -> bool:
        """Returns True if ``path`` exists in the partition."""
        ...

    def listdir(self, path: str) -> list[str]:
        """Lists entry names inside directory ``path`` (excluding ``.`` and ``..``)."""
        ...

    def read_file(self, path: str) -> bytes:
        """Reads the complete byte contents of regular file ``path``."""
        ...

    def close(self) -> None:
        """Releases any underlying resources or temporary files."""
        ...


class Ext4Reader:
    """Read-only adapter around ``ext4.Volume`` backed by any seekable binary stream."""

    fs_type = "ext4"

    def __init__(self, stream: io.BufferedReader | Any) -> None:
        """Mounts an ext4 volume from ``stream``."""
        from ext4 import Volume

        self._stream = stream
        self._vol = Volume(stream)

    def _norm(self, path: str) -> str:
        clean = "/" + path.lstrip("/")
        return clean

    def exists(self, path: str) -> bool:
        """Returns True if ``path`` exists inside the ext4 volume."""
        try:
            self._vol.inode_at(self._norm(path))
            return True
        except Exception:
            return False

    def listdir(self, path: str) -> list[str]:
        """Returns sorted entry names inside ``path``."""
        inode = self._vol.inode_at(self._norm(path))
        names: list[str] = []
        for entry, _ftype in inode.opendir():
            name = getattr(entry, "name_str", None) or getattr(entry, "name", b"").decode("utf-8", errors="ignore")
            if name not in (".", ".."):
                names.append(name)
        return sorted(names)

    def read_file(self, path: str) -> bytes:
        """Reads all bytes from file ``path`` inside the ext4 volume."""
        inode = self._vol.inode_at(self._norm(path))
        return inode.open().read()

    def close(self) -> None:
        """No-op close hook."""
        return None


class ErofsReader:
    """Pure-Python read-only EROFS reader for uncompressed images.

    Supports ``FLAT_PLAIN`` (0), ``FLAT_INLINE`` (2), and ``CHUNK_BASED`` (4) inode
    layouts, which cover modern Android ``product.img`` and ``vendor.img`` partitions
    when ``feature_incompat == 0``.
    """

    fs_type = "erofs"

    def __init__(self, stream: io.RawIOBase | io.BufferedReader) -> None:
        """Reads and validates the EROFS superblock from ``stream``."""
        self._stream = stream
        sb = self._read_at(EROFS_SUPER_OFFSET, 128)
        magic = struct.unpack("<I", sb[0:4])[0]
        if magic != EROFS_MAGIC:
            raise RuntimeError(f"Invalid EROFS magic: {hex(magic)}")
        self.blkszbits = sb[12]
        self.block_size = 1 << self.blkszbits
        self.root_nid = struct.unpack("<H", sb[14:16])[0]
        self.meta_blkaddr = struct.unpack("<I", sb[40:44])[0]
        self.feature_incompat = struct.unpack("<I", sb[64:68])[0]
        self._dir_cache: dict[int, dict[str, tuple[int, int]]] = {}

    def _read_at(self, offset: int, size: int) -> bytes:
        if size <= 0:
            return b""
        self._stream.seek(offset, io.SEEK_SET)
        return self._stream.read(size)

    def _read_inode_data(self, nid: int) -> bytes:
        pos = self.meta_blkaddr * self.block_size + nid * 32
        hdr = self._read_at(pos, 64)
        if len(hdr) < 32:
            raise RuntimeError(f"Truncated EROFS inode header for nid {nid}")
        i_format = struct.unpack("<H", hdr[0:2])[0]
        version = i_format & 1
        datalayout = (i_format >> 1) & 0x07

        if version == 0:
            # Compact 32-byte inode: format(2), xattr_icount(2), mode(2), nlink(2), size(4), reserved(4), u(4)
            _fmt, xattr_icount, _mode, _nlink, size, _reserved, i_u = struct.unpack("<HHHHI4sI", hdr[0:20])
            inode_size = 32
        else:
            # Extended 64-byte inode: format(2), xattr_icount(2), mode(2), reserved(2), size(8), u(4)
            _fmt, xattr_icount, _mode, _reserved, size, i_u = struct.unpack("<HHH2sQI", hdr[0:20])
            inode_size = 64

        if size == 0:
            return b""

        xattr_bytes = (12 + 4 * (xattr_icount - 1)) if xattr_icount > 0 else 0
        data_off = pos + inode_size + xattr_bytes

        if datalayout == EROFS_LAYOUT_FLAT_PLAIN:
            return self._read_at(i_u * self.block_size, size)

        if datalayout == EROFS_LAYOUT_FLAT_INLINE:
            full_blocks = size // self.block_size
            remainder = size % self.block_size
            out = bytearray()
            if full_blocks:
                out.extend(self._read_at(i_u * self.block_size, full_blocks * self.block_size))
            if remainder:
                out.extend(self._read_at(data_off, remainder))
            return bytes(out)

        if datalayout == EROFS_LAYOUT_CHUNK_BASED:
            chunkbits = self.blkszbits + (i_u & 0x1F)
            chunksize = 1 << chunkbits
            nchunks = (size + chunksize - 1) // chunksize
            has_indexes = bool(i_u & EROFS_CHUNK_FORMAT_INDEXES)
            entry_size = 8 if has_indexes else 4
            idx_buf = self._read_at(data_off, nchunks * entry_size)
            out = bytearray()
            for chunk_idx in range(nchunks):
                take = min(chunksize, size - chunk_idx * chunksize)
                addr_off = chunk_idx * entry_size + (4 if has_indexes else 0)
                blkaddr = struct.unpack("<I", idx_buf[addr_off : addr_off + 4])[0]
                if blkaddr == EROFS_NULL_ADDR:
                    out.extend(bytes(take))
                else:
                    out.extend(self._read_at(blkaddr * self.block_size, take))
            return bytes(out)

        raise RuntimeError(
            f"Unsupported EROFS datalayout {datalayout} (feature_incompat={hex(self.feature_incompat)})."
        )

    def _list_dir_nid(self, nid: int) -> dict[str, tuple[int, int]]:
        cached = self._dir_cache.get(nid)
        if cached is not None:
            return cached
        data = self._read_inode_data(nid)
        entries: dict[str, tuple[int, int]] = {}
        off = 0
        while off < len(data):
            blk = data[off : off + self.block_size]
            if len(blk) < 12:
                break
            first_nameoff = struct.unpack("<H", blk[8:10])[0]
            if first_nameoff < 12 or first_nameoff > len(blk):
                break
            ndirents = first_nameoff // 12
            dirents = [struct.unpack("<QHB", blk[i * 12 : i * 12 + 11]) for i in range(ndirents)]
            for i, (d_nid, d_nameoff, d_ftype) in enumerate(dirents):
                end_off = dirents[i + 1][1] if i + 1 < ndirents else len(blk)
                if d_nameoff > len(blk) or end_off > len(blk) or end_off < d_nameoff:
                    continue
                raw_name = blk[d_nameoff:end_off].split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
                if raw_name:
                    entries[raw_name] = (d_nid, d_ftype)
            off += self.block_size
        self._dir_cache[nid] = entries
        return entries

    def _resolve_nid(self, path: str) -> int | None:
        parts = [p for p in path.strip("/").split("/") if p and p != "."]
        nid = self.root_nid
        for part in parts:
            entries = self._list_dir_nid(nid)
            if part not in entries:
                return None
            nid = entries[part][0]
        return nid

    def exists(self, path: str) -> bool:
        """Returns True if ``path`` exists in the EROFS image."""
        return self._resolve_nid(path) is not None

    def listdir(self, path: str) -> list[str]:
        """Returns sorted entry names inside directory ``path``."""
        nid = self._resolve_nid(path)
        if nid is None:
            raise FileNotFoundError(path)
        return sorted(name for name in self._list_dir_nid(nid) if name not in (".", ".."))

    def read_file(self, path: str) -> bytes:
        """Reads the complete byte contents of regular file ``path``."""
        nid = self._resolve_nid(path)
        if nid is None:
            raise FileNotFoundError(path)
        return self._read_inode_data(nid)

    def close(self) -> None:
        """No-op close hook."""
        return None


class LocalDirFS:
    """Adapter exposing an extracted local directory tree via the PartitionFS interface."""

    fs_type = "erofs-extracted"

    def __init__(self, root_dir: str, *, cleanup_dir: str | None = None) -> None:
        """Initializes a reader over an already-extracted directory."""
        self.root_dir = root_dir
        self._cleanup_dir = cleanup_dir

    def _full(self, path: str) -> str:
        return os.path.join(self.root_dir, path.lstrip("/"))

    def exists(self, path: str) -> bool:
        """Returns True if ``path`` exists on disk."""
        return os.path.exists(self._full(path))

    def listdir(self, path: str) -> list[str]:
        """Returns sorted entry names inside ``path``."""
        return sorted(os.listdir(self._full(path)))

    def read_file(self, path: str) -> bytes:
        """Reads file ``path`` from disk."""
        with open(self._full(path), "rb") as f:
            return f.read()

    def close(self) -> None:
        """Removes the temporary extraction directory if owned."""
        if self._cleanup_dir and os.path.exists(self._cleanup_dir):
            shutil.rmtree(self._cleanup_dir, ignore_errors=True)


def open_partition_fs(stream: io.RawIOBase | io.BufferedReader) -> PartitionFS:
    """Auto-detects ext4 vs EROFS from a seekable partition stream and returns a reader.

    Args:
        stream: Seekable binary stream covering the partition image.

    Returns:
        A :class:`PartitionFS` instance (``Ext4Reader`` or ``ErofsReader``).

    Raises:
        RuntimeError: If the image is neither valid ext4 nor supported uncompressed EROFS.
    """
    stream.seek(EROFS_SUPER_OFFSET, io.SEEK_SET)
    sb = stream.read(68)
    if len(sb) < 68:
        raise RuntimeError("Partition stream is too short to contain a filesystem superblock.")
    erofs_magic = struct.unpack("<I", sb[0:4])[0]
    ext4_magic = struct.unpack("<H", sb[56:58])[0]

    stream.seek(0, io.SEEK_SET)
    if erofs_magic == EROFS_MAGIC:
        reader = ErofsReader(stream)
        if reader.feature_incompat == 0:
            return reader
        # Compressed EROFS fallback via fsck.erofs if available locally.
        return _materialize_compressed_erofs(stream)
    if ext4_magic == EXT4_SUPER_MAGIC:
        buffered = stream if isinstance(stream, io.BufferedReader) else io.BufferedReader(stream)
        return Ext4Reader(buffered)
    raise RuntimeError(
        f"Unrecognized partition filesystem (erofs_magic={hex(erofs_magic)}, ext4_magic={hex(ext4_magic)})."
    )


def _materialize_compressed_erofs(stream: io.RawIOBase | io.BufferedReader) -> PartitionFS:
    """Materializes a compressed EROFS stream to disk and extracts it via ``fsck.erofs``."""
    fsck = shutil.which("fsck.erofs")
    if not fsck:
        raise RuntimeError("Compressed EROFS partition encountered, but 'fsck.erofs' is not installed.")
    tmp_root = tempfile.mkdtemp(prefix="pixel_erofs_")
    img_path = os.path.join(tmp_root, "partition.img")
    extract_dir = os.path.join(tmp_root, "extracted")
    try:
        stream.seek(0, io.SEEK_SET)
        with open(img_path, "wb") as out_f:
            while True:
                chunk = stream.read(4 * 1024 * 1024)
                if not chunk:
                    break
                out_f.write(chunk)
        os.makedirs(extract_dir, exist_ok=True)
        res = subprocess.run(
            [fsck, "--no-sbcrc", f"--extract={extract_dir}", img_path],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"fsck.erofs failed (exit {res.returncode}): {res.stderr.strip()}")
        os.remove(img_path)
        return LocalDirFS(extract_dir, cleanup_dir=tmp_root)
    except Exception:
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise


def open_source_archive(source_path_or_url: str) -> OtaArchive:
    """Opens a remote HTTPS OTA URL or local OTA ZIP path as an :class:`OtaArchive`."""
    if source_path_or_url.startswith(("http://", "https://")):
        return OtaArchive(HttpRangeSource(source_path_or_url))
    return OtaArchive(FileRangeSource(source_path_or_url))


def is_ota_source(path_or_url: str) -> bool:
    """Returns True if ``path_or_url`` refers to a remote URL or an ``*-ota-*.zip`` file."""
    lower = path_or_url.lower().split("?", 1)[0]
    if lower.startswith(("http://", "https://")):
        return True
    if os.path.basename(lower).find("-ota-") != -1 and lower.endswith(".zip"):
        return True
    if os.path.exists(path_or_url) and lower.endswith(".zip"):
        try:
            with zipfile.ZipFile(path_or_url) as zf:
                return "payload.bin" in zf.namelist()
        except Exception:
            return False
    return False
