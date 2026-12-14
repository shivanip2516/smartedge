"""Production and size grouped views over authoritative SmartEdge Rolls.

Grouped Roll Masters are projections only.  Individual ``SmartEdge Roll``
documents, ERPNext stock, and the existing operation ledgers remain the
authorities for physical identity, quantity, and inventory.
"""

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime


GROUP = "SmartEdge Roll Group"
ROLL = "SmartEdge Roll"

# These are the quantity fields that are persisted on SmartEdge Roll Group.
# ``total_physical_*`` values are intentionally response-only summaries; they
# are not fields on the projection DocType and must never reach db.set_value().
PERSISTED_GROUP_QUANTITY_FIELDS = frozenset(
	{
		"original_roll_count", "original_meter", "current_roll_count", "current_meter",
		"eligible_roll_count", "eligible_meter", "awaiting_receipt_roll_count", "awaiting_receipt_meter",
		"received_roll_count", "received_meter", "available_roll_count", "available_meter",
		"allocated_roll_count", "allocated_meter", "in_process_roll_count", "in_process_meter",
		"consumed_roll_count", "consumed_meter", "qc_held_roll_count", "qc_held_meter",
		"rejected_roll_count", "rejected_meter", "rework_roll_count", "rework_meter",
		"packed_roll_count", "packed_meter",
	}
)


def grouped_roll_master_enabled():
	"""Return the grouped Roll Master feature flag.

	Sites may explicitly set the flag to ``0`` during a controlled rollback,
	but an unset value must not silently leave newly-created Rolls ungrouped.
	"""
	return cint(frappe.conf.get("smartedge_grouped_roll_master", 1)) == 1


def _effective_warehouse(roll):
	return roll.get("destination_warehouse") or roll.get("source_warehouse") or ""


def _completion_history_event(entry):
	"""Map roll-operation completion to an allowed history event."""
	category = str(entry.get("planning_category") or "").strip().lower()
	operation = str(entry.get("operation") or "").strip().lower()
	if category == "packing" or "pack" in operation:
		return "Packing Completed"
	return "Released"


def _roll_context(roll):
	job = frappe.db.get_value(
		"SmartEdge Production Job",
		roll.source_production_job,
		["final_eb_bom_generator", "company", "workstation"],
		as_dict=True,
	)
	if not job or not job.final_eb_bom_generator:
		frappe.throw(_("Roll {0} has no valid production context.").format(roll.name))
	entry = frappe.db.get_value(
		"SmartEdge Production Plan Entry",
		roll.source_plan_entry,
		["operation_row", "operation", "workstation"],
		as_dict=True,
	) or frappe._dict()
	generator = frappe.db.get_value(
		"Final EB BOM Generator",
		job.final_eb_bom_generator,
		["finished_item", "finished_item_name", "company", "stock_posting_mode"],
		as_dict=True,
	) or frappe._dict()
	finished_item = roll.finished_item or generator.finished_item
	item_name = generator.finished_item_name or frappe.db.get_value("Item", finished_item, "item_name") or finished_item
	operation_reference = roll.get("current_route_operation_reference") or entry.operation_row or roll.source_plan_entry
	workstation = roll.get("current_workstation") or entry.workstation or job.workstation or ""
	warehouse = roll.get("current_warehouse") or _effective_warehouse(roll)
	company = job.company or generator.company or ""
	roll_size = int(flt(roll.current_meter_quantity))
	if roll_size <= 0:
		frappe.throw(_("Roll {0} must have a positive whole-meter quantity.").format(roll.name))
	return {
		"source_production_job": roll.source_production_job,
		"final_eb_bom_generator": job.final_eb_bom_generator,
		"finished_item": finished_item,
		"item_name": item_name,
		"business_barcode": None,
		"roll_size_meter": roll_size,
		"current_operation": roll.get("current_operation") or roll.source_operation or entry.operation,
		"route_operation_reference": operation_reference,
		"workstation": workstation,
		"warehouse": warehouse,
		"company": company,
		# Stock ownership is deliberately conservative in Phase 2.  Groups do
		# not merge across company or warehouse contexts; Batch references are
		# retained as a JSON list on the projection for auditability.
		"stock_ownership": "|".join((company, warehouse)),
		"stock_posting_mode": generator.stock_posting_mode or "Legacy Non-Stock",
		"source_batch": roll.get("source_batch") or "",
	}


def make_grouping_key(context):
	"""Create a deterministic, collision-safe key from immutable context."""
	parts = [
		context.get("source_production_job"),
		context.get("final_eb_bom_generator"),
		context.get("finished_item"),
		context.get("roll_size_meter"),
		context.get("route_operation_reference"),
		context.get("workstation"),
		context.get("warehouse"),
		context.get("company"),
		context.get("stock_ownership"),
		context.get("stock_posting_mode"),
		context.get("source_batch"),
	]
	canonical = json.dumps([str(value or "") for value in parts], ensure_ascii=True, separators=(",", ":"))
	return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _group_name(grouping_key):
	return frappe.db.get_value(GROUP, {"grouping_key": grouping_key}, "name")


