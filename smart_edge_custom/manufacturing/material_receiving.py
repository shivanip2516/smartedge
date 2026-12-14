"""Barcode workstation receiving without ERPNext stock movement."""

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from smart_edge_custom.manufacturing.barcode import barcode_receiving_enabled_for_entry, legacy_business_barcodes_for_document
from smart_edge_custom.manufacturing.operator_access import require_plan_entry_access
from smart_edge_custom.manufacturing.quantity import is_meter_uom, round_meter_quantity

RECEIPT_STATES = ("Awaiting Receipt", "Partially Received", "Received")
ROLL = "SmartEdge Roll"
LOT = "SmartEdge Production Lot"


def _receiving_stage_label(destination):
	"""Return a concise receiving-stage label without changing process eligibility."""
	operation = str(destination.get("operation") or "").strip()
	workstation = str(destination.get("workstation") or "").strip()
	category = str(destination.get("planning_category") or "").strip()
	value = " ".join((category, operation, workstation)).lower()
	if "rework" in value:
		return "Received for Rework"
	for token, label in (
		("qc", "QC"),
		("quality", "QC"),
		("printing", "Printing"),
		("print", "Printing"),
		("coating", "Coating"),
		("packing", "Packing"),
		("pack", "Packing"),
	):
		if token in value:
			return f"Received at {label}"
	return f"Received at {workstation or operation or 'Workstation'}"


def _synchronize_roll_receipt(candidate, destination, receipt):
	"""Project a successful receipt onto one Roll Master in the same transaction.

	``process_status`` remains untouched because its values drive QC and Packing
	eligibility.  Receiving stage is deliberately tracked separately.
	"""
	if candidate.get("doctype") != ROLL:
		return
	from smart_edge_custom.manufacturing.roll_tracking import _append_history, _save_roll

	roll = frappe.get_doc(ROLL, candidate["name"])
	previous_stage = roll.get("material_receiving_status") or "Not Received"
	new_stage = _receiving_stage_label(destination)
	roll.material_receiving_status = new_stage
	roll.current_operation = destination.operation
	roll.current_workstation = destination.workstation
	roll.operation_output_identity = candidate.get("operation_output_identity") or roll.operation_output_identity
	roll.material_received_datetime = receipt.received_datetime
	roll.material_received_by = receipt.received_by
	roll.latest_material_receipt = receipt.name
	_append_history(
		roll,
		"Material Received",
		previous_stage,
		new_stage,
		roll.current_meter_quantity,
		roll.current_meter_quantity,
		operation=destination.operation,
		operation_plan_entry=destination.name,
		remarks=f"Received at {destination.workstation or destination.operation}; receipt {receipt.name}",
	)
	_save_roll(roll)


def _as_dict(value):
	if isinstance(value, str):
		try:
			return frappe.parse_json(value)
		except Exception:
			return {}
	return value or {}


def _destination(plan_entry):
	entry = frappe.get_doc("SmartEdge Production Plan Entry", plan_entry)
	if entry.plan_type != "Final EB":
		frappe.throw(_("Barcode receiving requires a Final EB destination operation."))
	if not entry.operation_row:
		frappe.throw(_("Destination operation row identity is required for barcode receiving."))
	if not barcode_receiving_enabled_for_entry(entry):
		frappe.throw(_("Barcode receiving is disabled for this production."))
	require_plan_entry_access(entry, _("receive"))
	return entry


def _require_planned_destination(destination):
	if not destination.get("planned_date"):
		frappe.throw(_("Plan the operation before receiving material."), title=_("Operation Not Planned"))


def _receipt_destination_names(destination):
	"""Return this execution row and its saved continuation ancestors.

	A continuation Packing plan is a new execution row, but it must retain the
	original Material Receipt evidence.  The saved execution lineage is the
	authoritative link, preventing unrelated executions from sharing receipts
	merely because they use the same operation and workstation.
	"""
	if isinstance(destination, str):
		destination = frappe.get_doc("SmartEdge Production Plan Entry", destination)
	names = [destination.name]
	current = destination
	seen = {destination.name}
	# Receipt inheritance follows the saved execution lineage only.  This keeps
	# continuation Packing receipts visible without mixing separate synthetic
	# executions that happen to share an operation and workstation.
	for _ in range(8):
		parent_name = current.get("released_from_plan_entry")
		if not parent_name or parent_name in seen:
			break
		seen.add(parent_name)
		names.append(parent_name)
		current = frappe.get_doc("SmartEdge Production Plan Entry", parent_name)
	return names


