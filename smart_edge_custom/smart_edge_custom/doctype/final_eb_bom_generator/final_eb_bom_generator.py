import frappe
from frappe import _
from frappe.model.document import Document

from smart_edge_custom.manufacturing.final_bom_generator import (
	apply_item_configuration_defaults,
	apply_process_defaults,
	apply_preview_to_doc,
	calculate_bom_preview,
	get_generator_lifecycle_status,
	validate_existing_base_roll_selection,
	send_generator_to_planning,
	validate_stock_posting_mode,
	validate_prepared_item,
	uses_existing_base_roll_stock,
	uses_multiple_base_roll_stock,
	validate_multi_product_configuration,
	validate_multi_product_base_roll_selection,
)


class FinalEBBOMGenerator(Document):
	def before_validate(self):
		if not self.production_status:
			self.production_status = get_generator_lifecycle_status(self)
		if not self.stock_posting_mode:
			# New generators opt into physical WIP.  Existing documents retain
			# their persisted mode and are never retroactively converted.
			self.stock_posting_mode = "Physical WIP"

	def before_insert(self):
		if not self.company:
			self.company = (
				frappe.defaults.get_user_default("Company")
				or frappe.db.get_single_value("Global Defaults", "default_company")
			)

	def validate(self):
		validate_stock_posting_mode(self)
		self.priority = self.priority or "Normal"
		if uses_multiple_base_roll_stock(self):
			validate_multi_product_configuration(self)
			selected_meters = validate_multi_product_base_roll_selection(self)
			self.production_quantity = selected_meters
			return
		self.validate_initial_material_configuration()
		if not uses_existing_base_roll_stock(self):
			validate_prepared_item(self.compound_item, "Compounds", _("Compound Item"))
		validate_prepared_item(self.base_colour_item, "Base Colour", _("Base Colour Item"))
		if uses_existing_base_roll_stock(self):
			validate_existing_base_roll_selection(self)
		apply_item_configuration_defaults(self)
		apply_process_defaults(self)
		from smart_edge_custom.manufacturing.quantity import is_meter_uom, round_meter_quantity
		if is_meter_uom(self.get("stock_uom")) and self.get("production_quantity") is not None:
			self.production_quantity = round_meter_quantity(self.production_quantity)
		if self.finished_item and not self.source_warehouse:
			self.source_warehouse = get_default_source_warehouse(self.finished_item, self.company)

		if self.finished_item:
			preserved_operation_preview = None
			if self.get("operation_preview_customized") and self.get("operation_preview") and not self.get("_refresh_route"):
				preserved_operation_preview = [row.as_dict() for row in self.get("operation_preview")]
			preview = calculate_bom_preview(self.as_dict())
			apply_preview_to_doc(self, preview)
			if preserved_operation_preview is not None:
				self.set("operation_preview", [])
				for row in preserved_operation_preview:
					self.append("operation_preview", row)
			for sequence, row in enumerate(self.get("operation_preview") or [], start=1):
				row.sequence = sequence
			# Persist the route-snapshot invariant for existing documents. This
			# repairs older records whose client-side remove/add event never saved
			# the customization marker, without rebuilding their operation rows.
			if not self.is_new() and self.get("operation_preview") and not self.get("_refresh_route"):
				self.operation_preview_customized = 1

	def validate_initial_material_configuration(self):
		"""Keep manual creation strict while allowing Sales Order plans to start unconfigured."""
		if self.sales_order or uses_existing_base_roll_stock(self):
			return

		for fieldname, label in (
			("compound_item", "Compound Item"),
			("base_colour_item", "Base Colour Item"),
		):
			if not self.get(fieldname):
				frappe.throw(_("{0} is required.").format(label))

	def on_update(self):
		from smart_edge_custom.manufacturing.planning import update_generator_planning_status

		update_generator_planning_status(self.name)
		if self.has_value_changed("priority"):
			sync_planning_priority(self.name, self.priority)

	@frappe.whitelist()
	def preview_bom(self):
		preview = calculate_bom_preview(self.as_dict())
		apply_preview_to_doc(self, preview)
		return preview

	@frappe.whitelist()
	def send_to_planning(self):
		return send_generator_to_planning(self)


def get_default_source_warehouse(item_code, company=None):
	if not item_code:
		return None

	filters = {"parent": item_code}
	if company:
		filters["company"] = company

	return frappe.db.get_value("Item Default", filters, "default_warehouse")


def sync_planning_priority(production, priority=None):
	"""Keep all active planning entries aligned with their generator priority."""
	priority = priority or "Normal"
	entries = frappe.get_all(
		"SmartEdge Production Plan Entry",
		filters={"final_eb_bom_generator": production, "status": ["!=", "Cancelled"]},
		fields=["name", "priority"],
		limit_page_length=500,
	)
	for entry in entries:
		if (entry.priority or "Normal") != priority:
			frappe.db.set_value(
				"SmartEdge Production Plan Entry",
				entry.name,
				"priority",
				priority,
				update_modified=False,
			)