def _new_group(context, grouping_key):
	doc = frappe.new_doc(GROUP)
	doc.naming_series = "SE-RGRP-.#####"
	for fieldname in (
		"source_production_job", "source_batch", "final_eb_bom_generator", "finished_item", "item_name", "business_barcode", "roll_size_meter",
		"current_operation", "route_operation_reference", "workstation", "warehouse",
		"company", "stock_ownership", "stock_posting_mode",
	):
		doc.set(fieldname, context.get(fieldname))
	doc.grouping_key = grouping_key
	doc.group_status = "Active"
	doc.flags.smartedge_group_internal = True
	doc.insert(ignore_permissions=True)
	return doc.name


def _compatible_roll_group(roll, context, existing_group):
	if not existing_group:
		return
	for fieldname in (
		"final_eb_bom_generator", "finished_item", "roll_size_meter",
		"route_operation_reference", "workstation", "warehouse", "company", "stock_ownership",
		"stock_posting_mode",
	):
		if fieldname == "roll_size_meter":
			compatible = abs(flt(existing_group.get(fieldname)) - flt(context.get(fieldname))) <= 0.000001
		else:
			compatible = str(existing_group.get(fieldname) or "") == str(context.get(fieldname) or "")
		if not compatible:
			frappe.throw(_("Roll {0} cannot be assigned to incompatible Roll Group {1}.").format(roll.name, existing_group.name))
	if roll.get("source_batch") and existing_group.get("batch_context"):
		try:
			batches = set(json.loads(existing_group.batch_context or "[]"))
		except (TypeError, ValueError):
			batches = set()
		if batches and roll.source_batch not in batches:
			frappe.throw(_("Roll {0} cannot be assigned across Batch context in Roll Group {1}.").format(roll.name, existing_group.name))


