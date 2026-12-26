"""Tests for OTA catalog parsing, synthetic EROFS/CrAU readers, and semantic differ."""

import io
import lzma
import struct
import tempfile
import unittest

from pixel_extractor.differ import diff_carrier_records
from pixel_extractor.mcf import (
    _HASH_SINGLE_CC_N1,
    build_mdota_manifest,
    parse_mcf_bytes,
    parse_modem_bundle_drdi,
)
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

    def test_mediatek_drdi_and_uk_nwota_filtering(self) -> None:
        """Verify synthetic HBLR DRDI combo decoding and MCC=234/NA section filtering."""
        # Build a minimal synthetic HBLR modem-bundle with 1 NRRC DRDI set containing:
        #   idx 0: n1A/A (hash 0x45464e74)
        #   idx 1: B32A + n75 (SDL) (hash 0x11223344)
        #   idx 2: B1A/A + n78A/A (hash 0x55667788)
        #   idx 3: n28A/A + n75 (foreign MCC hash 0x99aabbcc — must NOT appear in UK list)
        vbase = 0x78C26080
        dat_off = 0x200
        set_start = dat_off
        buf = bytearray(0x2000)
        buf[0:4] = b"HBLR"
        # Place single SEGMmd1drdi_data entry at 0x40.
        seg_name = b"md1drdi_data".ljust(32, b"\x00")
        buf[0x40:0x44] = b"SEGM"
        buf[0x44:0x64] = seg_name
        struct.pack_into("<III", buf, 0x64, dat_off, len(buf) - dat_off, len(buf) - dat_off)

        # NRRC set header at set_start: magic + 6 band words + ptr0 (vbase+8) at word index 8.
        struct.pack_into("<II", buf, set_start, 0x00050000, 0)
        for idx, b in enumerate((1, 28, 75, 78, 0, 0)):
            struct.pack_into("<I", buf, set_start + 8 + 4 * idx, b)
        struct.pack_into("<I", buf, set_start + 8 * 4, vbase + 8)

        # Component arrays at set_start + 0x100.
        comp_off = set_start + 0x100
        # EUTRA components (3 bytes: band, ul_idx, dl_idx)
        e_b32_off = comp_off
        buf[e_b32_off : e_b32_off + 3] = struct.pack("<BBB", 32, 6, 0)  # B32 SDL
        e_b1_off = comp_off + 4
        buf[e_b1_off : e_b1_off + 3] = struct.pack("<BBB", 1, 0, 0)  # B1A/A
        # NR components (4 bytes: band u16, ul_idx, dl_idx)
        n_n1_off = comp_off + 16
        struct.pack_into("<HBB", buf, n_n1_off, 1, 0, 0)  # n1A/A
        n_n75_off = comp_off + 20
        struct.pack_into("<HBB", buf, n_n75_off, 75, 28, 0)  # n75 SDL
        n_n78_off = comp_off + 24
        struct.pack_into("<HBB", buf, n_n78_off, 78, 0, 0)  # n78A/A
        n_n28_n75_off = comp_off + 28
        struct.pack_into("<HBB", buf, n_n28_n75_off, 28, 0, 0)
        struct.pack_into("<HBB", buf, n_n28_n75_off + 4, 75, 28, 0)

        # Leg structs (16 bytes: ncc, pcc_vaddr, nsc, pfs) at set_start + 0x200.
        def _v(foff: int) -> int:
            return vbase + (foff - set_start)

        legs_off = set_start + 0x200
        leg_e_b32 = legs_off
        struct.pack_into("<4I", buf, leg_e_b32, 1, _v(e_b32_off), 0, 0)
        leg_e_b1 = legs_off + 16
        struct.pack_into("<4I", buf, leg_e_b1, 1, _v(e_b1_off), 0, 0)
        leg_n_n1 = legs_off + 32
        struct.pack_into("<4I", buf, leg_n_n1, 1, _v(n_n1_off), 0, 0)
        leg_n_n75 = legs_off + 48
        struct.pack_into("<4I", buf, leg_n_n75, 1, _v(n_n75_off), 0, 0)
        leg_n_n78 = legs_off + 64
        struct.pack_into("<4I", buf, leg_n_n78, 1, _v(n_n78_off), 0, 0)
        leg_n_n28_n75 = legs_off + 80
        struct.pack_into("<4I", buf, leg_n_n28_n75, 2, _v(n_n28_n75_off), 0, 0)

        # 4 MtkNrrcComboRecord entries at set_start + 0x300.
        rec_off = set_start + 0x300
        struct.pack_into("<4I", buf, rec_off + 0, 2, 0, _v(leg_n_n1), 0)
        struct.pack_into("<4I", buf, rec_off + 16, 2, _v(leg_e_b32), _v(leg_n_n75), 0)
        struct.pack_into("<4I", buf, rec_off + 32, 2, _v(leg_e_b1), _v(leg_n_n78), 0)
        struct.pack_into("<4I", buf, rec_off + 48, 2, 0, _v(leg_n_n28_n75), 0)

        # u16 index tail + hash array at set_start + 0x400.
        h0_off = set_start + 0x400
        struct.pack_into("<2H", buf, h0_off - 4, 2, 3)
        hashes = (_HASH_SINGLE_CC_N1, 0x11223344, 0x55667788, 0x99AABBCC)
        struct.pack_into("<4I", buf, h0_off, *hashes)

        drdi = parse_modem_bundle_drdi(bytes(buf))
        self.assertTrue(drdi["valid"])
        self.assertEqual(drdi["set_count"], 1)

        # Build synthetic 0xCCAA NW-OTA packing BOTH 15_NA_NA (UK/default) and 15_214_05 (Spain)
        # inside ONE section — regression test ensuring multi-sub-record 32KB chunks never bleed.
        def _make_nwota_subrecord(tag: bytes, h_list: list[int]) -> bytes:
            items = bytearray()
            for i, h in enumerate(h_list):
                k = f"{i}$".encode()
                v = struct.pack("<I", h)
                pad_len = ((len(k) + len(v) + 3) & ~3) - (len(k) + len(v))
                items += struct.pack("<HH", len(k), len(v)) + k + v + b"\x00" * pad_len
            t_pad = ((len(tag) + 3) & ~3) - len(tag)
            rlen = 12 + len(tag) + t_pad + len(items)
            return struct.pack("<IIBBH", rlen, 0x6B73, 1, len(tag), len(h_list)) + tag + b"\x00" * t_pad + bytes(items)

        sub_uk = _make_nwota_subrecord(b"15_NA_NA", [_HASH_SINGLE_CC_N1, 0x11223344, 0x55667788, 0])
        sub_es = _make_nwota_subrecord(b"15_214_05", [0x99AABBCC])
        sec_hdr = struct.pack("<8I", 0xCCAA, 1, len(sub_uk) + len(sub_es), 0xE068, 0xE068, 2, 0, 0)
        full_body = sec_hdr + sub_uk + sub_es
        packed_sec = struct.pack("<HHI", 4, 2, 8 + len(full_body)) + full_body

        hdr_body = b"NW-OTA\x00a900a-QPR_261007\x00" + b"\x00" * 16
        hdr_sec = struct.pack("<HHI", 4, 1, 8 + len(hdr_body)) + hdr_body
        nwota = hdr_sec + packed_sec
        parsed = parse_mcf_bytes(nwota, "MTK_NWOTA_SBPID_15.mcfnwota")
        self.assertEqual(parsed["target_tags"], ["15_NA_NA", "15_214_05"])
        self.assertEqual(parsed["uk_combo_hashes"], [_HASH_SINGLE_CC_N1, 0x11223344, 0x55667788])
        self.assertEqual(parsed["sections_by_tag"]["15_214_05"], [0x99AABBCC])

        manifest = build_mdota_manifest(
            {"MTK_NWOTA_SBPID_15.mcfnwota": nwota},
            device_name="Pixel 11 Pro",
            codename="grizzly",
            modem_bundle_bytes=bytes(buf),
        )
        self.assertTrue(manifest["drdi_decoded"])
        o2 = manifest["uk_operators"][0]
        self.assertEqual(o2["uk_combo_hash_count"], 3)
        pro = next(t for t in o2["tiers"] if t["tier"] == "pro_sub6")
        self.assertEqual(pro["lte_bands"], ["B1", "B32"])
        self.assertEqual(pro["nr_bands"], ["n1", "n75", "n78"])
        self.assertEqual(pro["nr_ca_combos"], ["n1"])
        self.assertEqual(pro["endc_combos"], ["B1 + n78", "B32 + n75"])
        self.assertNotIn("n28", pro["nr_bands"])


if __name__ == "__main__":
    unittest.main()
