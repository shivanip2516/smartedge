"""Transactional allocation of confirmed SmartEdge material receipts."""

import frappe
from frappe import _
from frappe.utils import cint, flt

from smart_edge_custom.manufacturing.material_receiving import (
	_destination,
	_eligible,
	_load_candidates,
	_receipt_totals,
	_source_fields,
	_source_output_identity,
	_receipt_destination_names,
	_receipt_quantity,
	_source_quantity,
)
from smart_edge_custom.manufacturing.barcode import barcode_receiving_enabled_for_entry
from smart_edge_custom.manufacturing.quantity import is_meter_uom, round_meter_quantity

EPSILON = 0.000001
ROLL = "SmartEdge Roll"
ACTIVE_ALLOCATION_STATES = ("Planned", "Scheduled", "In Process")


def barcode_downstream_entry(entry):
	"""Return true only for a barcode-enabled operation with an incoming route handoff."""
	if entry.get("plan_type") != "Final EB":
		return False
	if not barcode_receiving_enabled_for_entry(entry):
		return False
	if entry.get("released_from_plan_entry") or entry.get("released_from_production_job"):
		return True
	from smart_edge_custom.manufacturing.planning import get_previous_mandatory_entry
	return bool(get_previous_mandatory_entry(entry))


def _lock_destination(name):
	import time

	for attempt in range(5):
		try:
			frappe.db.sql(
				"select name from `tabSmartEdge Production Plan Entry` where name=%s for update",
				(name,),
			)
			return
		except frappe.QueryDeadlockError:
			if attempt == 4:
				raise
			time.sleep(0.05 * (attempt + 1))


def _allocation_rows(destination, identity=None, for_update=False):
	filters = {"destination_plan_entry": destination}
	if identity:
		filters["operation_output_identity"] = identity
	return frappe.get_all(
		"SmartEdge Material Allocation",
		filters=filters,
		fields=["name", "smart_edge_roll", "operation_output_identity", "quantity", "status", "production_job", "idempotency_key"],
		order_by="creation asc",
		limit_page_length=500,
	)


def _identity_balance(destination, identity, source_quantity=None, for_update=False):
	received = _receipt_totals(identity, destination.name, for_update=for_update)
	rows = _allocation_rows(destination.name, identity, for_update=for_update)
	allocated = sum(flt(row.quantity) for row in rows if row.status in ACTIVE_ALLOCATION_STATES)
	consumed = sum(flt(row.quantity) for row in rows if row.status == "Consumed")
	return {
		"eligible_received_quantity": received,
		"received_quantity": received,
		"allocated_quantity": allocated,
		"reserved_quantity": sum(flt(row.quantity) for row in rows if row.status == "Planned"),
		"scheduled_quantity": sum(flt(row.quantity) for row in rows if row.status == "Scheduled"),
		"in_process_quantity": sum(flt(row.quantity) for row in rows if row.status == "In Process"),
		"consumed_quantity": consumed,
		"available_quantity": max(received - allocated - consumed, 0),
		"source_quantity": flt(source_quantity),
		"allocations": rows,
	}