def _group_quantity_summary(group_name):
	"""Calculate operational quantities from physical Rolls and lifecycle evidence.

	This is deliberately a projection: Stock Ledger/Batch evidence remains the
	authority for warehouse quantity and valuation. Receipt and allocation rows
	are deduplicated by physical Roll so continuation rows cannot inflate totals.
	"""
	rolls = frappe.get_all(
		ROLL,
		filters={"current_roll_group": group_name},
		fields=["name", "original_meter_quantity", "current_meter_quantity", "qc_status", "process_status", "packing_status", "operation_output_identity", "source_batch", "source_plan_entry", "reserved_for_plan_entry", "reserved_for_production_job"],
		order_by="roll_sequence asc, name asc",
		limit_page_length=10000,
	)
	if not rolls:
		return {
			"original_roll_count": 0, "original_meter": 0, "current_roll_count": 0, "current_meter": 0,
			"awaiting_receipt_roll_count": 0, "awaiting_receipt_meter": 0, "received_roll_count": 0, "received_meter": 0,
			"available_roll_count": 0, "available_meter": 0, "allocated_roll_count": 0, "allocated_meter": 0,
			"in_process_roll_count": 0, "in_process_meter": 0, "consumed_roll_count": 0, "consumed_meter": 0,
			"qc_held_roll_count": 0, "qc_held_meter": 0, "rejected_roll_count": 0, "rejected_meter": 0,
			"rework_roll_count": 0, "rework_meter": 0, "packed_roll_count": 0, "packed_meter": 0,
			"total_physical_roll_count": 0, "total_physical_meter": 0,
		}
	names = [row.name for row in rolls]
	receipts = frappe.get_all(
		"SmartEdge Material Receipt",
		filters={"smart_edge_roll": ["in", names], "receipt_status": "Received"},
		fields=["smart_edge_roll", "unique_physical_identity", "received_quantity"],
		limit_page_length=10000,
	)
	current_identities = {row.name: row.operation_output_identity for row in rolls}
	receipt_required = {}
	for roll in rolls:
		# Historical Roll fixtures may not have a source plan entry. Preserve
		# their receipt projection until the requirement can be resolved; real
		# production Rolls always carry the source plan and use the explicit flag.
		receipt_required[roll.name] = True
		if not roll.source_plan_entry:
			continue
		generator = frappe.db.get_value(
			"SmartEdge Production Plan Entry", roll.source_plan_entry, "final_eb_bom_generator"
		)
		if generator:
			from smart_edge_custom.manufacturing.barcode import barcode_receiving_enabled_for_entry
			from smart_edge_custom.manufacturing.planning import get_next_mandatory_entry
			source_entry = frappe.get_doc("SmartEdge Production Plan Entry", roll.source_plan_entry)
			destination_entry = get_next_mandatory_entry(source_entry) or source_entry
			receipt_required[roll.name] = barcode_receiving_enabled_for_entry(destination_entry)
	received_rolls = {
		row.smart_edge_roll for row in receipts
		if row.smart_edge_roll and row.operation_output_identity == current_identities.get(row.smart_edge_roll)
	}
	allocations = frappe.get_all(
		"SmartEdge Material Allocation",
		filters={"smart_edge_roll": ["in", names], "status": ["!=", "Cancelled"]},
		fields=["smart_edge_roll", "quantity", "status", "operation_output_identity"],
		limit_page_length=10000,
	)
	allocations_by_roll = {}
	for row in allocations:
		if row.smart_edge_roll and row.operation_output_identity == current_identities.get(row.smart_edge_roll):
			allocations_by_roll.setdefault(row.smart_edge_roll, []).append(row)

	def add(result, key, quantity):
		result[f"{key}_roll_count"] += 1
		result[f"{key}_meter"] += quantity

	result = {
		"original_roll_count": len(rolls),
		"original_meter": sum(flt(row.original_meter_quantity) for row in rolls),
		"current_roll_count": len(rolls),
		"current_meter": sum(flt(row.current_meter_quantity) for row in rolls),
		"awaiting_receipt_roll_count": 0, "awaiting_receipt_meter": 0,
		"received_roll_count": 0, "received_meter": 0,
		"available_roll_count": 0, "available_meter": 0,
		"allocated_roll_count": 0, "allocated_meter": 0,
		"in_process_roll_count": 0, "in_process_meter": 0,
		"consumed_roll_count": 0, "consumed_meter": 0,
		"qc_held_roll_count": 0, "qc_held_meter": 0,
		"rejected_roll_count": 0, "rejected_meter": 0,
		"rework_roll_count": 0, "rework_meter": 0,
			"packed_roll_count": 0, "packed_meter": 0,
		"total_physical_roll_count": len(rolls),
		"total_physical_meter": sum(flt(row.current_meter_quantity) for row in rolls),
	}
	for roll in rolls:
		quantity = max(flt(roll.current_meter_quantity), 0)
		rows = allocations_by_roll.get(roll.name, [])
		statuses = {row.status for row in rows}
		if receipt_required.get(roll.name) and roll.name in received_rolls:
			add(result, "received", quantity)
		elif receipt_required.get(roll.name):
			add(result, "awaiting_receipt", quantity)

		# Exactly one current-stock bucket is assigned to each physical Roll.
		# Historical consumed/packed values remain separate and are never added
		# to current stock totals.
		if roll.qc_status == "Rejected" or roll.process_status == "Rejected":
			add(result, "rejected", quantity)
		elif roll.qc_status == "Rework Required" or roll.process_status in {"In Rework", "Awaiting Re-QC"}:
			add(result, "rework", quantity)
		elif roll.qc_status == "Pending" or roll.process_status == "Available for QC":
			add(result, "qc_held", quantity)
		elif roll.process_status == "Packed" or roll.packing_status == "Packed":
			add(result, "packed", quantity)
		elif "In Process" in statuses or roll.process_status == "In Process":
			add(result, "in_process", quantity)
		elif rows or roll.reserved_for_plan_entry or roll.reserved_for_production_job:
			add(result, "allocated", quantity)
		elif (
			roll.qc_status == "Passed"
			and roll.process_status == "Available for Packing"
			and roll.packing_status == "Available"
			and quantity > 0
		):
			add(result, "available", quantity)
		if any(row.status == "Consumed" for row in rows):
			add(result, "consumed", quantity)
	return result


def reconcile_group(group_name):
	"""Rebuild projection quantities from physical Rolls and lifecycle evidence."""
	rolls = frappe.get_all(
		ROLL,
		filters={"current_roll_group": group_name},
		fields=["name", "current_meter_quantity", "qc_status", "process_status", "source_batch"],
		order_by="roll_sequence asc, name asc",
		limit_page_length=10000,
	)
	physical_count = len(rolls)
	total_meter = sum(flt(row.current_meter_quantity) for row in rolls)
	eligible = [
		row for row in rolls
		if flt(row.current_meter_quantity) > 0
		and row.qc_status != "Rejected"
		and row.process_status != "Rejected"
	]
	values = {
		"physical_roll_count": physical_count,
		"total_meter": total_meter,
		"eligible_roll_count": len(eligible),
		"eligible_meter": sum(flt(row.current_meter_quantity) for row in eligible),
		"batch_context": json.dumps(sorted({row.source_batch for row in rolls if row.source_batch}), separators=(",", ":")),
		"group_status": "Active" if physical_count else "Empty",
		"last_reconciled": now_datetime(),
	}
	# The summary endpoint intentionally exposes calculated-only totals as well
	# as persisted projection quantities. Keep those response properties out of
	# the SQL UPDATE so a new summary key cannot become an unknown DB column.
	values.update(
		{
			fieldname: value
			for fieldname, value in _group_quantity_summary(group_name).items()
			if fieldname in PERSISTED_GROUP_QUANTITY_FIELDS
		}
	)
	values["availability_note"] = "Operational Roll projection from receipt/allocation evidence; not Stock Ledger quantity. Phase 5 route regrouping is pending."
	frappe.db.set_value(GROUP, group_name, values, update_modified=False)
	return values


