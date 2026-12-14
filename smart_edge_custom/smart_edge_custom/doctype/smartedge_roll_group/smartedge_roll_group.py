import frappe
from frappe import _
from frappe.model.document import Document


class SmartEdgeRollGroup(Document):
	def before_insert(self):
		if not getattr(self.flags, "smartedge_group_internal", False):
			frappe.throw(_("Roll Groups are created by the controlled production completion workflow."))

	def validate(self):
		if self.is_new() or getattr(self.flags, "smartedge_group_internal", False):
			return
		previous = frappe.db.get_value(
			self.doctype,
			self.name,
			[
				"source_production_job", "source_batch", "final_eb_bom_generator", "finished_item", "roll_size_meter",
				"route_operation_reference", "workstation", "warehouse", "company",
				"stock_ownership", "grouping_key", "group_status", "batch_context",
			"physical_roll_count", "total_meter", "current_roll_count", "current_meter", "eligible_roll_count", "eligible_meter",
			"stock_posting_mode", "original_roll_count", "original_meter", "awaiting_receipt_roll_count",
			"awaiting_receipt_meter", "received_roll_count", "received_meter", "available_roll_count",
			"available_meter", "allocated_roll_count", "allocated_meter", "in_process_roll_count",
			"in_process_meter", "consumed_roll_count", "consumed_meter", "qc_held_roll_count",
			"qc_held_meter", "rejected_roll_count", "rejected_meter", "rework_roll_count", "rework_meter",
			"packed_roll_count", "packed_meter", "availability_note", "last_reconciled",
			],
			as_dict=True,
		)
		managed_fields = set(previous or {}) | {
			"source_production_job", "source_batch", "group_status", "batch_context", "physical_roll_count", "total_meter", "current_roll_count", "current_meter",
			"eligible_roll_count", "eligible_meter", "last_reconciled",
			"stock_posting_mode", "original_roll_count", "original_meter", "awaiting_receipt_roll_count",
			"awaiting_receipt_meter", "received_roll_count", "received_meter", "available_roll_count",
			"available_meter", "allocated_roll_count", "allocated_meter", "in_process_roll_count",
			"in_process_meter", "consumed_roll_count", "consumed_meter", "qc_held_roll_count",
			"qc_held_meter", "rejected_roll_count", "rejected_meter", "rework_roll_count", "rework_meter",
			"packed_roll_count", "packed_meter", "availability_note",
		}
		if previous and any(self.get(fieldname) != previous.get(fieldname) for fieldname in managed_fields):
			frappe.throw(_("Roll Group identity is controlled by the production workflow."))
