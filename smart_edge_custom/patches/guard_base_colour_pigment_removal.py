"""Block Base Colour recipe schema removal while legacy rows still exist."""

import frappe
from frappe import _


def execute():
	if not frappe.db.exists("DocType", "Base Colour Pigment"):
		return

	count = frappe.db.count("Base Colour Pigment")
	if not count:
		return

	records = frappe.get_all(
		"Base Colour Pigment",
		fields=["name", "parent", "idx", "pigment_item", "uom", "quantity_kg"],
		order_by="parent asc, idx asc",
		limit_page_length=100,
	)
	frappe.throw(
		_(
			"Base Colour Pigment records exist ({0}). Archive or replace these legacy recipes "
			"with approved BOMs before removing the Pigments table: {1}"
		).format(count, ", ".join(row.name for row in records)),
		frappe.ValidationError,
	)