@frappe.whitelist()
def get_group_quantity_summary(group_name):
	"""Return read-only operational quantities for one Roll Group."""
	group = frappe.get_doc(GROUP, group_name)
	group.check_permission("read")
	return _group_quantity_summary(group.name)


@frappe.whitelist()
def get_base_roll_stock_availability(
	custom_size=None,
	base_colour_item=None,
	selected_finished_items=None,
	company=None,
	source_warehouse=None,
):
	"""Return informational, physical-roll Base Roll availability.

	This deliberately does not use the source Finished Item or Production Job as
	matching keys.  It also does not require downstream Material Receipt: that
	workflow is operational/barcode evidence, while QC-passed reusable inventory
	is determined from the physical Roll lifecycle and active allocations.
	"""
	try:
		selected_finished_items = frappe.parse_json(selected_finished_items) if isinstance(selected_finished_items, str) else selected_finished_items
	except (TypeError, ValueError):
		selected_finished_items = []
	selected_finished_items = [str(item).strip() for item in (selected_finished_items or []) if str(item).strip()]
	multi_product = bool(selected_finished_items)
	if multi_product:
		from smart_edge_custom.manufacturing.final_bom_generator import get_finished_item_configuration
		configurations = []
		for item_code in dict.fromkeys(selected_finished_items):
			config = get_finished_item_configuration(item_code)
			if config.get("base_colour_item") and config["base_colour_item"] != base_colour_item:
				return {
					"available_roll_count": 0,
					"available_meter": 0,
					"groups": [],
					"message": _("The selected Finished Products do not share the selected Base Colour."),
				}
			configurations.append(config)
		if not configurations:
			return {"available_roll_count": 0, "available_meter": 0, "groups": [], "message": _("Select at least one Finished Product to check Base Roll stock.")}
		sizes = sorted({config.get("custom_size") for config in configurations if config.get("custom_size")})
		if not sizes or not base_colour_item:
			return {"available_roll_count": 0, "available_meter": 0, "groups": [], "message": _("Finished Product sizes and a common Base Colour are required to check Base Roll stock.")}
	else:
		sizes = [custom_size] if custom_size else []
	if not base_colour_item or not sizes:
		return {
			"available_roll_count": 0,
			"available_meter": 0,
			"groups": [],
			"message": _("Size and Base Colour are required to check Base Roll stock."),
		}

	base_colour_reference = frappe.db.get_value(
		"Base Colour", {"colour_name": base_colour_item}, "name"
	) or base_colour_item
	matching_items = frappe.get_all(
		"Item",
		filters={
			"custom_size": ["in", sizes],
			"custom_base_colour": base_colour_reference,
			"disabled": 0,
		},
		pluck="name",
		limit_page_length=10000,
	)
	if not matching_items:
		return {"available_roll_count": 0, "available_meter": 0, "groups": [], "message": None}

	rolls = frappe.get_all(
		ROLL,
		filters={"finished_item": ["in", matching_items]},
		fields=[
			"name", "finished_item", "current_roll_group", "current_meter_quantity", "qc_status",
			"process_status", "packing_status", "operation_output_identity",
			"reserved_for_plan_entry", "current_warehouse", "source_warehouse",
			"source_production_job", "source_plan_entry", "current_route_operation_reference",
			"current_operation", "source_batch",
		],
		order_by="roll_sequence asc, name asc",
		limit_page_length=10000,
	)
	if not rolls:
		return {"available_roll_count": 0, "available_meter": 0, "groups": [], "message": None}

	names = [row.name for row in rolls]
	allocations = frappe.get_all(
		"SmartEdge Material Allocation",
		filters={"smart_edge_roll": ["in", names], "status": ["!=", "Cancelled"]},
		fields=["smart_edge_roll", "operation_output_identity"],
		limit_page_length=10000,
	)
	identities = {row.name: row.operation_output_identity for row in rolls}
	allocated = {
		row.smart_edge_roll
		for row in allocations
		if row.smart_edge_roll and row.operation_output_identity == identities.get(row.smart_edge_roll)
	}
	job_names = {row.source_production_job for row in rolls if row.source_production_job}
	job_context = {
		row.name: row
		for row in frappe.get_all(
			"SmartEdge Production Job",
			filters={"name": ["in", list(job_names)]} if job_names else {"name": ""},
			fields=["name", "company", "final_eb_bom_generator"],
		)
	}
	plan_entry_names = {row.source_plan_entry for row in rolls if row.source_plan_entry}
	plan_context = {
		row.name: row
		for row in frappe.get_all(
			"SmartEdge Production Plan Entry",
			filters={"name": ["in", list(plan_entry_names)]} if plan_entry_names else {"name": ""},
			fields=["name", "planning_category", "stock_movement_type", "physical_processing_mode"],
		)
	}
	stock_balance_cache = {}

	def stock_ownership_verified(roll):
		if not multi_product:
			return True
		warehouse = roll.current_warehouse or roll.source_warehouse
		if not warehouse:
			return False
		key = (roll.finished_item, warehouse)
		if key not in stock_balance_cache:
			try:
				from erpnext.stock.utils import get_stock_balance
				stock_balance_cache[key] = flt(get_stock_balance(roll.finished_item, warehouse))
			except Exception:
				stock_balance_cache[key] = 0
		return stock_balance_cache[key] > 0

	eligible = [
		row for row in rolls
		if row.name not in allocated
		and not row.reserved_for_plan_entry
		and row.qc_status == "Passed"
		and row.process_status == "Available for Packing"
		and row.packing_status == "Available"
		and flt(row.current_meter_quantity) > 0
		and row.current_roll_group
		and (
			not multi_product
			or (
				row.source_production_job
				and row.source_plan_entry
				and job_context.get(row.source_production_job)
				and plan_context.get(row.source_plan_entry)
				and plan_context[row.source_plan_entry].planning_category in {"Extrusion", "QC"}
				and (not company or job_context[row.source_production_job].company == company)
			)
		)
		and stock_ownership_verified(row)
	]
	if not eligible:
		return {"available_roll_count": 0, "available_meter": 0, "groups": [], "message": None}

	group_names = sorted({row.current_roll_group for row in eligible})
	groups = frappe.get_all(
		GROUP,
		filters={"name": ["in", group_names], "group_status": ["not in", ["Closed", "Empty"]]},
		fields=["name", "roll_size_meter", "finished_item", "source_production_job", "company", "warehouse"],
		limit_page_length=10000,
	)
	# Roll-level warehouse fields can remain at their WIP origin after a valid
	# QC/packing transition.  The Roll Group is the authoritative stock pool
	# relationship for this availability view, so apply company/warehouse scope
	# against the group rather than rejecting otherwise eligible physical Rolls.
	groups = [
		group
		for group in groups
		if (not company or group.company == company)
		and (not source_warehouse or group.warehouse == source_warehouse)
	]
	group_map = {row.name: row for row in groups}
	by_length = {}
	for roll in eligible:
		if roll.current_roll_group not in group_map:
			continue
		roll_length = flt(roll.current_meter_quantity)
		length_key = f"ROLL-LENGTH-{roll_length:g}"
		entry = by_length.setdefault(
			length_key,
			{
				"available_roll_count": 0,
				"available_meter": 0,
				"eligible_rolls": [],
				"source_groups": {},
				"roll_size_meter": roll_length,
			},
		)
		entry["available_roll_count"] += 1
		entry["available_meter"] += roll_length
		entry["eligible_rolls"].append({
			"name": roll.name,
			"meter": roll_length,
			"roll_group": roll.current_roll_group,
			"current_operation": roll.current_operation,
			"current_route_operation_reference": roll.current_route_operation_reference,
			"qc_status": roll.qc_status,
			"process_status": roll.process_status,
			"packing_status": roll.packing_status,
		})
		source = entry["source_groups"].setdefault(
			roll.current_roll_group,
			{
				"name": roll.current_roll_group,
				"finished_item": group_map[roll.current_roll_group].finished_item,
				"source_production_job": group_map[roll.current_roll_group].source_production_job,
				"company": group_map[roll.current_roll_group].company,
				"warehouse": group_map[roll.current_roll_group].warehouse,
				"available_roll_count": 0,
				"available_meter": 0,
				"rolls": [],
			},
		)
		source["available_roll_count"] += 1
		source["available_meter"] += roll_length
		source["rolls"].append({
			"name": roll.name,
			"meter": roll_length,
			"current_operation": roll.current_operation,
			"current_route_operation_reference": roll.current_route_operation_reference,
		})

	result_groups = []
	for length_key, totals in by_length.items():
		result_groups.append({
			"name": length_key,
			"roll_size_meter": totals.pop("roll_size_meter"),
			"source_groups": sorted(totals.pop("source_groups").values(), key=lambda row: row["name"]),
			**totals,
		})
	result_groups.sort(key=lambda row: row["roll_size_meter"])
	return {
		"available_roll_count": sum(row["available_roll_count"] for row in result_groups),
		"available_meter": sum(row["available_meter"] for row in result_groups),
		"groups": result_groups,
		"required_sizes": sizes,
		"compatible_finished_products": selected_finished_items,
		"base_colour_item": base_colour_item,
		"message": None,
	}


