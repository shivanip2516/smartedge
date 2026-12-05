"""Ensure Item has the optional Base Colour master link."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	if not frappe.db.exists("DocType", "Item") or not frappe.db.exists("DocType", "Base Colour"):
		return

	create_custom_fields(
		{
			"Item": [
				{
					"fieldname": "custom_base_colour",
					"fieldtype": "Link",
					"label": "Base Colour",
					"options": "Base Colour",
					"insert_after": "custom_color",
					"reqd": 0,
					"read_only": 0,
					"module": "smart_edge_custom",
				}
			]
		},
		update=True,
	)
	frappe.clear_cache(doctype="Item")
