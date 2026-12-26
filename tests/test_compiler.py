"""Focused tests for dashboard capability compilation and policy derivation."""

import tempfile
import unittest
from pathlib import Path

from pixel_extractor.compiler import _derive_carrier_policy, parse_uecap_markdown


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


if __name__ == "__main__":
    unittest.main()
