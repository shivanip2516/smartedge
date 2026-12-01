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

	def test_code128_rendering_is_machine_readable_svg(self):
		uri = barcode.get_barcode_svg_data_uri("XYZ-3000-M")
		self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))
		self.assertIn("<svg", base64.b64decode(uri.split(",", 1)[1]).decode())

	def test_blank_activation_is_legacy_disabled(self):
		with patch.object(barcode.frappe, "db", SimpleNamespace(get_value=lambda *args, **kwargs: None)):
			self.assertFalse(barcode.production_barcode_receiving_enabled("FEBG-1"))


if __name__ == "__main__":
	unittest.main()
