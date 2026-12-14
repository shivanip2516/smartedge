import base64
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from smart_edge_custom.manufacturing import barcode


class TestBarcodeFoundation(unittest.TestCase):
	def test_equivalent_quantities_share_a_business_barcode(self):
		self.assertEqual(barcode.make_business_barcode("XYZ", "3,000.000", "Meter", precision=3), "XYZ-3000-M")

	def test_identity_components_are_delimiter_safe(self):
		self.assertEqual(barcode.make_business_barcode("A-B", "12.50", "m", precision=2), "A%2DB-12.5-M")

	def test_item_quantity_and_uom_change_the_barcode(self):
		base = barcode.make_business_barcode("XYZ", 3000, "Meter", precision=0)
		self.assertNotEqual(base, barcode.make_business_barcode("ABC", 3000, "Meter", precision=0))
		self.assertNotEqual(base, barcode.make_business_barcode("XYZ", 2950, "Meter", precision=0))
		self.assertNotEqual(base, barcode.make_business_barcode("XYZ", 3000, "Kg", precision=0))

	def test_invalid_quantity_is_rejected(self):
		with self.assertRaises(Exception):
			barcode.make_business_barcode("XYZ", 0, "Meter")

	def test_production_roll_barcode_uses_item_code_size_and_generator(self):
		self.assertEqual(
			barcode.make_grouped_roll_business_barcode("IT-000040", 2000, "FEBG-00069"),
			"IT-000040-2000M-FEBG-00069",
		)

	def test_production_roll_barcode_separates_size_and_production(self):
		base = barcode.make_grouped_roll_business_barcode("FG-1", 100, "FEBG-00035")
		self.assertEqual(base, "FG-1-100M-FEBG-00035")
		self.assertNotEqual(base, barcode.make_grouped_roll_business_barcode("FG-1", 1000, "FEBG-00035"))
		self.assertNotEqual(base, barcode.make_grouped_roll_business_barcode("FG-1", 100, "FEBG-00036"))

	def test_grouped_roll_barcode_rejects_fractional_meter(self):
		with self.assertRaises(Exception):
			barcode.make_grouped_roll_business_barcode("XYZ", 100.5, "FEBG-00035")

	def test_legacy_roll_barcode_is_available_only_for_compatibility_lookup(self):
		self.assertEqual(
			barcode.make_legacy_grouped_roll_business_barcode(
				"22 EB 45% 4500", 2000, "FEBG-00069", item_code="IT-000040"
			),
			"22%20EB%2045%25%204500~IIT%2D000040-2000M-FEBG-00069",
		)

	def test_meter_lot_uses_production_barcode_and_non_meter_stays_generic(self):
		self.assertEqual(
			barcode.make_production_business_barcode("IT-000040", 6566, "Meter", "FEBG-00069", precision=0),
			"IT-000040-6566M-FEBG-00069",
		)
		lot_barcode = barcode.make_production_lot_business_barcode(
			"IT-000040", 6566, "Meter", "FEBG-00069", "QC After Extrusion", "JOB:QC:OUTPUT"
		)
		self.assertTrue(lot_barcode.startswith("IT-000040-6566M-FEBG-00069-QCAFTEREXT-"))
		self.assertNotEqual(lot_barcode, barcode.make_production_lot_business_barcode(
			"IT-000040", 6566, "Meter", "FEBG-00069", "QC After Extrusion", "JOB:OTHER:OUTPUT"
		))
		self.assertEqual(barcode.make_business_barcode("RAW-1", 12.5, "Kg", precision=3), "RAW%2D1-12.5-KG")

	def test_code128_rendering_is_machine_readable_svg(self):
		uri = barcode.get_barcode_svg_data_uri("XYZ-3000-M")
		self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))
		self.assertIn("<svg", base64.b64decode(uri.split(",", 1)[1]).decode())

	def test_blank_activation_is_legacy_disabled(self):
		with patch.object(barcode.frappe, "db", SimpleNamespace(get_value=lambda *args, **kwargs: None)):
			self.assertFalse(barcode.production_barcode_receiving_enabled("FEBG-1"))

	def test_operation_master_snapshot_defaults_to_disabled(self):
		meta = SimpleNamespace(has_field=lambda fieldname: fieldname == "custom_enable_barcode_receiving")
		with patch.object(barcode.frappe, "get_meta", return_value=meta), \
			patch.object(barcode.frappe, "db", SimpleNamespace(get_value=lambda *args, **kwargs: 0)):
			snapshot = barcode.get_operation_barcode_receiving_snapshot("Printing")
		self.assertFalse(snapshot["barcode_receiving_enabled"])
		self.assertEqual(snapshot["barcode_receiving_config_source"], "Operation Master Snapshot")
		self.assertEqual(snapshot["barcode_receiving_config_version"], 2)

	def test_operation_master_snapshot_preserves_enabled_value(self):
		meta = SimpleNamespace(has_field=lambda fieldname: fieldname == "custom_enable_barcode_receiving")
		with patch.object(barcode.frappe, "get_meta", return_value=meta), \
			patch.object(barcode.frappe, "db", SimpleNamespace(get_value=lambda *args, **kwargs: 1)):
			self.assertTrue(barcode.get_operation_barcode_receiving_snapshot("Printing")["barcode_receiving_enabled"])

	def test_explicit_operation_disabled_does_not_fallback_to_production_mode(self):
		entry = {
			"final_eb_bom_generator": "FEBG-LEGACY-ENABLED",
			"barcode_receiving_enabled": 0,
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			config = barcode.get_operation_barcode_receiving_config(entry)
		self.assertFalse(config["barcode_receiving_enabled"])
		self.assertEqual(config["barcode_receiving_config_version"], 2)

	def test_historical_entry_uses_production_level_fallback(self):
		entry = {"final_eb_bom_generator": "FEBG-LEGACY-ENABLED", "barcode_receiving_config_version": 0}
		with patch.object(barcode, "production_barcode_receiving_enabled", return_value=True):
			config = barcode.get_operation_barcode_receiving_config(entry)
		self.assertTrue(config["barcode_receiving_enabled"])
		self.assertEqual(config["barcode_receiving_config_source"], "Legacy Production")

	def test_v2_snapshot_remains_authoritative_when_feature_flag_is_disabled(self):
		entry = {
			"final_eb_bom_generator": "FEBG-LEGACY-ENABLED",
			"barcode_receiving_enabled": 0,
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			self.assertFalse(barcode.barcode_receiving_enabled_for_entry(entry))

	def test_phase3_enforcement_uses_explicit_disabled_snapshot(self):
		entry = {
			"final_eb_bom_generator": "FEBG-LEGACY-ENABLED",
			"barcode_receiving_enabled": 0,
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			self.assertFalse(barcode.barcode_receiving_enabled_for_entry(entry))

	def test_phase2_snapshot_is_not_reinterpreted_after_activation(self):
		entry = {
			"final_eb_bom_generator": "FEBG-PHASE2",
			"barcode_receiving_enabled": 0,
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 1,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", return_value=True):
			self.assertTrue(barcode.barcode_receiving_enabled_for_entry(entry))

	def test_phase3_enforcement_preserves_historical_fallback_when_enabled(self):
		entry = {"final_eb_bom_generator": "FEBG-LEGACY-DISABLED", "barcode_receiving_config_version": 0}
		with patch.object(barcode, "production_barcode_receiving_enabled", return_value=False):
			self.assertFalse(barcode.barcode_receiving_enabled_for_entry(entry))

	def test_v2_snapshot_remains_authoritative_when_feature_flag_is_reenabled(self):
		entry = {
			"final_eb_bom_generator": "FEBG-LEGACY-ENABLED",
			"barcode_receiving_enabled": 0,
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			self.assertFalse(barcode.barcode_receiving_enabled_for_entry(entry))

	def test_enabled_v2_snapshot_remains_enabled_when_feature_flag_is_disabled(self):
		entry = {
			"final_eb_bom_generator": "FEBG-LEGACY-DISABLED",
			"barcode_receiving_enabled": 1,
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			self.assertTrue(barcode.barcode_receiving_enabled_for_entry(entry))

	def test_invalid_v2_snapshot_is_not_reinterpreted_as_legacy(self):
		entry = {
			"name": "SE-PLAN-INVALID",
			"final_eb_bom_generator": "FEBG-LEGACY-ENABLED",
			"barcode_receiving_enabled": 1,
			"barcode_receiving_config_source": "Legacy Production",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			config = barcode.get_operation_barcode_receiving_config(entry)
		self.assertTrue(config["configuration_invalid"])
		with self.assertRaises(Exception):
			barcode.barcode_receiving_enabled_for_entry(entry)

	def test_incomplete_v2_snapshot_is_not_reinterpreted_as_legacy(self):
		entry = {
			"name": "SE-PLAN-INCOMPLETE",
			"final_eb_bom_generator": "FEBG-LEGACY-ENABLED",
			"barcode_receiving_config_source": "Operation Master Snapshot",
			"barcode_receiving_config_version": 2,
		}
		with patch.object(barcode, "production_barcode_receiving_enabled", side_effect=AssertionError("legacy fallback used")):
			config = barcode.get_operation_barcode_receiving_config(entry)
		self.assertTrue(config["configuration_invalid"])
		self.assertIn("Incomplete", config["configuration_error"])


if __name__ == "__main__":
	unittest.main()
