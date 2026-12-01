import frappe
from frappe import _
from frappe.model.document import Document

from smart_edge_custom.manufacturing.final_bom_generator import (
	apply_item_configuration_defaults,
	apply_process_defaults,
	apply_preview_to_doc,
	calculate_bom_preview,
	get_generator_lifecycle_status,
	send_generator_to_planning,
	validate_stock_posting_mode,
	validate_prepared_item,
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
		self.validate_barcode_receiving_mode()
		self.priority = self.priority or "Normal"
		self.validate_initial_material_configuration()
		validate_prepared_item(self.compound_item, "Compounds", _("Compound Item"))
		validate_prepared_item(self.base_colour_item, "Base Colour", _("Base Colour Item"))
		apply_item_configuration_defaults(self)
		apply_process_defaults(self)
		from smart_edge_custom.manufacturing.quantity import is_meter_uom, round_meter_quantity
		if is_meter_uom(self.get("stock_uom")) and self.get("production_quantity") is not None:
			self.production_quantity = round_meter_quantity(self.production_quantity)
		if self.finished_item and not self.source_warehouse:
			self.source_warehouse = get_default_source_warehouse(self.finished_item, self.company)

		if self.finished_item:
			preview = calculate_bom_preview(self.as_dict())
			apply_preview_to_doc(self, preview)

	def validate_barcode_receiving_mode(self):
		"""Lock the opt-in mode after the generator is released for planning."""
		if self.is_new() or not self.has_value_changed("barcode_receiving_mode"):
			return
		if get_generator_lifecycle_status(self) not in (None, "", "Draft"):
			frappe.throw(_("Barcode Receiving Mode is locked after production planning release."))

	def validate_initial_material_configuration(self):
		"""Keep manual creation strict while allowing Sales Order plans to start unconfigured."""
		if self.sales_order:
			return

		for fieldname, label in (
			("compound_item", "Compound Item"),
			("base_colour_item", "Base Colour Item"),
		):
			if not self.get(fieldname):
				frappe.throw(_("{0} is required.").format(label))

	def on_update(self):
		from smart_edge_custom.manufacturing.material_production import refresh_material_readiness
		from smart_edge_custom.manufacturing.final_bom_generator import get_bom_generator_status
		from smart_edge_custom.manufacturing.planning import set_generator_status

		refresh_material_readiness(self.name)
		set_generator_status(self.name, get_bom_generator_status(self))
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
