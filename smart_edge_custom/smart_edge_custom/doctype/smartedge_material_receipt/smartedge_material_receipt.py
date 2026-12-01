"""Immutable operational receipt record for barcode workstation receiving."""

import frappe
from frappe import _
from frappe.model.document import Document


class SmartEdgeMaterialReceipt(Document):
	def validate(self):
		if not self.is_new():
			for field in self.meta.fields:
				if field.fieldname and self.has_value_changed(field.fieldname):
					frappe.throw(_("SmartEdge Material Receipt is immutable after creation."))

		if self.received_quantity <= 0:
			frappe.throw(_("Received quantity must be positive."))
		if not self.operation_output_identity or not self.unique_physical_identity:
			frappe.throw(_("Receipt requires immutable physical and operation-output identities."))
