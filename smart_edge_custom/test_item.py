import frappe
from frappe.tests.utils import FrappeTestCase

OPTIONAL_ITEM_GROUPS = ("Additives", "Compounds", "Pigments", "Base Colour")


class TestItemValidation(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls._ensure_item_groups()
		cls._ensure_finished_product_masters()

	@classmethod
	def _ensure_item_groups(cls):
		for item_group in OPTIONAL_ITEM_GROUPS:
			if frappe.db.exists("Item Group", item_group):
				continue
			frappe.get_doc(
				{
					"doctype": "Item Group",
					"item_group_name": item_group,
					"parent_item_group": "All Item Groups",
				}
			).insert(ignore_permissions=True)

	@classmethod
	def _ensure_finished_product_masters(cls):
		if not frappe.db.exists("Size Weight", "TEST-ITEM-SIZE"):
			frappe.get_doc(
				{
					"doctype": "Size Weight",
					"size_name": "TEST-ITEM-SIZE",
					"width": 22,
					"thickness": 0.4,
					"factor": 1,
				}
			).insert(ignore_permissions=True)

		if not frappe.db.exists("Color", "TEST-ITEM-COLOR"):
			frappe.get_doc(
				{
					"doctype": "Color",
					"name": "TEST-ITEM-COLOR",
					"color": "#123456",
				}
			).insert(ignore_permissions=True)

		if not frappe.db.exists("PVC Type Finish", "TEST-ITEM-FINISH"):
			frappe.get_doc(
				{
					"doctype": "PVC Type Finish",
					"type_finish": "TEST-ITEM-FINISH",
					"abbreviation": "TST",
				}
			).insert(ignore_permissions=True)

	def test_non_excluded_item_group_requires_smartedge_fields(self):
		item = self._new_item("TEST-STANDARD-ERPNext-ITEM", "Services")

		with self.assertRaisesRegex(
			frappe.ValidationError,
			"Size, Color, Product Category, Product Type / Design Category, Type / Finish",
		):
			item.insert(ignore_permissions=True)

	def test_smartedge_finished_product_requires_dynamic_fields(self):
		item = self._new_item("TEST-SMARTEDGE-INCOMPLETE", "Products")

		with self.assertRaisesRegex(
			frappe.ValidationError,
			"Size, Color, Product Category, Product Type / Design Category, Type / Finish",
		):
			item.insert(ignore_permissions=True)

	def test_non_excluded_item_group_requires_hsn_code(self):
		item = self._new_item("TEST-SMARTEDGE-MISSING-HSN", "Products")
		item.custom_size = "TEST-ITEM-SIZE"
		item.custom_color = "TEST-ITEM-COLOR"
		item.custom_product_category = "SS"
		item.custom_product_type_design_category = "Solid"
		item.custom_type_finish = "TEST-ITEM-FINISH"

		with self.assertRaisesRegex(frappe.ValidationError, "HSN/SAC"):
			item.insert(ignore_permissions=True)

	def test_material_item_groups_are_exempt(self):
		for item_group in OPTIONAL_ITEM_GROUPS:
			item = self._new_item(f"TEST-{item_group.upper().replace(' ', '-')}-ITEM", item_group)
			item.insert(ignore_permissions=True)
			self.assertTrue(item.name)

	def test_valid_smartedge_finished_product_saves(self):
		item = self._new_item("TEST-SMARTEDGE-VALID", "Products")
		item.custom_size = "TEST-ITEM-SIZE"
		item.custom_color = "TEST-ITEM-COLOR"
		item.custom_product_category = "SS"
		item.custom_product_type_design_category = "Solid"
		item.custom_type_finish = "TEST-ITEM-FINISH"
		item.gst_hsn_code = "39169090"
		item.insert(ignore_permissions=True)

		self.assertEqual(item.custom_type_short_code, "TST")

	def test_item_base_colour_field_definition_and_optional_persistence(self):
		meta = frappe.get_meta("Item")
		field = meta.get_field("custom_base_colour")
		self.assertIsNotNone(field)
		self.assertEqual(field.label, "Base Colour")
		self.assertEqual(field.fieldtype, "Link")
		self.assertEqual(field.options, "Base Colour")
		self.assertFalse(field.reqd)
		self.assertFalse(field.read_only)
		fieldnames = [item_field.fieldname for item_field in meta.fields]
		self.assertEqual(fieldnames[fieldnames.index("custom_base_colour") - 1], "custom_color")

		base_colour_item = self._new_item("TEST-BASE-COLOUR-LINK-ITEM", "Base Colour")
		base_colour_item.insert(ignore_permissions=True)
		base_colour = frappe.get_doc(
			{
				"doctype": "Base Colour",
				"colour_name": base_colour_item.name,
				"weightage": 5,
			}
		).insert(ignore_permissions=True)

		selected = self._new_item("TEST-ITEM-WITH-BASE-COLOUR", "Base Colour")
		selected.custom_base_colour = base_colour.name
		selected.insert(ignore_permissions=True)
		refreshed = frappe.get_doc("Item", selected.name)
		self.assertEqual(refreshed.custom_base_colour, base_colour.name)

		without_selection = self._new_item("TEST-ITEM-WITHOUT-BASE-COLOUR", "Base Colour")
		without_selection.insert(ignore_permissions=True)
		self.assertFalse(frappe.get_value("Item", without_selection.name, "custom_base_colour"))

	def test_wood_grain_item_does_not_require_base_shade(self):
		item = self._new_item("TEST-WOOD-GRAIN-WITHOUT-SHADE", "Products")
		item.custom_size = "TEST-ITEM-SIZE"
		item.custom_color = "TEST-ITEM-COLOR"
		item.custom_product_category = "SS"
		item.custom_product_type_design_category = "Wood Grain"
		item.custom_type_finish = "TEST-ITEM-FINISH"
		item.custom_base_colour_printing = "Yes"
		item.custom_1st_design_print = "TEST-DESIGN-1"
		item.custom_2nd_design_print = "TEST-DESIGN-2"
		item.gst_hsn_code = "39169090"
		item.insert(ignore_permissions=True)

		self.assertFalse(hasattr(item, "custom_base_shade"))

	@staticmethod
	def _new_item(item_code, item_group):
		return frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"item_group": item_group,
				"is_sales_item": 0,
				"stock_uom": "Nos",
			}
		)