def _receipt_quantity(rows, *, roll_based=False):
	"""Calculate receipt quantity without counting one physical output twice."""
	if not roll_based:
		return sum(flt(row.get("received_quantity")) for row in rows)
	by_physical = {}
	for row in rows:
		identity = (
			row.get("unique_physical_identity")
			or row.get("smart_edge_roll")
			or row.get("operation_output_identity")
		)
		if not identity:
			continue
		# A roll is an indivisible physical unit.  If the same receipt is visible
		# through more than one continuation ancestor, retain one quantity.
		by_physical[identity] = max(
			flt(row.get("received_quantity")),
			flt(by_physical.get(identity)),
		)
	return sum(by_physical.values())


def _source_plan(source):
	plan_name = source.get("source_plan_entry") or source.get("plan_entry")
	if not plan_name:
		return None
	return frappe.get_doc("SmartEdge Production Plan Entry", plan_name)


def _source_job(source):
	job_name = source.get("source_production_job") or source.get("production_job")
	if not job_name:
		return None
	job = frappe.get_doc("SmartEdge Production Job", job_name)
	if job.status != "Completed":
		return None
	return job


def _source_kind(source):
	return "Roll" if source.get("doctype") == ROLL else "Production Lot"


def _source_quantity(source):
	if _source_kind(source) == "Roll":
		return round_meter_quantity(source.current_meter_quantity)
	quantity = flt(source.actual_output_quantity or source.produced_quantity)
	return round_meter_quantity(quantity) if is_meter_uom(source.quantity_uom) else quantity


def _source_identity(source):
	return source.physical_output_id or source.operation_output_identity


def _source_output_identity(source):
	identity = source.operation_output_identity
	if not identity:
		frappe.throw(_("The source output has no immutable operation-output identity."))
	return identity


def _source_fields(source):
	if _source_kind(source) == "Roll":
		return {
			"source_production_job": source.source_production_job,
			"source_plan_entry": source.source_plan_entry,
			"source_production_lot": source.source_production_lot,
			"source_operation": source.source_operation or source.current_operation,
			"source_workstation": frappe.db.get_value("SmartEdge Production Job", source.source_production_job, "workstation") or source.current_workstation,
			"item": source.finished_item,
			"business_barcode": source.business_barcode,
			"unique_physical_identity": source.physical_output_id,
			"operation_output_identity": _source_output_identity(source),
			"available_source_quantity": _source_quantity(source),
			"uom": frappe.db.get_value("Item", source.finished_item, "stock_uom"),
			"source_batch": source.source_batch,
			"qc_status": source.qc_status,
			"current_roll_group": source.current_roll_group,
			"roll_sequence": source.roll_sequence,
		}
	return {
		"source_production_job": source.production_job,
		"source_plan_entry": source.plan_entry,
		"source_production_lot": source.name,
		"source_operation": source.operation,
		"source_workstation": source.workstation,
		"item": source.finished_item,
		"business_barcode": source.business_barcode,
		"unique_physical_identity": source.physical_output_id,
		"operation_output_identity": _source_output_identity(source),
		"available_source_quantity": _source_quantity(source),
		"uom": source.quantity_uom,
		"source_batch": frappe.db.get_value("Batch", {"custom_operation_lot": source.name}, "name"),
		"qc_status": frappe.db.get_value("Quality Inspection", {"custom_source_production_lot": source.name}, "status"),
	}


def _destination_is_valid(source, destination):
	if isinstance(destination, str):
		destination = _destination(destination)
	source_plan = _source_plan(source)
	if not source_plan or source_plan.final_eb_bom_generator != destination.final_eb_bom_generator:
		return False
	# A physical roll keeps its originating operation-plan link for genealogy.
	# Downstream destinations may be released from an intervening QC or
	# manufacturing row, so accept any saved ancestor in the route rather than
	# requiring the roll's immutable origin to equal only the immediate parent.
	ancestors = set()
	current = destination
	seen = set()
	while current and current.get("released_from_plan_entry") and current.released_from_plan_entry not in seen:
		seen.add(current.released_from_plan_entry)
		ancestors.add(current.released_from_plan_entry)
		current = frappe.get_doc("SmartEdge Production Plan Entry", current.released_from_plan_entry)
	if source_plan.name in ancestors:
		return True
	# Released route rows are authoritative. A handoff may only target the
	# explicitly saved next row; the sequence fallback supports older rows that
	# predate released_from_plan_entry without hardcoding operation names.
	if destination.released_from_plan_entry:
		return source_plan.name == destination.released_from_plan_entry
	return cint(source_plan.sequence) < cint(destination.sequence)


def _qc_allows(source, destination):
	status = str(source.get("qc_status") or "").strip()
	if status in {"Rejected", "Rework Required", "Awaiting Re-QC"}:
		return False
	if str(destination.planning_category or "").upper() == "QC":
		return True
	return not status or status in {"Passed", "Accepted", "Approved"}