def reserve_existing_base_rolls(plan_entry, selection):
	"""Atomically reserve selected physical rolls for an existing-stock plan.

	This is a planning reservation only: it does not change roll quantity, stock
	ledger, warehouse, or the physical roll identity.  The reservation is kept on
	the physical Roll so the authoritative grouped-stock lookup excludes it until
	the plan is unplanned or cancelled.
	"""
	if not plan_entry:
		frappe.throw(_("An operation is required before existing Base Rolls can be reserved."))
	rows = selection
	if isinstance(rows, str):
		rows = frappe.parse_json(rows)
	if isinstance(rows, dict):
		rows = rows.get("groups") or []
	rows = [row for row in (rows or []) if flt(row.get("selected_roll_count")) > 0]
	if not rows:
		frappe.throw(_("Select at least one Base Roll before sending to planning."))

	# Lock in deterministic order.  A fresh eligibility read is deliberately
	# performed after the lock so concurrent planners cannot reserve the same roll.
	lengths = sorted({flt(row.get("roll_length")) for row in rows if flt(row.get("roll_length")) > 0})
	if not lengths:
		frappe.throw(_("Selected Base Roll lengths are invalid."))
	locked = frappe.db.sql(
		"""
		select name, current_meter_quantity, qc_status, process_status,
		       packing_status, current_roll_group, reserved_for_plan_entry,
		       roll_sequence, creation
		from `tabSmartEdge Roll`
		where current_meter_quantity in %(lengths)s
		order by current_meter_quantity asc, roll_sequence asc, name asc
		for update
		""",
		{"lengths": tuple(lengths)},
		as_dict=True,
	)
	by_length = {}
	for roll in locked:
		if (
			roll.current_meter_quantity
			and not roll.reserved_for_plan_entry
			and roll.qc_status == "Passed"
			and roll.process_status == "Available for Packing"
			and roll.packing_status == "Available"
			and roll.current_roll_group
		):
			by_length.setdefault(flt(roll.current_meter_quantity), []).append(roll)

	reserved = []
	for row in rows:
		length = flt(row.get("roll_length"))
		count = cint(row.get("selected_roll_count"))
		candidates = by_length.get(length, [])
		if len(candidates) < count:
			frappe.throw(
				_("Only {0} unreserved roll(s) of {1} meters remain available; {2} selected.").format(
					len(candidates), cint(length), count
				)
			)
		for roll in candidates[:count]:
			frappe.db.set_value(
				ROLL,
				roll.name,
				"reserved_for_plan_entry",
				plan_entry,
				update_modified=False,
			)
			reserved.append(roll.name)
	return {"plan_entry": plan_entry, "rolls": reserved, "meter_quantity": sum(flt(name and frappe.db.get_value(ROLL, name, "current_meter_quantity")) for name in reserved)}


