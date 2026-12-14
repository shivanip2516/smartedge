import frappe
from frappe import _
from frappe.model.document import Document


class SmartEdgeProductionPlanEntry(Document):
	def validate(self):
		if self.is_new() or not self.get("barcode_receiving_config_version"):
			return

		if any(
			self.has_value_changed(fieldname)
			for fieldname in (
				"barcode_receiving_enabled",
				"barcode_receiving_config_source",
				"barcode_receiving_config_version",
			)
		):
			frappe.throw(_("Barcode receiving configuration is locked after planning release."))
