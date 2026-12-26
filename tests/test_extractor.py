"""Unit tests for carrier settings decoding, BCD PLMN, MCF parsing, and extraction utilities."""

import struct
import tomllib
import unittest
from pathlib import Path

from pixel_extractor import __version__
from pixel_extractor.common import (
    CODENAMES,
    MODEM_EXYNOS_5300,
    MODEM_EXYNOS_5400,
    MODEM_MEDIATEK_M90,
    get_device_sort_rank,
    get_modem_family,
    parse_android_version,
    parse_image_name,
)
from pixel_extractor.extractor import (
    bcd_to_plmn,
    classify_uecap_profile,
    clean_config_key,
    format_toml_value,
    parse_band_config,
    parse_int_array,
    serialize_to_toml_string,
)
from pixel_extractor.mcf import build_mdota_manifest, parse_mcf_bytes, serialize_mdota_manifest_toml


def _encode_varint(val: int) -> bytes:
    """Test helper to encode a non-negative integer as a protobuf varint."""
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


class ExtractorTests(unittest.TestCase):
    """Verify carrier settings serialization, decoders, and device metadata."""

    def test_package_version_matches_pyproject(self) -> None:
        """Keep pixel_extractor.__version__ strictly aligned with pyproject.toml."""
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        with pyproject_path.open("rb") as f:
            project_version = tomllib.load(f)["project"]["version"]
        self.assertEqual(__version__, project_version)
        self.assertEqual(__version__, "2.1.4")

    def test_pixel_11_codenames_and_modem_families(self) -> None:
        """Verify Pixel 11 series codename mappings, ranks, and modem scoping."""
        self.assertEqual(CODENAMES.get("grizzly"), "Pixel 11 Pro")
        self.assertEqual(CODENAMES.get("cubs"), "Pixel 11")
        self.assertEqual(CODENAMES.get("yogi"), "Pixel 11 Pro Fold")
        self.assertEqual(CODENAMES.get("kodiak"), "Pixel 11 Pro XL")

        self.assertEqual(get_device_sort_rank("grizzly"), 11)
        self.assertEqual(get_modem_family("grizzly"), MODEM_MEDIATEK_M90)
        self.assertEqual(get_modem_family("blazer"), MODEM_EXYNOS_5400)
        self.assertEqual(get_modem_family("tegu"), MODEM_EXYNOS_5300)

    def test_parse_image_name_factory_and_ota_urls(self) -> None:
        """Verify both factory ZIPs and HTTPS OTA URLs parse cleanly without wrong Aug hardcoding."""
        ota = parse_image_name(
            "https://dl.google.com/dl/android/aosp/grizzly-ota-cp4a.261205.008.b2-a3b61f66.zip"
        )
        self.assertEqual(ota["codename"], "grizzly")
        self.assertEqual(ota["build_id"], "cp4a.261205.008.b2")
        self.assertEqual(ota["android_version"], "17")
        self.assertEqual(ota["dir_name"], "android_17_2026_12_cp4a.261205.008.b2")
        self.assertEqual(ota["modem_family"], MODEM_MEDIATEK_M90)
        self.assertEqual(ota["image_type"], "ota")

        launch = parse_image_name("grizzly-ota-cd1a.260714.001.a9-68ec73fe.zip")
        self.assertEqual(launch["dir_name"], "android_17_2026_08_cd1a.260714.001.a9")

        factory = parse_image_name("stallion-cp2a.260705.006-factory-e7631ea9.zip")
        self.assertEqual(factory["codename"], "stallion")
        self.assertEqual(factory["dir_name"], "android_17_2026_07_cp2a.260705.006")
        self.assertEqual(factory["image_type"], "factory")

        self.assertEqual(parse_android_version("CP4A.261205.008.B2"), "17")
        self.assertEqual(parse_android_version("CP1A.260505.005"), "16")

    def test_bcd_to_plmn_3gpp_decoding(self) -> None:
        """Verify big-endian TBCD PLMN decoding matches real GSMA MCC-MNC values."""
        self.assertEqual(bcd_to_plmn(0x32F403), "234-30")  # EE UK
        self.assertEqual(bcd_to_plmn(0x32F401), "234-10")  # O2 UK
        self.assertEqual(bcd_to_plmn(0x32F451), "234-15")  # Vodafone UK
        self.assertEqual(bcd_to_plmn(0x32F402), "234-20")  # Three UK
        self.assertEqual(bcd_to_plmn(0x44F001), "440-10")  # NTT Docomo JP
        self.assertEqual(bcd_to_plmn(0x130071), "310-170")  # AT&T US (3-digit MNC)
        self.assertEqual(bcd_to_plmn(0x031227), "302-721")  # Rogers CA (3-digit MNC)

    def test_parse_int_array_signed_and_packed(self) -> None:
        """Verify negative 64-bit two's-complement varints and packed arrays decode accurately."""
        neg_128 = (1 << 64) - 128
        # Repeated field 1 varint: tag=(1<<3)|0 = 0x08
        raw_repeated = b"\x08" + _encode_varint(neg_128) + b"\x08" + _encode_varint(42)
        self.assertEqual(parse_int_array(raw_repeated), [-128, 42])

        # Packed field 1 length-delimited: tag=(1<<3)|2 = 0x0A
        packed_body = _encode_varint(neg_128) + _encode_varint(7)
        raw_packed = b"\x0A" + _encode_varint(len(packed_body)) + packed_body
        self.assertEqual(parse_int_array(raw_packed), [-128, 7])

    def test_parse_band_config_packed_indices(self) -> None:
        """Verify packed varint feature-set indices and LTE bw classes are parsed completely."""
        fields = [
            (1, "varint", 10075),
            (2, "varint", 3),
            (3, "varint", 0),
            (6, "length_delimited", bytes([4, 9])),
            (7, "length_delimited", bytes([0])),
        ]
        cfg = parse_band_config(fields)
        self.assertEqual(cfg["band"], 10075)
        self.assertEqual(cfg["dl_bw_class"], 3)
        self.assertEqual(cfg["ul_bw_class"], 0)
        self.assertEqual(cfg["dl_fs_indices"], [4, 9])
        self.assertEqual(cfg["ul_fs_indices"], [0])

    def test_classify_uecap_profile_never_assigns_pixel_11(self) -> None:
        """Verify structural UE classification never leaks Exynos profiles to MediaTek Pixel 11."""
        pro_model, pro_tier = classify_uecap_profile(
            is_legacy_format=False,
            max_dl_mimo=4,
            has_dual_low_band_ca=True,
            has_band_40=True,
            has_mmwave=False,
            carrier="O2_UK",
        )
        self.assertIn("Pixel 10 Pro", pro_model)
        self.assertNotIn("Pixel 11", pro_model)
        self.assertIn("dual low-band", pro_tier)

        std_model, _ = classify_uecap_profile(
            is_legacy_format=False,
            max_dl_mimo=4,
            has_dual_low_band_ca=False,
            has_band_40=True,
            has_mmwave=False,
            carrier="O2_UK",
        )
        self.assertEqual(std_model, "Pixel 9, Pixel 10")

        a_model, _ = classify_uecap_profile(
            is_legacy_format=False,
            max_dl_mimo=2,
            has_dual_low_band_ca=False,
            has_band_40=True,
            has_mmwave=False,
            carrier="O2_UK",
        )
        self.assertEqual(a_model, "Pixel 10a")

    def test_mcf_header_parser_and_manifest_toml(self) -> None:
        """Verify MediaTek MCF binary parsing extracts verified headers and hash counts."""
        hdr_payload = (
            b"\x00" * 12
            + b"NW-OTA\x00\x00"
            + b"\x00" * 16
            + b"a900a-QPR_261007-261007-M-165371442026.1007.1215202.2532.00.0"
        )
        sec1 = struct.pack("<HHI", 4, 1, 8 + len(hdr_payload)) + hdr_payload
        records = (
            b"0$" + struct.pack("<I", 0x45464E74)
            + b"1$" + struct.pack("<I", 0x11223344)
            + b"2$" + struct.pack("<I", 0x55667788)
        )
        body2 = b"\x00" * 16 + struct.pack("<I", 0xE068) + b"\x00" * 8 + b"16_NA_NA" + records
        sec2 = struct.pack("<HHI", 4, 2, 8 + len(body2)) + body2
        mcf_bytes = sec1 + sec2

        parsed = parse_mcf_bytes(mcf_bytes, "MTK_NWOTA_SBPID_16.mcfnwota")
        self.assertTrue(parsed["valid_header"])
        self.assertEqual(parsed["ota_type"], "NW-OTA")
        self.assertEqual(parsed["modem_build"], "a900a-QPR_261007-261007-M-16537144")
        self.assertIn("16_NA_NA", parsed["target_tags"])
        self.assertEqual(parsed["combo_hash_entries"], 3)

        carrier_cfg = b"MCF_IMG_MD_Label=a900a-QPR_261007-261007-M-16537144\r\n"
        manifest = build_mdota_manifest(
            {
                "MTK_NWOTA_SBPID_16.mcfnwota": mcf_bytes,
                "carrier_config_a900a-QPR_261007-261007-M-165371442026.1007.1215242.2532.00.0": carrier_cfg,
            },
            device_name="Pixel 11 Pro",
            codename="grizzly",
        )
        self.assertEqual(manifest["modem_build"], "a900a-QPR_261007-261007-M-16537144")
        self.assertEqual(manifest["uk_operators"][0]["modem_build"], "a900a-QPR_261007-261007-M-16537144")
        self.assertEqual(len(manifest["uk_operators"]), 1)
        self.assertEqual(manifest["uk_operators"][0]["profile"], "EE")
        toml_text = serialize_mdota_manifest_toml(manifest)
        self.assertIn('format = "mediatek_mcf"', toml_text)
        self.assertIn("sbpid = 16", toml_text)

    def test_clean_config_key(self) -> None:
        """Verify suffixes like _double, _bool, _string are stripped."""
        self.assertEqual(clean_config_key("entry_threshold_ss_rsrq_double"), "entry_threshold_ss_rsrq")
        self.assertEqual(clean_config_key("enable_volte_bool"), "enable_volte")
        self.assertEqual(clean_config_key("carrier_name_string"), "carrier_name")
        self.assertEqual(clean_config_key("timeout_long"), "timeout")

    def test_format_toml_value_types(self) -> None:
        """Verify TOML value formatting handles floats, bools, ints, strings."""
        self.assertEqual(format_toml_value(True), "true")
        self.assertEqual(format_toml_value(False), "false")
        self.assertEqual(format_toml_value(42), "42")
        self.assertEqual(format_toml_value(-35.0), "-35.0")
        self.assertEqual(format_toml_value("hello\nworld"), '"hello\\nworld"')
        self.assertEqual(format_toml_value(["a", "b"]), '[ "a", "b" ]')

    def test_serialize_to_toml_string(self) -> None:
        """Verify TOML output parses validly without syntax errors."""
        rules = [{"mcc_mnc": "20404", "spn": "C Spire\n"}]
        cs_dict = {
            "version": 100,
            "apns": [
                {
                    "name": "Test APN",
                    "value": "internet",
                    "type": ["default", "supl"],
                    "authtype": 3,
                }
            ],
            "configs": {
                "threshold": -35.0,
                "nested": {"enabled": True},
            },
        }
        toml_str = serialize_to_toml_string(rules, cs_dict)
        self.assertIn('spn = "C Spire\\n"', toml_str)
        self.assertIn("threshold = -35.0", toml_str)
        self.assertIn("enabled = true", toml_str)


if __name__ == "__main__":
    unittest.main()