def _eligible(source, destination):
	job = _source_job(source)
	source_plan = _source_plan(source)
	if not job or not source_plan or job.plan_entry != source_plan.name or job.operation != source_plan.operation or not _destination_is_valid(source, destination):
		return False
	if source.get("status") in {"Cancelled", "Transferred to Finished Goods", "Rejected"}:
		return False
	if not _source_identity(source) or not _source_output_identity(source) or not _qc_allows(source, destination):
		return False
	if job.final_eb_bom_generator != destination.final_eb_bom_generator:
		return False
	return _source_quantity(source) > 0


def _load_candidates(value, destination, physical_only=False):
	value = str(value or "").strip()
	if not value:
		frappe.throw(_("A barcode value is required."))
	return [row for row in _eligible_candidates(destination, value=value, physical_only=physical_only)]


def _eligible_roll_candidates(destination, value=None, physical_only=False):
	field = "physical_output_id" if physical_only else "business_barcode"
	filters = {field: value} if value else {}
	rows = []
	names = frappe.get_all(ROLL, filters=filters, pluck="name", limit_page_length=500)
	# Current production barcodes are exact-match indexed.  When an old label
	# is scanned after conversion, derive the legacy alias from authoritative
	# Roll fields without changing the stored receipt evidence.
	if value and not physical_only:
		names = list(dict.fromkeys(names + frappe.get_all(ROLL, pluck="name", limit_page_length=500)))
	for name in names:
		source = frappe.get_doc(ROLL, name)
		if value and not physical_only and source.get("business_barcode") != value and value not in legacy_business_barcodes_for_document(source):
			continue
		if not _eligible(source, destination):
			continue
		payload = _source_fields(source)
		payload.update({"doctype": ROLL, "name": name, "source_quantity": _source_quantity(source)})
		rows.append(payload)
	return rows


def _destination_is_roll_based(destination):
	"""Determine roll-vs-lot mode independently of the scanned barcode."""
	return bool(_eligible_roll_candidates(destination))


def _eligible_candidates(destination, value=None, physical_only=False):
	"""Return one mutually exclusive receiving candidate family."""
	rolls = _eligible_roll_candidates(destination, value=value, physical_only=physical_only)
	# If this production has any eligible physical rolls, a parent lot barcode
	# must not become an alternate receiving path—even when the scanned value is
	# present only on that parent lot.
	if rolls or _destination_is_roll_based(destination):
		return rolls
	field = "physical_output_id" if physical_only else "business_barcode"
	lot_filters = {field: value} if value else {}
	rows = []
	names = frappe.get_all(LOT, filters=lot_filters, pluck="name", limit_page_length=500)
	if value and not physical_only:
		names = list(dict.fromkeys(names + frappe.get_all(LOT, pluck="name", limit_page_length=500)))
	for name in names:
		source = frappe.get_doc(LOT, name)
		if value and not physical_only and source.get("business_barcode") != value and value not in legacy_business_barcodes_for_document(source):
			continue
		if not _eligible(source, destination):
			continue
		payload = _source_fields(source)
		payload.update({"doctype": LOT, "name": name, "source_quantity": _source_quantity(source)})
		rows.append(payload)
	return rows


def _receipt_totals(identity, destination_plan_entry, for_update=False):
	lock = " for update" if for_update else ""
	destination_names = _receipt_destination_names(destination_plan_entry)
	rows = frappe.db.sql(
		"select received_quantity, unique_physical_identity, smart_edge_roll, operation_output_identity "
		"from `tabSmartEdge Material Receipt` where operation_output_identity=%s "
		"and destination_plan_entry in ({}) and receipt_status='Received'".format(
			", ".join(["%s"] * len(destination_names))
		) + lock,
		(identity, *destination_names), as_dict=True,
	)
	return _receipt_quantity(rows, roll_based=any(row.get("smart_edge_roll") for row in rows))