def release_existing_base_roll_reservation(plan_entry):
	"""Release planning-only existing Base Roll reservations."""
	if not plan_entry:
		return 0
	rows = frappe.get_all(ROLL, filters={"reserved_for_plan_entry": plan_entry}, pluck="name")
	for name in rows:
		frappe.db.set_value(ROLL, name, "reserved_for_plan_entry", None, update_modified=False)
	return len(rows)


def release_existing_base_roll_reservation_on_cancel(doc, method=None):
	"""Document hook for cancelled plan entries."""
	if doc.get("status") == "Cancelled":
		return release_existing_base_roll_reservation(doc.name)
	return 0


def release_existing_base_roll_reservations_for_generator(doc, method=None):
	"""Release reservations when a generator is cancelled."""
	entries = frappe.get_all(
		"SmartEdge Production Plan Entry",
		filters={"final_eb_bom_generator": doc.name},
		pluck="name",
		limit_page_length=10000,
	)
	return sum(release_existing_base_roll_reservation(name) for name in entries)


def prevent_multi_product_parent_cancellation(doc, method=None):
	"""Prevent orphaning linked productions and their roll reservations."""
	if doc.get("base_roll_production_method") != "Utilize Multiple Base Rolls from Stock":
		return
	if frappe.db.exists("Final EB BOM Generator", {"multi_product_parent": doc.name}):
		frappe.throw(
			_("Cancel the linked Finished Product productions before cancelling this multi-product parent."),
			title=_("Linked Productions Exist"),
		)


