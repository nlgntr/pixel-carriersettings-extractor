"""Tests for OTA catalog parsing, synthetic EROFS/CrAU readers, and semantic differ."""

import io
import lzma
import struct
import tempfile
import unittest

from pixel_extractor.differ import diff_carrier_records
from pixel_extractor.ota import (
    EROFS_LAYOUT_CHUNK_BASED,
    EROFS_LAYOUT_FLAT_INLINE,
    EROFS_LAYOUT_FLAT_PLAIN,
    EROFS_MAGIC,
    EROFS_SUPER_OFFSET,
    ErofsReader,
    PayloadPartitionStream,
    _InstallOp,
    parse_ota_catalog_html,
    select_missing_otas,
)


class _MemRangeSource:
    """In-memory RangeSource for deterministic unit tests."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self.bytes_downloaded = 0

    def total_size(self) -> int:
        return len(self._data)

    def read_range(self, start: int, length: int) -> bytes:
        chunk = self._data[start : start + length]
        self.bytes_downloaded += len(chunk)
        return chunk


class OtaAndDifferTests(unittest.TestCase):
    """Verify OTA scraper filtering, CrAU stream reads, EROFS layouts, and diff reporting."""

    def test_parse_ota_catalog_filters_carrier_forks(self) -> None:
        """Keep global builds and filter carrier-specific forks unless requested."""
        html = """
        <table>
          <tr>
            <td>17.0.0 (CP4A.261205.008.A2, Dec 2026, CA carriers)</td>
            <td><a href="https://dl.google.com/dl/android/aosp/grizzly-ota-cp4a.261205.008.a2-c6f87174.zip">Link</a></td>
            <td>c6f87174c4cc</td>
          </tr>
          <tr>
            <td>17.0.0 (CP4A.261205.008.B2, Dec 2026)</td>
            <td><a href="https://dl.google.com/dl/android/aosp/grizzly-ota-cp4a.261205.008.b2-a3b61f66.zip">Link</a></td>
            <td>a3b61f6631f9</td>
          </tr>
        </table>
        """
        entries = parse_ota_catalog_html(html)
        self.assertEqual(len(entries), 2)
        self.assertFalse(entries[0].is_global_build)
        self.assertTrue(entries[1].is_global_build)

        with tempfile.TemporaryDirectory() as tmp:
            selected = select_missing_otas(entries, tmp, devices=["grizzly"], latest_only=True)
            self.assertEqual([e.build_id for e in selected], ["cp4a.261205.008.b2"])

    def test_payload_partition_stream_xz_and_zero(self) -> None:
        """Verify CrAU PayloadPartitionStream reads REPLACE_XZ and ZERO extents lazily."""
        blk0 = b"A" * 4096
        blk0_xz = lzma.compress(blk0)
        src = _MemRangeSource(blk0_xz)
        ops = [
            _InstallOp(op_type=8, data_offset=0, data_length=len(blk0_xz), extents=((0, 1),), total_blocks=1),
            _InstallOp(op_type=6, data_offset=0, data_length=0, extents=((1, 1),), total_blocks=1),
        ]
        stream = PayloadPartitionStream(src, data_base_offset=0, block_size=4096, partition_size=8192, ops=ops)
        stream.seek(4096)
        self.assertEqual(stream.read(16), b"\x00" * 16)
        # Reading ZERO block should download zero bytes from source.
        self.assertEqual(src.bytes_downloaded, 0)
        stream.seek(0)
        self.assertEqual(stream.read(8), b"AAAAAAAA")
        self.assertEqual(src.bytes_downloaded, len(blk0_xz))

    def test_erofs_reader_plain_inline_and_chunked(self) -> None:
        """Verify ErofsReader handles FLAT_PLAIN, FLAT_INLINE, and CHUNK_BASED files."""
        bs = 4096
        img = bytearray(bs * 6)
        # Superblock at offset 1024: meta_blkaddr=1, root_nid=0, blkszbits=12 (4096).
        struct.pack_into("<I", img, EROFS_SUPER_OFFSET + 0, EROFS_MAGIC)
        img[EROFS_SUPER_OFFSET + 12] = 12
        struct.pack_into("<H", img, EROFS_SUPER_OFFSET + 14, 0)
        struct.pack_into("<I", img, EROFS_SUPER_OFFSET + 40, 1)

        meta_off = bs * 1
        # Build directory block referencing plain.txt (nid=1), inline.txt (nid=2), chunk.txt (nid=4).
        dir_entries = [(1, b"plain.txt"), (2, b"inline.txt"), (4, b"chunk.txt")]
        name_off = 12 * len(dir_entries)
        dir_blk = bytearray()
        for target_nid, name in dir_entries:
            dir_blk.extend(struct.pack("<QHBB", target_nid, name_off, 1, 0))
            name_off += len(name)
        for _target_nid, name in dir_entries:
            dir_blk.extend(name)

        # Root directory inode placed at nid=16 so inline entries don't overlap file inodes.
        root_nid = 16
        struct.pack_into("<H", img, EROFS_SUPER_OFFSET + 14, root_nid)
        struct.pack_into(
            "<HHHHI4sI",
            img,
            meta_off + 32 * root_nid,
            EROFS_LAYOUT_FLAT_INLINE << 1,
            0,
            0o040755,
            2,
            len(dir_blk),
            b"\x00" * 4,
            0,
        )
        img[meta_off + 32 * root_nid + 32 : meta_off + 32 * root_nid + 32 + len(dir_blk)] = dir_blk

        # nid=1: FLAT_PLAIN file at block 2.
        plain_data = b"plain-payload-12345"
        struct.pack_into(
            "<HHHHI4sI",
            img,
            meta_off + 32 * 1,
            EROFS_LAYOUT_FLAT_PLAIN << 1,
            0,
            0o100644,
            1,
            len(plain_data),
            b"\x00" * 4,
            2,
        )
        img[bs * 2 : bs * 2 + len(plain_data)] = plain_data

        # nid=2: FLAT_INLINE file.
        inline_data = b"inline-payload"
        struct.pack_into(
            "<HHHHI4sI",
            img,
            meta_off + 32 * 2,
            EROFS_LAYOUT_FLAT_INLINE << 1,
            0,
            0o100644,
            1,
            len(inline_data),
            b"\x00" * 4,
            0,
        )
        img[meta_off + 32 * 2 + 32 : meta_off + 32 * 2 + 32 + len(inline_data)] = inline_data

        # nid=4: CHUNK_BASED file pointing to block 3 (chunksize=4096, no indexes).
        chunk_data = b"chunked-payload-xyz"
        struct.pack_into(
            "<HHHHI4sI",
            img,
            meta_off + 32 * 4,
            EROFS_LAYOUT_CHUNK_BASED << 1,
            0,
            0o100644,
            1,
            len(chunk_data),
            b"\x00" * 4,
            0,
        )
        struct.pack_into("<I", img, meta_off + 32 * 4 + 32, 3)
        img[bs * 3 : bs * 3 + len(chunk_data)] = chunk_data

        reader = ErofsReader(io.BytesIO(img))
        self.assertEqual(reader.listdir("/"), ["chunk.txt", "inline.txt", "plain.txt"])
        self.assertEqual(reader.read_file("/plain.txt"), plain_data)
        self.assertEqual(reader.read_file("/inline.txt"), inline_data)
        self.assertEqual(reader.read_file("/chunk.txt"), chunk_data)

    def test_diff_carrier_records_detects_n75_and_config_changes(self) -> None:
        """Verify semantic diff detects newly added config keys and n75 band/combo additions."""
        old_rec = {
            "carrier_name": "O2POSTPAID",
            "version": 100,
            "configs": {"carrier_wfc_ims_available": True},
            "apns": [],
            "features": {"sa5g": True},
            "uecaps": [
                {
                    "modem_config_version": 862505271,
                    "lte_bands": ["B1", "B20"],
                    "nr_bands": ["n28", "n78"],
                    "nr_ca_combos": ["n28 + n78"],
                    "endc_combos": ["B1 + n78"],
                }
            ],
        }
        new_rec = {
            "carrier_name": "O2POSTPAID",
            "version": 101,
            "configs": {"carrier_wfc_ims_available": True, "hide_enhanced_4g_lte": True},
            "apns": [],
            "features": {"sa5g": True},
            "uecaps": [
                {
                    "modem_config_version": 924542721,
                    "lte_bands": ["B1", "B20"],
                    "nr_bands": ["n28", "n75", "n78"],
                    "nr_ca_combos": ["n28 + n75", "n28 + n78"],
                    "endc_combos": ["B1 + n78", "B20 + n28 + n75"],
                }
            ],
        }
        d = diff_carrier_records(old_rec, new_rec)
        self.assertTrue(d["version_changed"])
        self.assertEqual(d["configs"]["added"][0]["key"], "hide_enhanced_4g_lte")
        self.assertEqual(d["uecaps"]["added_bands"], ["n75"])
        self.assertEqual(d["uecaps"]["added_nr_ca"], ["n28 + n75"])
        self.assertEqual(d["uecaps"]["added_endc"], ["B20 + n28 + n75"])


if __name__ == "__main__":
    unittest.main()