def _candidate_with_balance(candidate, destination):
	received = _receipt_totals(candidate["operation_output_identity"], destination.name)
	receipts = frappe.get_all(
		"SmartEdge Material Receipt",
		filters={
			"destination_plan_entry": ["in", _receipt_destination_names(destination)],
			"operation_output_identity": candidate["operation_output_identity"],
			"receipt_status": "Received",
		},
		fields=["name", "unique_physical_identity", "received_quantity", "received_datetime", "received_by"],
		order_by="creation asc",
		limit_page_length=500,
	)
	candidate["received_quantity"] = received
	candidate["material_receipt_ids"] = [row.name for row in receipts]
	candidate["received_physical_identities"] = list(dict.fromkeys(row.unique_physical_identity for row in receipts if row.unique_physical_identity))
	candidate["receipt_details"] = [
		{
			"receipt": row.name,
			"received_quantity": flt(row.received_quantity),
			"received_date": row.received_datetime,
			"received_by": row.received_by,
		}
		for row in receipts
	]
	allocation_rows = frappe.get_all(
		"SmartEdge Material Allocation",
		filters={
			"destination_plan_entry": destination.name,
			"operation_output_identity": candidate["operation_output_identity"],
		},
		fields=["quantity", "status"],
		limit_page_length=500,
	)
	candidate["allocated_quantity"] = sum(
		flt(row.quantity) for row in allocation_rows if row.status in ("Planned", "Scheduled", "In Process")
	)
	candidate["consumed_quantity"] = sum(
		flt(row.quantity) for row in allocation_rows if row.status == "Consumed"
	)
	candidate["available_for_planning"] = max(
		received - candidate["allocated_quantity"] - candidate["consumed_quantity"], 0
	)
	candidate["pending_quantity"] = max(flt(candidate["available_source_quantity"]) - received, 0)
	if candidate.get("doctype") == ROLL:
		roll_state = frappe.db.get_value(ROLL, candidate["name"], ["process_status", "packing_status"], as_dict=True) or {}
		candidate["is_packed"] = bool(
			roll_state.get("process_status") == "Packed" or roll_state.get("packing_status") == "Packed"
		)
		candidate["operation_completion_status"] = "Packed" if candidate["is_packed"] else None
	candidate["receiving_status"] = (
		"Packed (Received)" if candidate.get("is_packed") and received > 0 else
		"Received" if candidate["pending_quantity"] <= 0.000001 else
		"Partially Received" if received > 0 else "Awaiting Receipt"
	)
	return candidate


@frappe.whitelist()
def scan_business_barcode(destination_plan_entry, business_barcode):
	destination = _destination(destination_plan_entry)
	_require_planned_destination(destination)
	candidates = [_candidate_with_balance(row, destination) for row in _load_candidates(business_barcode, destination)]
	if not candidates:
		frappe.throw(_("No eligible output matches this business barcode."))
	return {"ambiguous": len(candidates) > 1, "candidates": candidates}


def _summarize_roll_groups(rows):
	"""Summarize eligible physical Rolls without changing their identities."""
	groups = {}
	for row in rows:
		if row.get("doctype") != ROLL or not row.get("current_roll_group"):
			continue
		group_name = row.get("current_roll_group")
		group = groups.setdefault(group_name, {
			"roll_group": group_name,
			"business_barcode": row.get("business_barcode"),
			"roll_length": round_meter_quantity(row.get("source_quantity")),
			"expected_rolls": 0,
			"received_rolls": 0,
			"pending_rolls": 0,
			"expected_meter": 0,
			"received_meter": 0,
			"pending_meter": 0,
			"allocated_meter": 0,
			"available_for_planning_meter": 0,
			"receipt_details": [],
			"candidates": [],
		})
		group["expected_rolls"] += 1
		if flt(row.get("pending_quantity")) > 0.000001 and not row.get("is_packed"):
			group["pending_rolls"] += 1
			group["candidates"].append(row)
		if flt(row.get("received_quantity")) > 0.000001:
			group["received_rolls"] += 1
		group["expected_meter"] += flt(row.get("source_quantity"))
		group["pending_meter"] += flt(row.get("pending_quantity"))
		group["received_meter"] += flt(row.get("received_quantity"))
		group["allocated_meter"] += flt(row.get("allocated_quantity"))
		group["available_for_planning_meter"] += flt(row.get("available_for_planning"))
		for receipt in row.get("receipt_details") or []:
			if receipt.get("receipt") and receipt["receipt"] not in {item.get("receipt") for item in group["receipt_details"]}:
				group["receipt_details"].append(receipt)
	return list(groups.values())


def _group_receiving_candidates(destination, business_barcode):
	"""Resolve a business barcode into eligible, pending physical Roll groups."""
	rows = [_candidate_with_balance(row, destination) for row in _load_candidates(business_barcode, destination)]
	return [group for group in _summarize_roll_groups(rows) if group["pending_rolls"] > 0]


def _barcode_source_documents(business_barcode):
	"""Find source outputs by barcode without applying destination eligibility."""
	value = str(business_barcode or "").strip()
	if not value:
		return []
	documents = []
	for doctype in (ROLL, LOT):
		names = frappe.get_all(doctype, filters={"business_barcode": value}, pluck="name", limit_page_length=500)
		if not names:
			# Preserve compatibility with labels generated before barcode conversion.
			for name in frappe.get_all(doctype, pluck="name", limit_page_length=5000):
				document = frappe.get_doc(doctype, name)
				if value in legacy_business_barcodes_for_document(document):
					names.append(name)
		documents.extend((doctype, name) for name in names)
	return documents