def get_receipt_allocation_balance(destination_plan_entry, *, for_update=False):
	"""Return authoritative receipt/allocation totals for a destination plan entry."""
	destination = _destination(destination_plan_entry)
	from smart_edge_custom.manufacturing.material_receiving import get_receipt_balances
	receipt_summary = get_receipt_balances(destination.name)
	rows = frappe.get_all(
		"SmartEdge Material Receipt",
		filters={"destination_plan_entry": ["in", _receipt_destination_names(destination)]},
		fields=["operation_output_identity", "received_quantity", "smart_edge_roll"],
		order_by="operation_output_identity asc",
		limit_page_length=500,
	)
	from smart_edge_custom.manufacturing.material_receiving import _destination_is_roll_based
	roll_based = _destination_is_roll_based(destination)
	by_identity = {}
	for row in rows:
		if roll_based and not row.smart_edge_roll:
			continue
		by_identity.setdefault(row.operation_output_identity, []).append(row)
	balances = {}
	for identity, receipt_rows in by_identity.items():
		received = _receipt_quantity(receipt_rows, roll_based=roll_based)
		balance = _identity_balance(destination, identity, received, for_update=for_update)
		# A continuation plan has no allocation row of its own yet.  Preserve
		# completion evidence from the physical roll so a packed roll is not
		# presented as available again, while the original receipt remains Received.
		packed_quantity = 0
		seen_rolls = set()
		for receipt in [row for row in rows if row.operation_output_identity == identity and row.smart_edge_roll]:
			if receipt.smart_edge_roll in seen_rolls:
				continue
			seen_rolls.add(receipt.smart_edge_roll)
			roll = frappe.db.get_value("SmartEdge Roll", receipt.smart_edge_roll, ["process_status", "packing_status", "current_meter_quantity"], as_dict=True)
			if roll and (roll.process_status == "Packed" or roll.packing_status == "Packed"):
				packed_quantity += flt(roll.current_meter_quantity)
		if packed_quantity:
			balance["consumed_quantity"] = max(flt(balance["consumed_quantity"]), packed_quantity)
			balance["available_quantity"] = max(balance["received_quantity"] - balance["allocated_quantity"] - balance["consumed_quantity"], 0)
		balances[identity] = balance
	totals = {key: 0 for key in (
		"eligible_received_quantity", "received_quantity", "allocated_quantity", "reserved_quantity",
		"scheduled_quantity", "in_process_quantity", "consumed_quantity", "available_quantity",
	)}
	for balance in balances.values():
		for key in totals:
			totals[key] += flt(balance[key])
	return {
		"destination_plan_entry": destination.name,
		"by_identity": balances,
		"incoming_quantity": receipt_summary["total_eligible_source_quantity"],
		"awaiting_receipt_quantity": receipt_summary["total_pending_quantity"],
		**totals,
	}


def _receipt_candidates(destination):
	rows = frappe.get_all(
		"SmartEdge Material Receipt",
		filters={"destination_plan_entry": ["in", _receipt_destination_names(destination)]},
		fields=["operation_output_identity", "unique_physical_identity", "smart_edge_roll", "non_roll_production_lot"],
		order_by="creation asc",
		limit_page_length=500,
	)
	result = []
	seen = set()
	from smart_edge_custom.manufacturing.material_receiving import _destination_is_roll_based
	roll_based = _destination_is_roll_based(destination)
	for row in rows:
		identity = row.operation_output_identity
		if identity in seen:
			continue
		seen.add(identity)
		if roll_based and row.smart_edge_roll is None:
			continue
		if row.smart_edge_roll:
			roll = frappe.db.get_value("SmartEdge Roll", row.smart_edge_roll, ["process_status", "packing_status"], as_dict=True)
			if roll and (roll.process_status == "Packed" or roll.packing_status == "Packed"):
				continue
		if row.smart_edge_roll and frappe.db.get_value("SmartEdge Roll", row.smart_edge_roll, ["process_status", "packing_status"], as_dict=True):
			roll = frappe.db.get_value("SmartEdge Roll", row.smart_edge_roll, ["process_status", "packing_status"], as_dict=True)
			if roll.process_status == "Packed" or roll.packing_status == "Packed":
				continue
		for doctype, name in (("SmartEdge Roll", row.smart_edge_roll), ("SmartEdge Production Lot", row.non_roll_production_lot)):
			if not name:
				continue
			source = frappe.get_doc(doctype, name)
			if _eligible(source, destination):
				source_quantity = source.current_meter_quantity if doctype == "SmartEdge Roll" else (source.actual_output_quantity or source.produced_quantity)
				if is_meter_uom(source.get("quantity_uom") or source.get("stock_uom") or "Meter"):
					source_quantity = round_meter_quantity(source_quantity)
				result.append({**_source_fields(source), "doctype": doctype, "name": name, "source_quantity": flt(source_quantity)})
				break
	return result


