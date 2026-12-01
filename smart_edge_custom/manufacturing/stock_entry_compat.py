"""Compatibility validation for ERPNext Stock Entry type requirements."""

import frappe


def ensure_stock_entry_type(doc, method=None):
	"""Populate the ERPNext type field from purpose when the field is required.

	ERPNext's generic test/master-item opening-stock helper sets ``purpose`` but
	not the newer mandatory ``stock_entry_type`` field. This keeps the existing
	Stock Entry semantics while allowing both old and new ERPNext schemas.
	"""
	if not doc.meta.has_field("stock_entry_type") or doc.get("stock_entry_type"):
		return
	purpose = doc.get("purpose")
	if purpose and frappe.db.exists("Stock Entry Type", purpose):
		doc.stock_entry_type = purpose