@frappe.whitelist()
def scan_group_business_barcode(destination_plan_entry, business_barcode):
	"""Return group-level receiving choices without creating a receipt."""
	destination = _destination(destination_plan_entry)
	_require_planned_destination(destination)
	groups = _group_receiving_candidates(destination, business_barcode)
	if groups:
		return {
			"business_barcode": str(business_barcode or "").strip(),
			"groups": [{key: value for key, value in group.items() if key != "candidates"} for group in groups],
			"ambiguous": len(groups) > 1,
		}

	matched_documents = _barcode_source_documents(business_barcode)
	if not matched_documents:
		frappe.throw(_("Invalid Barcode."), title=_("Invalid Barcode"))

	eligible_rows = [_candidate_with_balance(row, destination) for row in _load_candidates(business_barcode, destination)]
	if eligible_rows and all(
		flt(row.get("pending_quantity")) <= 0.000001 or row.get("is_packed") for row in eligible_rows
	):
		frappe.throw(
			_("All rolls against this barcode have already been received."),
			title=_("Already Received"),
		)
	frappe.throw(
		_("This barcode is not applicable to the current operation."),
		title=_("Barcode Not Applicable"),
	)


@frappe.whitelist()
def confirm_group_material_receipt(destination_plan_entry, business_barcode, roll_count, roll_group=None, idempotency_key=None):
	"""Receive a deterministic batch of physical Rolls from one Roll Group atomically."""
	destination = _destination(destination_plan_entry)
	_require_planned_destination(destination)
	try:
		count = int(str(roll_count).strip())
	except (TypeError, ValueError):
		frappe.throw(_("Number of Rolls to Receive must be a positive whole number."))
	if count <= 0:
		frappe.throw(_("Number of Rolls to Receive must be a positive whole number."))
	barcode = str(business_barcode or "").strip()
	if not barcode:
		frappe.throw(_("A business barcode is required."))
	base_key = str(idempotency_key or f"bulk-receipt-{destination.name}-{roll_group or 'auto'}-{barcode}-{count}")
	if idempotency_key:
		existing_count = frappe.db.count("SmartEdge Material Receipt", {"idempotency_key": ["like", f"{base_key}-%"]})
		if existing_count >= count:
			return {"idempotent": True, "received_rolls": existing_count}

	# Lock the destination and all matching Roll rows before recalculating balances.
	frappe.db.sql("select name from `tabSmartEdge Production Plan Entry` where name=%s for update", destination.name)
	frappe.db.sql("select name from `tabSmartEdge Roll` where business_barcode=%s for update", barcode)
	groups = _group_receiving_candidates(destination, barcode)
	if roll_group:
		groups = [group for group in groups if group["roll_group"] == roll_group]
	if len(groups) != 1:
		frappe.throw(_("Select one compatible Roll Group before receiving this barcode."))
	group = groups[0]
	if count > group["pending_rolls"]:
		frappe.throw(_("Only {0} eligible Rolls remain in {1}.").format(group["pending_rolls"], group["roll_group"]))

	selected = sorted(
		group["candidates"],
		key=lambda row: (cint(row.get("roll_sequence")) if row.get("roll_sequence") is not None else 10**9, row["name"]),
	)[:count]
	if len(selected) != count:
		frappe.throw(_("The requested Roll quantity is no longer available. Refresh and try again."))

	base_key = str(idempotency_key or f"bulk-receipt-{destination.name}-{group['roll_group']}-{barcode}-{count}")
	created = []
	for index, row in enumerate(selected, start=1):
		physical = row["unique_physical_identity"]
		child_key = f"{base_key}-{physical}"
		existing = frappe.db.get_value("SmartEdge Material Receipt", {"idempotency_key": child_key}, "name")
		if existing:
			created.append(existing)
			continue
		confirm_receipt({
			"destination_plan_entry": destination.name,
			"business_barcode": barcode,
			"unique_physical_identity": physical,
			"operation_output_identity": row["operation_output_identity"],
			"received_quantity": row["pending_quantity"],
			"idempotency_key": child_key,
		})
		created.append(child_key)
	return {"idempotent": False, "roll_group": group["roll_group"], "received_rolls": len(created), "receipt_keys": created}


@frappe.whitelist()
def confirm_group_material_receipts(destination_plan_entry, selections, idempotency_key=None):
	"""Confirm several selected Roll Groups in one transaction.

	The existing single-group service remains the authoritative validator.  This
	wrapper locks the destination and rolls the complete multi-group request
	back if any selected group fails, preventing partial receipt commits.
	"""
	destination = _destination(destination_plan_entry)
	_require_planned_destination(destination)
	if isinstance(selections, str):
		try:
			selections = json.loads(selections)
		except (TypeError, ValueError):
			frappe.throw(_("Receiving selections must be valid JSON."))
	if not isinstance(selections, list) or not selections:
		frappe.throw(_("Select at least one Roll Group before receiving."))

	seen_groups = set()
	for selection in selections:
		if not isinstance(selection, dict):
			frappe.throw(_("Each receiving selection must be an object."))
		group_name = str(selection.get("roll_group") or "").strip()
		if not group_name or group_name in seen_groups:
			frappe.throw(_("Each Roll Group may be selected only once."))
		seen_groups.add(group_name)

	savepoint = "multi_group_receipt_" + frappe.generate_hash(length=10)
	frappe.db.savepoint(savepoint)
	created = []
	try:
		for selection in selections:
			result = confirm_group_material_receipt(
				destination_plan_entry=destination_plan_entry,
				business_barcode=selection.get("business_barcode"),
				roll_count=selection.get("roll_count"),
				roll_group=selection.get("roll_group"),
				idempotency_key=f"{idempotency_key or 'multi-group-receipt'}-{selection['roll_group']}",
			)
			created.append(result)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise
	else:
		frappe.db.release_savepoint(savepoint)
	return {
		"idempotent": all(result.get("idempotent") for result in created),
		"groups": created,
		"received_rolls": sum(cint(result.get("received_rolls")) for result in created),
	}


