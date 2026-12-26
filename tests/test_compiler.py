"""Focused tests for dashboard capability compilation and policy derivation."""

import tempfile
import unittest
from pathlib import Path

from pixel_extractor.compiler import (
    _derive_carrier_policy,
    _match_mdota_for_carrier,
    parse_uecap_markdown,
)


class UeCapabilityMarkdownTests(unittest.TestCase):
    """Verify source metadata and rich policy derivation."""

    def test_parses_modem_config_version(self) -> None:
        """Expose the numeric modem revision used to group UI profiles."""
        with tempfile.TemporaryDirectory() as temp_dir:
            profile = Path(temp_dir) / "EE_test.md"
            profile.write_text(
                "# UE Capability Summary: EE_test\n\n"
                "- **Modem Config Version**: 862505271\n"
                "- **Dual Low-Band CA**: Yes\n",
                encoding="utf-8",
            )
            summary = parse_uecap_markdown(str(profile))

        self.assertEqual(summary.modem_config_version, 862505271)
        self.assertTrue(summary.dual_low_band_ca)

    def test_invalid_modem_config_version_uses_unknown_sentinel(self) -> None:
        """Keep malformed or absent source revisions explicitly unknown."""
        cases = {
            "missing": "# UE Capability Summary: EE_missing\n",
            "malformed": (
                "# UE Capability Summary: EE_malformed\n\n"
                "- **Modem Config Version**: unknown\n"
            ),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            for name, content in cases.items():
                with self.subTest(name=name):
                    profile = Path(temp_dir) / f"{name}.md"
                    profile.write_text(content, encoding="utf-8")
                    summary = parse_uecap_markdown(str(profile))
                    self.assertEqual(summary.modem_config_version, 0)

    def test_derive_policy_ee_locks_and_mvno_5g_sa(self) -> None:
        """Verify EE locks are flagged accurately and MVNO 5G SA is never suppressed."""
        ee_configs = {
            "carrier_volte_available": True,
            "editable_enhanced_4g_lte": False,
            "hide_enhanced_4g_lte": True,
            "carrier_wfc_ims_available": True,
            "editable_wfc_mode": False,
            "hide_preferred_network_type": True,
            "carrier_nr_availabilities": [1, 2],
            "nr_advanced_sa_icon_supported": True,
            "vonr_enabled": True,
            "vonr_setting_visibility": False,
            "carrier_default_2g_protection_enabled": True,
        }
        features, policy = _derive_carrier_policy(ee_configs, {}, {})
        self.assertTrue(features["volte"])
        self.assertTrue(features["vowifi"])
        self.assertTrue(features["sa5g"])
        self.assertTrue(features["vonr"])
        self.assertTrue(features["policy_locked"])
        self.assertEqual(policy["volte"]["summary"], "Forced On (Hidden)")
        self.assertFalse(policy["vowifi"]["mode_editable"])
        self.assertTrue(policy["sa5g"]["plus_icon"])
        self.assertEqual(policy["vonr"]["summary"], "Forced On (Hidden)")
        self.assertTrue(policy["network_ui"]["default_2g_protection"])

        # MVNO with 5G SA and no VoLTE flag must not fabricate VoLTE or hide SA.
        mvno_configs = {"carrier_nr_availabilities": [1, 2]}
        mvno_feats, _ = _derive_carrier_policy(mvno_configs, {}, {})
        self.assertFalse(mvno_feats["volte"])
        self.assertFalse(mvno_feats["vowifi"])
        self.assertTrue(mvno_feats["sa5g"])

    def test_match_mdota_selects_device_tier_and_mvno_host(self) -> None:
        """Attach tier-matched decoded DRDI combos to Pixel 11 MNOs and MVNOs without merging configs."""
        manifest = {
            "modem_build": "a900a-QPR_261007",
            "uk_operators": [
                {
                    "profile": "O2_UK",
                    "friendly_name": "O2 UK",
                    "sbpid": 15,
                    "plmns": ["23410", "23402"],
                    "nwota_files": ["MTK_NWOTA_SBPID_15.mcfnwota"],
                    "opota_files": ["MTK_OPOTA_SBPID_15.mcfopota"],
                    "nwota_combo_hash_entries": 1975,
                    "uk_combo_hash_count": 1975,
                    "nwota_sha256": "abc123",
                    "opota_sha256": "def456",
                    "tiers": [
                        {
                            "tier": "pro_sub6",
                            "devices": "Pixel 11 Pro, Pixel 11 Pro XL",
                            "drdi_set_index": 5,
                            "drdi_total_combos": 11811,
                            "matched_hashes": 1975,
                            "lte_bands": ["B1", "B20", "B32"],
                            "nr_bands": ["n1", "n28", "n75", "n78"],
                            "dual_low_band_ca": True,
                            "nr_ca_combos": ["n28 + n75"],
                            "endc_combos": ["B20 + n75"],
                        },
                        {
                            "tier": "fold_sub6",
                            "devices": "Pixel 11 Pro Fold",
                            "drdi_set_index": 2,
                            "drdi_total_combos": 5846,
                            "matched_hashes": 1688,
                            "lte_bands": ["B1", "B20"],
                            "nr_bands": ["n28", "n78"],
                            "dual_low_band_ca": True,
                            "nr_ca_combos": ["n28 + n78"],
                            "endc_combos": ["B20 + n78"],
                        },
                    ],
                }
            ],
        }
        md_pro, uecaps_pro, src_pro = _match_mdota_for_carrier(manifest, [{"mcc_mnc": "23410"}], "grizzly")
        self.assertEqual(src_pro, "mediatek_mcf")
        self.assertEqual(md_pro["drdi_tier"], "pro_sub6")
        self.assertEqual(uecaps_pro[0]["nr_bands"], ["n1", "n28", "n75", "n78"])
        n75_cap = next(c for c in uecaps_pro[0]["band_caps"] if c["band"] == "n75")
        self.assertEqual(n75_cap["ul_mimo"], "N/A (SDL)")

        md_fold, uecaps_fold, src_fold = _match_mdota_for_carrier(manifest, [{"mcc_mnc": "23410"}], "yogi")
        self.assertEqual(src_fold, "mediatek_mcf")
        self.assertEqual(md_fold["drdi_tier"], "fold_sub6")
        self.assertEqual(uecaps_fold[0]["nr_bands"], ["n28", "n78"])

        # Sky Mobile (23457) receives O2_UK radio capability profile via MVNO host mapping.
        md_sky, uecaps_sky, src_sky = _match_mdota_for_carrier(manifest, [{"mcc_mnc": "23457"}], "grizzly")
        self.assertEqual(src_sky, "mediatek_mcf_host")
        self.assertEqual(md_sky["profile"], "O2_UK")
        self.assertEqual(uecaps_sky[0]["nr_ca_combos"], ["n28 + n75"])


if __name__ == "__main__":
    unittest.main()