def _resolve_candidates(destination, roll_ids=None, material_receipt_ids=None, operation_output_identities=None, physical_output_identities=None):
	def _as_list(value):
		if not value:
			return []
		if isinstance(value, str):
			try:
				value = frappe.parse_json(value)
			except Exception:
				value = [value]
		return list(value or [])
	operation_output_identities = _as_list(operation_output_identities)
	physical_output_identities = set(_as_list(physical_output_identities))
	if material_receipt_ids:
		ids = _as_list(material_receipt_ids)
		receipts = frappe.get_all(
			"SmartEdge Material Receipt",
			filters={"name": ["in", ids or []], "destination_plan_entry": ["in", _receipt_destination_names(destination)], "receipt_status": "Received"},
			fields=["name", "unique_physical_identity", "operation_output_identity", "smart_edge_roll", "non_roll_production_lot"],
			limit_page_length=500,
		)
		if len(receipts) != len(set(ids or [])):
			frappe.throw(_("One or more selected material receipts are missing, unreconciled, or belong to another operation."))
		result = []
		seen = set()
		for receipt in receipts:
			if operation_output_identities and receipt.operation_output_identity not in set(operation_output_identities):
				frappe.throw(_("Selected receipt {0} has an obsolete operation-output identity.").format(receipt.name))
			physical = receipt.unique_physical_identity
			if physical_output_identities and physical not in physical_output_identities:
				frappe.throw(_("Selected receipt {0} does not match the selected physical output.").format(receipt.name))
			if not physical:
				frappe.throw(_("Selected receipt {0} has no physical output identity.").format(receipt.name))
			rows = _load_candidates(physical, destination, physical_only=True)
			if len(rows) != 1 or rows[0]["operation_output_identity"] != receipt.operation_output_identity:
				frappe.throw(_("Selected receipt {0} no longer matches an eligible physical output.").format(receipt.name))
			if rows[0]["name"] not in seen:
				result.append(rows[0])
				seen.add(rows[0]["name"])
		return result
	if roll_ids:
		ids = roll_ids
		if isinstance(ids, str):
			try:
				ids = frappe.parse_json(ids)
			except Exception:
				ids = [ids]
		result = []
		for name in ids or []:
			# Packing sends SmartEdge Roll document names because the roll was
			# selected and reserved during planning.  Resolve that persisted
			# identity directly; only fall back to a physical barcode for older
			# callers.  Receipt and balance validation still happens below.
			if frappe.db.exists(ROLL, name):
				source = frappe.get_doc(ROLL, name)
				if not _eligible(source, destination):
					frappe.throw(_("Roll {0} is not eligible for this destination operation.").format(name))
				rows = [{
					**_source_fields(source),
					"doctype": ROLL,
					"name": name,
					"source_quantity": _source_quantity(source),
				}]
			else:
				rows = _load_candidates(name, destination, physical_only=True)
			if len(rows) != 1:
				frappe.throw(_("No unique eligible physical output matches {0}.").format(name))
			result.append(rows[0])
		return result
	result = _receipt_candidates(destination)
	if len(result) > 1:
		frappe.throw(_("Select a unique physical output; the received material barcode is ambiguous."))
	return result


def _requested_quantity(entry, quantity=None, candidates=None):
	if quantity is not None:
		return round_meter_quantity(quantity) if entry.get("quantity_uom") and is_meter_uom(entry.get("quantity_uom")) else flt(quantity)
	if candidates and len(candidates) > 1:
		return sum(flt(row["available_source_quantity"]) for row in candidates)
	value = flt(entry.get("planned_meter") or entry.get("planned_kg") or entry.get("released_qty_meter") or entry.get("released_qty_kg"))
	return round_meter_quantity(value) if is_meter_uom(entry.get("quantity_uom") or "Meter") else value