def _route_source_plan_entries(destination):
	"""Return saved upstream plan entries that can own physical outputs."""
	entries = []
	current = destination
	seen = set()
	while current and current.get("released_from_plan_entry") and current.released_from_plan_entry not in seen:
		parent_name = current.released_from_plan_entry
		seen.add(parent_name)
		entries.append(parent_name)
		current = frappe.get_doc("SmartEdge Production Plan Entry", parent_name)
	return entries


@frappe.whitelist()
def scan_physical_barcode(destination_plan_entry, physical_barcode):
	destination = _destination(destination_plan_entry)
	_require_planned_destination(destination)
	candidates = [_candidate_with_balance(row, destination) for row in _load_candidates(physical_barcode, destination, physical_only=True)]
	if not candidates:
		frappe.throw(_("No eligible physical output matches this barcode."))
	return candidates[0]


@frappe.whitelist()
def resolve_eligible_material_candidates(destination_plan_entry, barcode, physical=False):
	destination = _destination(destination_plan_entry)
	rows = [_candidate_with_balance(row, destination) for row in _load_candidates(barcode, destination, physical_only=cint(physical))]
	if not rows:
		frappe.throw(_("No eligible output matches this barcode."))
	return {"ambiguous": len(rows) > 1, "candidates": rows}


@frappe.whitelist()
def get_pending_material(destination_plan_entry):
	destination = _destination(destination_plan_entry)
	rows = []
	source_entries = _route_source_plan_entries(destination)
	roll_keys = set()
	roll_based = _destination_is_roll_based(destination)
	roll_filters = {"source_plan_entry": ["in", source_entries]} if source_entries else {}
	for name in frappe.get_all(ROLL, filters=roll_filters, pluck="name", limit_page_length=500):
		source = frappe.get_doc(ROLL, name)
		if _eligible(source, destination):
			roll_keys.add((source.source_production_job, source.source_plan_entry))
			candidate = _candidate_with_balance({**_source_fields(source), "doctype": ROLL, "name": name, "source_quantity": _source_quantity(source)}, destination)
			if candidate["pending_quantity"] > 0.000001:
				rows.append(candidate)
	lot_filters = {"plan_entry": ["in", source_entries]} if source_entries else {}
	for name in frappe.get_all(LOT, filters=lot_filters, pluck="name", limit_page_length=500):
		source = frappe.get_doc(LOT, name)
		if not roll_based and _eligible(source, destination):
			candidate = _candidate_with_balance({**_source_fields(source), "doctype": LOT, "name": name, "source_quantity": _source_quantity(source)}, destination)
			if candidate["pending_quantity"] > 0.000001:
				rows.append(candidate)
	return {"destination_plan_entry": destination.name, "candidates": rows, "total_pending_quantity": sum(row["pending_quantity"] for row in rows)}


@frappe.whitelist()
def get_receiving_context(destination_plan_entry):
	"""Return every eligible incoming physical output with receipt status."""
	destination = _destination(destination_plan_entry)
	source_entries = _route_source_plan_entries(destination)
	if not source_entries:
		from smart_edge_custom.manufacturing.planning import get_previous_mandatory_entry
		previous = get_previous_mandatory_entry(destination)
		source_entries = [previous.name] if previous else []
	rows = []
	filters_by_source = ((ROLL, "source_plan_entry"), (LOT, "plan_entry"))
	roll_keys = set()
	roll_based = _destination_is_roll_based(destination)
	for doctype, identity_field in filters_by_source:
		filters = {identity_field: ["in", source_entries]} if source_entries else {}
		for name in frappe.get_all(doctype, filters=filters, pluck="name", limit_page_length=500):
			source = frappe.get_doc(doctype, name)
			if _eligible(source, destination):
				if doctype == ROLL:
					roll_keys.add((source.source_production_job, source.source_plan_entry))
				elif roll_based:
					continue
				candidate = _candidate_with_balance({**_source_fields(source), "doctype": doctype, "name": name, "source_quantity": _source_quantity(source)}, destination)
				if candidate["received_quantity"] or candidate["pending_quantity"]:
					rows.append(candidate)
	return {
		"destination_plan_entry": destination.name,
		"candidates": rows,
		"groups": [{key: value for key, value in group.items() if key != "candidates"} for group in _summarize_roll_groups(rows)],
		"received_groups": [
			{key: value for key, value in group.items() if key != "candidates"}
			for group in _summarize_roll_groups(rows)
			if flt(group.get("received_rolls")) > 0
		],
		"received_quantity": sum(flt(row["received_quantity"]) for row in rows),
		"pending_quantity": sum(flt(row["pending_quantity"]) for row in rows),
	}


