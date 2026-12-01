import frappe
from frappe import _


class SmartEdgeMaterialAllocation(frappe.model.document.Document):
	IMMUTABLE_FIELDS = (
		"production", "destination_plan_entry", "destination_operation_row", "destination_workstation",
		"source_production_job", "source_production_lot", "source_operation_row", "smart_edge_roll",
		"non_roll_production_lot", "unique_physical_identity", "operation_output_identity", "quantity", "uom",
		"production_job", "idempotency_key",
	)

	def before_insert(self):
		if self.status not in (None, "", "Planned"):
			frappe.throw(_("A new material allocation must start in Planned status."))
		if not self.destination_plan_entry or not self.operation_output_identity or not self.unique_physical_identity:
			frappe.throw(_("Material allocation requires a destination and immutable source identities."))
		from smart_edge_custom.manufacturing.material_allocation import (
			_identity_balance, _destination, barcode_downstream_entry,
		)
		destination = _destination(self.destination_plan_entry)
		if not barcode_downstream_entry(destination):
			frappe.throw(_("Material allocation is only available for a barcode-enabled downstream operation."))
		if not frappe.db.exists("SmartEdge Material Receipt", {
			"destination_plan_entry": destination.name,
			"operation_output_identity": self.operation_output_identity,
			"unique_physical_identity": self.unique_physical_identity,
		}):
			frappe.throw(_("Cannot create an allocation without a matching confirmed material receipt."))
		balance = _identity_balance(destination, self.operation_output_identity, for_update=True)
		if self.quantity is None or self.quantity <= 0 or self.quantity > balance["available_quantity"] + 0.000001:
			frappe.throw(_("Allocation quantity exceeds the confirmed receipt balance."))

	def before_save(self):
		if self.is_new():
			return
		previous = self.get_doc_before_save()
		if previous and any(self.get(fieldname) != previous.get(fieldname) for fieldname in self.IMMUTABLE_FIELDS):
			frappe.throw("Material allocation identity and quantity are immutable.")
		if previous and self.status != previous.status:
			allowed = {
				"Planned": {"Scheduled", "Cancelled"},
				"Scheduled": {"In Process", "Cancelled"},
				"In Process": {"Consumed"},
				"Consumed": set(),
				"Cancelled": set(),
			}
			if self.status not in allowed.get(previous.status, set()):
				frappe.throw(_("Invalid material allocation status transition."))

	def before_delete(self):
		frappe.throw("Material allocations are immutable; cancel the allocation through the lifecycle API.")

