"""Remove the retired Base Shade master and its Item link safely."""

import json

import frappe


def execute():
	if not frappe.db.exists("DocType", "Base Shade"):
		return

	if frappe.db.count("Base Shade"):
		frappe.throw(
			"Base Shade records exist. Review or migrate that business data before removing the Base Shade DocType."
		)

	frappe.db.delete("Workspace Link", {"link_to": "Base Shade"})
	remove_item_field_order_reference()

	for custom_field in ("Item-custom_base_shade", "Item-base_shade"):
		if not frappe.db.exists("Custom Field", custom_field):
			continue
		frappe.delete_doc(
			"Custom Field",
			custom_field,
			force=True,
			for_reload=True,
			ignore_permissions=True,
		)

	frappe.delete_doc("DocType", "Base Shade", force=True, for_reload=True, ignore_permissions=True)
	frappe.clear_cache(doctype="Item")


def remove_item_field_order_reference():
	property_setter = frappe.db.get_value(
		"Property Setter",
		{
			"doc_type": "Item",
			"doctype_or_field": "DocType",
			"property": "field_order",
		},
		["name", "value"],
		as_dict=True,
	)
	if not property_setter or not property_setter.value:
		return

	try:
		field_order = json.loads(property_setter.value)
	except (TypeError, ValueError):
		return

	if "custom_base_shade" not in field_order:
		return

	frappe.db.set_value(
		"Property Setter",
		property_setter.name,
		"value",
		json.dumps([fieldname for fieldname in field_order if fieldname != "custom_base_shade"]),
	)