@frappe.whitelist()
def get_receipt_balances(destination_plan_entry, operation_output_identity=None):
	destination = _destination(destination_plan_entry)
	filters = {"destination_plan_entry": ["in", _receipt_destination_names(destination)]}
	if operation_output_identity:
		filters["operation_output_identity"] = operation_output_identity
	rows = frappe.get_all("SmartEdge Material Receipt", filters=filters, fields=["operation_output_identity", "received_quantity", "unique_physical_identity", "source_production_lot", "smart_edge_roll", "non_roll_production_lot"])
	roll_based = _destination_is_roll_based(destination)
	by_identity = {}
	for row in rows:
		if roll_based and not row.smart_edge_roll:
			continue
		entry = by_identity.setdefault(row.operation_output_identity, {"received_quantity": 0, "physical_identities": [], "receipt_rows": []})
		entry["receipt_rows"].append(row)
		if row.unique_physical_identity:
			entry["physical_identities"].append(row.unique_physical_identity)
	for entry in by_identity.values():
		entry["received_quantity"] = _receipt_quantity(entry.pop("receipt_rows"), roll_based=roll_based)
		entry["physical_identities"] = list(dict.fromkeys(entry["physical_identities"]))
	roll_keys = set()
	roll_based = _destination_is_roll_based(destination)
	for doctype in (ROLL, LOT):
		identity_filters = {"operation_output_identity": operation_output_identity} if operation_output_identity else {}
		for name in frappe.get_all(doctype, filters=identity_filters, pluck="name", limit_page_length=500):
			source = frappe.get_doc(doctype, name)
			if not _eligible(source, destination):
				continue
			key = (source.source_production_job, source.source_plan_entry) if doctype == ROLL else (source.production_job, source.plan_entry)
			if doctype == LOT and roll_based:
				continue
			if doctype == ROLL:
				roll_keys.add(key)
			candidate = _candidate_with_balance({**_source_fields(source), "doctype": doctype, "name": name, "source_quantity": _source_quantity(source)}, destination)
			entry = by_identity.setdefault(candidate["operation_output_identity"], {"received_quantity": 0, "physical_identities": []})
			entry.update({
				"eligible_source_quantity": candidate["available_source_quantity"],
				"pending_quantity": candidate["pending_quantity"],
				"receiving_status": candidate["receiving_status"],
			})
	total_eligible = sum(flt(value.get("eligible_source_quantity")) for value in by_identity.values())
	total_received = sum(flt(value.get("received_quantity")) for value in by_identity.values())
	return {
		"destination_plan_entry": destination.name,
		"receipts": by_identity,
		"total_eligible_source_quantity": total_eligible,
		"total_received_quantity": total_received,
		"total_pending_quantity": max(total_eligible - total_received, 0),
		"receiving_status": "Received" if total_eligible and total_eligible <= total_received + 0.000001 else "Partially Received" if total_received else "Awaiting Receipt",
	}


@frappe.whitelist()
def get_receipt_history(destination_plan_entry, limit=100):
	destination = _destination(destination_plan_entry)
	return frappe.get_all("SmartEdge Material Receipt", filters={"destination_plan_entry": destination.name}, fields="*", order_by="received_datetime desc", limit_page_length=min(cint(limit) or 100, 500))