def regroup_rolls_after_operation(production_job, entry, roll_outputs=None):
	"""Move completed physical Rolls to operation-specific compatible groups."""
	if not grouped_roll_master_enabled():
		return []
	job_name = production_job.name if hasattr(production_job, "name") else production_job
	job = production_job if hasattr(production_job, "get") else frappe.get_doc("SmartEdge Production Job", job_name)
	entry_doc = entry if hasattr(entry, "get") else frappe.get_doc("SmartEdge Production Plan Entry", entry)
	from smart_edge_custom.manufacturing.material_allocation import _allocation_rows
	rows = [row for row in _allocation_rows(entry_doc.name) if row.status == "Consumed" and row.production_job == job_name and row.smart_edge_roll]
	roll_names = sorted({row.smart_edge_roll for row in rows})
	if not roll_names:
		# Existing Base Roll planning reserves the physical Rolls directly on the
		# first plan entry; it intentionally does not create a material-allocation
		# row for a source that is already manufactured.  Consume that reservation
		# at the same completion boundary so regrouping and retries remain
		# operation-specific and do not leave stale planning locks.
		roll_names = frappe.get_all(
			ROLL,
			filters={
				"reserved_for_plan_entry": entry_doc.name,
				"reserved_for_production_job": ["in", [job_name, ""]],
			},
			pluck="name",
			limit_page_length=10000,
		)
		if not roll_names:
			roll_names = frappe.get_all(
				ROLL,
				filters={"reserved_for_plan_entry": entry_doc.name},
				pluck="name",
				limit_page_length=10000,
			)
	if not roll_names:
		return []
	outputs = roll_outputs or {}
	if isinstance(outputs, str):
		outputs = frappe.parse_json(outputs)
	outputs = {str(key): value for key, value in (outputs or {}).items()}
	for name in roll_names:
		frappe.db.sql("select name from `tabSmartEdge Roll` where name=%s for update", (name,))
	rolls = [frappe.get_doc(ROLL, name) for name in roll_names]
	current_total = sum(flt(roll.current_meter_quantity) for roll in rolls)
	job_output = flt(job.get("good_qty") or job.get("actual_qty_meter"))
	if not outputs and len(rolls) == 1 and job_output > 0:
		outputs = {rolls[0].name: job_output}
	if outputs:
		unknown = set(outputs) - set(roll_names)
		if unknown:
			frappe.throw(_("Output quantities include Rolls not consumed by Production Job {0}.").format(job_name))
		if len(rolls) > 1 and abs(sum(flt(value) for value in outputs.values()) - job_output) > 0.000001:
			frappe.throw(_("Per-Roll output quantities must equal the completed Production Job output."))
	if not outputs and job_output > 0 and abs(job_output - current_total) > 0.000001:
		frappe.throw(_("A quantity-changing completion affecting multiple Rolls requires per-Roll output quantities."))
	changed = []
	from smart_edge_custom.manufacturing.production_lot import is_qc_operation
	from smart_edge_custom.manufacturing.planning import get_next_mandatory_entry
	next_entry = get_next_mandatory_entry(entry_doc)
	next_requires_qc = bool(next_entry and is_qc_operation(next_entry))
	for roll in rolls:
		previous_group = roll.get("current_roll_group")
		previous_status = roll.process_status
		previous_quantity = flt(roll.current_meter_quantity)
		new_quantity = flt(outputs.get(roll.name, previous_quantity))
		if new_quantity <= 0 or abs(new_quantity - int(new_quantity)) > 0.000001:
			frappe.throw(_("Completed Roll output must be a positive whole Meter quantity."))
		if new_quantity > flt(roll.original_meter_quantity) + 0.000001:
			frappe.throw(_("Completed Roll output cannot exceed its original quantity."))
		roll.current_meter_quantity = int(new_quantity)
		if roll.meta.has_field("reserved_for_plan_entry"):
			roll.reserved_for_plan_entry = None
		if roll.meta.has_field("reserved_for_production_job"):
			roll.reserved_for_production_job = None
		roll.current_operation = entry_doc.operation
		roll.current_workstation = entry_doc.workstation
		roll.current_route_operation_reference = entry_doc.operation_row or entry_doc.name
		roll.current_warehouse = entry_doc.get("target_warehouse") or entry_doc.get("wip_warehouse") or roll.get("current_warehouse") or _effective_warehouse(roll)
		if next_requires_qc:
			# The completed operation's output remains allocated to this route and
			# is held from unrelated planning until the next QC stage approves it.
			roll.qc_status = "Pending"
			roll.process_status = "Available for QC"
			roll.packing_status = "Not Available"
			if roll.meta.has_field("reserved_for_production_job"):
				roll.reserved_for_production_job = job_name
		new_identity = f"{job_name}:{roll.current_route_operation_reference}:ROLL:{getattr(roll, 'roll_sequence', roll.name)}"
		from smart_edge_custom.manufacturing.roll_tracking import _refresh_roll_output_identity, _save_roll, _append_history
		previous_identity = _refresh_roll_output_identity(roll, new_identity)
		remarks = json.dumps({
			"source_group": previous_group,
			"destination_operation": entry_doc.operation,
			"destination_route_operation": roll.current_route_operation_reference,
			"previous_business_barcode": previous_identity.get("business_barcode"),
			"new_business_barcode": roll.business_barcode,
			"previous_operation_output_identity": previous_identity.get("operation_output_identity"),
			"new_operation_output_identity": roll.operation_output_identity,
		}, sort_keys=True)
		_append_history(roll, _completion_history_event(entry_doc), previous_status, roll.process_status, previous_quantity, new_quantity,
			operation=entry_doc.operation, operation_job=job_name, operation_plan_entry=entry_doc.name,
			meter_loss=max(previous_quantity - new_quantity, 0), remarks=remarks)
		_save_roll(roll)
		changed.append((roll, previous_group))
	group_names = set()
	for roll, previous_group in changed:
		context = _roll_context(roll)
		key = make_grouping_key(context)
		destination_group = _group_name(key)
		if not destination_group:
			try:
				destination_group = _new_group(context, key)
			except frappe.DuplicateEntryError:
				destination_group = _group_name(key)
		if not destination_group:
			frappe.throw(_("Unable to create the destination Roll Group for {0}.").format(roll.name))
		group = frappe.get_doc(GROUP, destination_group)
		_compatible_roll_group(roll, context, group)
		if group.get("business_barcode") and group.business_barcode != roll.business_barcode:
			frappe.throw(_("Roll {0} has an incompatible barcode in destination Roll Group {1}.").format(roll.name, group.name))
		if not group.get("business_barcode"):
			frappe.db.set_value(GROUP, destination_group, "business_barcode", roll.business_barcode, update_modified=False)
		frappe.db.set_value(ROLL, roll.name, "current_roll_group", destination_group, update_modified=False)
		group_names.add(destination_group)
		if previous_group:
			group_names.add(previous_group)
	for group_name in group_names:
		reconcile_group(group_name)
	return [roll.name for roll, _previous_group in changed]


