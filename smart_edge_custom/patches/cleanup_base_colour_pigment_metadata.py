"""Remove stale metadata after the guarded Pigments schema migration."""

import frappe


def execute():
	if frappe.db.exists("DocType", "Base Colour Pigment") and not frappe.db.count("Base Colour Pigment"):
		frappe.delete_doc(
			"DocType", "Base Colour Pigment", ignore_permissions=True, force=True, delete_permanently=True
		)

	for custom_field in frappe.get_all(
		"Custom Field", filters={"options": "Base Colour Pigment"}, pluck="name"
	):
		frappe.delete_doc("Custom Field", custom_field, ignore_permissions=True, force=True)

	for setter in frappe.get_all(
		"Property Setter", filters={"value": ["like", "%Base Colour Pigment%"]}, pluck="name"
	):
		frappe.delete_doc("Property Setter", setter, ignore_permissions=True, force=True)

	frappe.clear_cache(doctype="Base Colour")