def confirm_receipt(values):
	values = _as_dict(values)
	destination = _destination(values.get("destination_plan_entry"))
	_require_planned_destination(destination)
	if values.get("workstation") and values.get("workstation") != destination.workstation:
		frappe.throw(_("The receiving workstation does not match the saved destination workstation."))
	physical_id = values.get("unique_physical_identity") or values.get("physical_output_id")
	barcode = str(values.get("business_barcode") or values.get("barcode") or "").strip()
	if not barcode:
		frappe.throw(_("Scan or enter the barcode for the selected physical output."), title=_("Barcode Required"))
	idempotency_key = str(values.get("idempotency_key") or "").strip()
	if not idempotency_key:
		frappe.throw(_("Idempotency key is required."))
	physical_candidates = _load_candidates(barcode, destination, physical_only=True)
	business_candidates = _load_candidates(barcode, destination)
	scanned_candidates = physical_candidates or business_candidates
	if not scanned_candidates:
		frappe.throw(_("The scanned barcode does not identify an eligible output for this destination."), title=_("Invalid Barcode"))
	if physical_id:
		candidate = next((row for row in scanned_candidates if row["unique_physical_identity"] == physical_id), None)
		if not candidate:
			frappe.throw(
				_("Barcode mismatch: scanned barcode belongs to {0}, not selected Roll Master {1}.").format(
					", ".join(row["unique_physical_identity"] for row in scanned_candidates), physical_id
				),
				title=_("Barcode Mismatch"),
			)
	else:
		if len(scanned_candidates) != 1:
			frappe.throw(_("Business barcode is ambiguous; select the unique physical output before receiving."), title=_("Physical Output Selection Required"))
		candidate = scanned_candidates[0]
		physical_id = candidate["unique_physical_identity"]
	if values.get("operation_output_identity") and values.get("operation_output_identity") != candidate["operation_output_identity"]:
		frappe.throw(_("The scanned operation-output identity is obsolete or does not match the selected output."), title=_("Output Identity Mismatch"))
	existing = frappe.db.get_value("SmartEdge Material Receipt", {"idempotency_key": idempotency_key}, "name")
	if existing:
		return frappe.get_doc("SmartEdge Material Receipt", existing).as_dict()
	# Lock the destination and immutable source identity before recalculating the balance.
	frappe.db.sql("select name from `tabSmartEdge Production Plan Entry` where name=%s for update", destination.name)
	doctype = candidate["doctype"]
	frappe.db.sql(f"select name from `tab{doctype}` where name=%s for update", candidate["name"])
	if frappe.db.exists("SmartEdge Material Receipt", {"idempotency_key": idempotency_key}):
		return frappe.get_doc("SmartEdge Material Receipt", {"idempotency_key": idempotency_key}).as_dict()
	received = _receipt_totals(candidate["operation_output_identity"], destination.name, for_update=True)
	available = flt(candidate["available_source_quantity"]) - received
	quantity = flt(values.get("received_quantity"))
	if is_meter_uom(candidate["uom"]):
		quantity = round_meter_quantity(quantity)
	if quantity <= 0 or quantity > available + 0.000001:
		frappe.throw(_("Received quantity must be positive and no greater than the pending source quantity."))
	if candidate["doctype"] == ROLL and abs(quantity - available) > 0.000001:
		frappe.throw(_("A roll must be received as one physical unit; partial receiving applies to roll groups, not individual rolls."))
	savepoint = "material_receipt_" + frappe.generate_hash(length=10)
	frappe.db.savepoint(savepoint)
	try:
		receipt = frappe.get_doc({
			"doctype": "SmartEdge Material Receipt",
			"production": destination.final_eb_bom_generator,
			"source_production_job": candidate["source_production_job"],
			"source_production_lot": candidate["source_production_lot"],
			"source_operation_row": _source_plan(candidate).operation_row,
			"source_operation": candidate["source_operation"],
			"source_workstation": candidate["source_workstation"],
			"destination_plan_entry": destination.name,
			"destination_operation_row": destination.operation_row,
			"destination_operation": destination.operation,
			"destination_workstation": destination.workstation,
			"smart_edge_roll": candidate["name"] if candidate["doctype"] == ROLL else None,
			"non_roll_production_lot": candidate["name"] if candidate["doctype"] == LOT else None,
			"item": candidate["item"],
			"business_barcode": candidate["business_barcode"],
			"unique_physical_identity": candidate["unique_physical_identity"],
			"operation_output_identity": candidate["operation_output_identity"],
			"available_source_quantity": candidate["available_source_quantity"],
			"received_quantity": quantity,
			"uom": candidate["uom"],
			"source_batch": candidate["source_batch"],
			"qc_status": candidate["qc_status"],
			"received_by": frappe.session.user,
			"received_datetime": now_datetime(),
			"receipt_status": "Received",
			"idempotency_key": idempotency_key,
			"remarks": values.get("remarks"),
		})
		receipt.insert(ignore_permissions=True)
		_synchronize_roll_receipt(candidate, destination, receipt)
		# A planned barcode-enabled operation receives material before execution.
		# Reserve exactly this receipt for the destination so Start can retain its
		# existing scheduled-allocation validation.  This remains inside the same
		# savepoint, so a failed allocation rolls back the receipt as well.
		from smart_edge_custom.manufacturing.material_allocation import (
			allocate_received_material,
			mark_allocations_scheduled,
		)
		allocate_received_material(
			destination,
			quantity=quantity,
			material_receipt_ids=[receipt.name],
			idempotency_key=f"receipt-allocation-{receipt.name}",
		)
		mark_allocations_scheduled(destination.name)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise
	else:
		frappe.db.release_savepoint(savepoint)
	return receipt.as_dict()


@frappe.whitelist()
def confirm_material_receipt(**kwargs):
	return confirm_receipt(kwargs)