def allocate_received_material(plan_entry, quantity=None, roll_ids=None, material_receipt_ids=None, operation_output_identities=None, physical_output_identities=None, idempotency_key=None):
	"""Reserve confirmed receipt identities for one downstream plan entry."""
	entry = plan_entry if not isinstance(plan_entry, str) else frappe.get_doc("SmartEdge Production Plan Entry", plan_entry)
	entry.check_permission("write")
	if not barcode_downstream_entry(entry):
		return {"allocated": False, "reason": "feature_disabled_or_first_operation"}
	if entry.status in {"Cancelled", "Completed"}:
		frappe.throw(_("Cancelled or completed operations cannot allocate material."))
	_lock_destination(entry.name)
	entry.reload()
	candidates = _resolve_candidates(entry, roll_ids, material_receipt_ids, operation_output_identities, physical_output_identities)
	if not candidates:
		frappe.throw(_("No eligible material has been received at this workstation."))
	if idempotency_key:
		existing_rows = frappe.get_all(
			"SmartEdge Material Allocation",
			filters={
				"destination_plan_entry": entry.name,
				"idempotency_key": idempotency_key,
			},
			fields=["name", "quantity"],
			limit_page_length=500,
		)
		if not existing_rows:
			existing_rows = frappe.get_all(
				"SmartEdge Material Allocation",
				filters={
					"destination_plan_entry": entry.name,
					"idempotency_key": ["like", f"{idempotency_key}::%"],
				},
				fields=["name", "quantity"],
				limit_page_length=500,
			)
		if existing_rows:
			return {
				"allocated": True,
				"quantity": sum(flt(row.quantity) for row in existing_rows),
				"destination_plan_entry": entry.name,
				"existing": True,
			}
	quantity = _requested_quantity(entry, quantity, candidates)
	if quantity <= 0:
		frappe.throw(_("Material allocation quantity must be positive."))
	# Stable source locking order prevents concurrent planners from deadlocking.
	for index, candidate in enumerate(sorted(candidates, key=lambda row: row["operation_output_identity"])):
		doctype = candidate["doctype"]
		frappe.db.sql(f"select name from `tab{doctype}` where name=%s for update", candidate["name"])
	allocated = 0
	if not any(_identity_balance(entry, candidate["operation_output_identity"], candidate["available_source_quantity"], for_update=True)["available_quantity"] > EPSILON for candidate in candidates):
		frappe.throw(_("No eligible material has been received at this workstation."))
	for candidate in sorted(candidates, key=lambda row: row["operation_output_identity"]):
		balance = _identity_balance(entry, candidate["operation_output_identity"], candidate["available_source_quantity"], for_update=True)
		if balance["available_quantity"] <= EPSILON:
			continue
		part = min(balance["available_quantity"], quantity)
		if candidate["doctype"] == "SmartEdge Roll" and abs(part - balance["available_quantity"]) > EPSILON:
			frappe.throw(_("A physical roll cannot be split during allocation."))
		allocation = frappe.get_doc({
			"doctype": "SmartEdge Material Allocation",
			"production": entry.final_eb_bom_generator,
			"destination_plan_entry": entry.name,
			"destination_operation_row": entry.operation_row,
			"destination_workstation": entry.workstation,
			"source_production_job": candidate["source_production_job"],
			"source_production_lot": candidate["source_production_lot"],
			"source_operation_row": frappe.db.get_value("SmartEdge Production Plan Entry", candidate["source_plan_entry"], "operation_row"),
			"smart_edge_roll": candidate["name"] if candidate["doctype"] == "SmartEdge Roll" else None,
			"non_roll_production_lot": candidate["name"] if candidate["doctype"] == "SmartEdge Production Lot" else None,
			"unique_physical_identity": candidate["unique_physical_identity"],
			"operation_output_identity": candidate["operation_output_identity"],
			"quantity": part,
			"uom": candidate["uom"],
			"status": "Planned",
			"idempotency_key": (
				f"{idempotency_key}::{candidate['unique_physical_identity']}"
				if idempotency_key and index
				else idempotency_key or frappe.generate_hash(length=32)
			),
		})
		allocation.insert(ignore_permissions=True)
		allocated += part
		quantity -= part
		if quantity <= EPSILON:
			break
	if quantity > EPSILON:
		frappe.throw(_("Requested quantity exceeds the eligible received balance."))
	return {"allocated": True, "quantity": allocated, "destination_plan_entry": entry.name}