def sync_groups_for_rolls(roll_names):
	"""Create/reuse groups and assign newly-created physical Rolls atomically."""
	if not grouped_roll_master_enabled() or not roll_names:
		return []
	roll_names = list(dict.fromkeys(roll_names))
	rolls = [frappe.get_doc(ROLL, name) for name in roll_names]
	group_names = set()
	for roll in rolls:
		context = _roll_context(roll)
		key = make_grouping_key(context)
		group_name = _group_name(key)
		if not group_name:
			# The unique grouping_key field is the database-level race guard.
			try:
				group_name = _new_group(context, key)
			except frappe.DuplicateEntryError:
				group_name = _group_name(key)
		if not group_name:
			frappe.throw(_("Unable to create the Roll Group for {0}.").format(roll.name))
		existing = frappe.db.get_value(ROLL, roll.name, "current_roll_group")
		if existing and existing != group_name:
			_compatible_roll_group(roll, context, frappe.get_doc(GROUP, existing))
			frappe.throw(_("Roll {0} already belongs to Roll Group {1}.").format(roll.name, existing))
		group = frappe.get_doc(GROUP, group_name)
		_compatible_roll_group(roll, context, group)
		if group.get("business_barcode") and roll.get("business_barcode") and group.business_barcode != roll.business_barcode:
			frappe.throw(_("Roll {0} has an incompatible business barcode for Roll Group {1}.").format(roll.name, group.name))
		if not group.get("business_barcode"):
			frappe.db.set_value(GROUP, group_name, "business_barcode", roll.get("business_barcode"), update_modified=False)
		if not existing:
			frappe.db.set_value(ROLL, roll.name, "current_roll_group", group_name, update_modified=False)
		group_names.add(group_name)
	for group_name in group_names:
		reconcile_group(group_name)
	return sorted(group_names)


@frappe.whitelist()
def get_group_rolls(group_name):
	group = frappe.get_doc(GROUP, group_name)
	group.check_permission("read")
	rows = frappe.get_all(
		ROLL,
		filters={"current_roll_group": group.name},
		fields=["name", "physical_output_id", "source_production_job", "source_production_lot", "source_batch", "current_meter_quantity", "qc_status", "process_status", "packing_status", "current_operation", "current_warehouse", "operation_output_identity"],
		order_by="roll_sequence asc, name asc",
		limit_page_length=10000,
	)
	if not rows:
		return rows
	names = [row.name for row in rows]
	allocations = frappe.get_all(
		"SmartEdge Material Allocation",
		filters={"smart_edge_roll": ["in", names], "status": ["!=", "Cancelled"]},
		fields=["smart_edge_roll", "operation_output_identity"],
		limit_page_length=10000,
	)
	allocated = {
		row.smart_edge_roll
		for row in allocations
		if row.smart_edge_roll and row.operation_output_identity == next(
			(item.operation_output_identity for item in rows if item.name == row.smart_edge_roll), None
		)
	}
	for row in rows:
		unavailable_status = {
			"Available for QC", "Rejected", "In Rework", "Awaiting Re-QC", "Packed"
		}
		available = (
			row.name not in allocated
			and row.qc_status not in {"Pending", "Awaiting Re-QC", "Rejected", "Rework Required"}
			and row.process_status not in unavailable_status
			and row.packing_status != "Packed"
		)
		row.available_meter = flt(row.current_meter_quantity) if available else 0
	return rows