def ensure_received_material_allocation(plan_entry, quantity=None, roll_ids=None, material_receipt_ids=None, operation_output_identities=None, physical_output_identities=None):
	entry = plan_entry if not isinstance(plan_entry, str) else frappe.get_doc("SmartEdge Production Plan Entry", plan_entry)
	if not barcode_downstream_entry(entry):
		return {"allocated": False, "reason": "feature_disabled_or_first_operation"}
	requested = _requested_quantity(entry, quantity)
	active = _allocation_rows(entry.name)
	active_quantity = sum(flt(row.quantity) for row in active if row.status in ACTIVE_ALLOCATION_STATES)
	if active_quantity + EPSILON >= requested:
		return {"allocated": True, "quantity": active_quantity, "existing": True}
	return allocate_received_material(
		entry.name,
		max(requested - active_quantity, 0),
		roll_ids=roll_ids,
		material_receipt_ids=material_receipt_ids,
		operation_output_identities=operation_output_identities,
		physical_output_identities=physical_output_identities,
	)


def validate_received_material_for_start(entry):
	if not barcode_downstream_entry(entry):
		return
	rows = _allocation_rows(entry.name)
	active = [row for row in rows if row.status in {"Scheduled", "In Process"}]
	if not active:
		frappe.throw(_("Cannot start {0} because no eligible received material has been scheduled.").format(entry.operation))


def mark_allocations_scheduled(plan_entry):
	for row in _allocation_rows(plan_entry):
		if row.status == "Planned":
			frappe.db.set_value("SmartEdge Material Allocation", row.name, "status", "Scheduled", update_modified=False)


def mark_allocations_in_process(plan_entry, production_job):
	for row in _allocation_rows(plan_entry):
		if row.status in {"Planned", "Scheduled"}:
			frappe.db.set_value("SmartEdge Material Allocation", row.name, {"status": "In Process", "production_job": production_job}, update_modified=False)


def mark_allocations_consumed(plan_entry, production_job, consumed_roll_ids=None, roll_outputs=None):
	"""Finalize only the material used by a completed execution.

	Packing can complete a whole-roll subset of one allocation set.  In that
	case the other in-process rows must be released for the continuation plan;
	consuming the complete set makes the remaining rolls appear unavailable.
	Non-packing callers retain the historical all-rows behavior.
	"""
	selected = set(consumed_roll_ids or []) if consumed_roll_ids is not None else None
	consumed_rolls = []
	for row in _allocation_rows(plan_entry):
		if row.status == "In Process" and (not row.production_job or row.production_job == production_job):
			if selected is None or row.get("smart_edge_roll") in selected:
				frappe.db.set_value("SmartEdge Material Allocation", row.name, {"status": "Consumed", "production_job": production_job}, update_modified=False)
				if row.get("smart_edge_roll"):
					consumed_rolls.append(row.smart_edge_roll)
			else:
				# The source roll is still physically available.  Do not leave a
				# stale job reservation that blocks incremental Packing.
				frappe.db.set_value(
					"SmartEdge Material Allocation", row.name,
					{"status": "Cancelled", "production_job": None},
					update_modified=False,
				)
	# Existing Base Roll/WIP planning can reserve physical Rolls directly on the
	# destination plan entry when barcode receiving is disabled. That path has
	# no Material Allocation row, so the old condition skipped operation
	# regrouping and subsequent roll-wise QC could not find the output. Let the
	# existing regroup service resolve those direct reservations, while leaving
	# Packing's dedicated whole-roll completion path unchanged.
	direct_rolls = []
	if not consumed_rolls:
		planning_category = frappe.db.get_value(
			"SmartEdge Production Plan Entry", plan_entry, "planning_category"
		)
		if str(planning_category or "").lower() != "packing":
			direct_rolls = frappe.get_all(
				ROLL,
				filters={"reserved_for_plan_entry": plan_entry},
				pluck="name",
				limit_page_length=10000,
			)
	if consumed_rolls or direct_rolls:
		from smart_edge_custom.manufacturing.grouped_roll import regroup_rolls_after_operation
		regroup_rolls_after_operation(production_job, plan_entry, roll_outputs=roll_outputs)
	return sorted(set(consumed_rolls))


def release_unconsumed_allocations(plan_entry):
	for row in _allocation_rows(plan_entry):
		if row.status in {"Planned", "Scheduled"}:
			frappe.db.set_value("SmartEdge Material Allocation", row.name, "status", "Cancelled", update_modified=False)

