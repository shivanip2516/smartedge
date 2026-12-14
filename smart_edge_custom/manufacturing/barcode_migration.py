"""Safe, explicit conversion of current SmartEdge business barcodes.

This module intentionally has no automatic patch hook.  Operators must run a
dry run, review the mapping, take a verified backup, and explicitly opt into
the transactional apply function.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from smart_edge_custom.manufacturing.barcode import (
	make_grouped_roll_business_barcode,
	make_production_lot_business_barcode,
)
from smart_edge_custom.manufacturing.quantity import is_meter_uom, round_meter_quantity


def _mapping(doctype, name, current, proposed, source, reason=""):
	return {
		"doctype": doctype,
		"name": name,
		"current": current or "",
		"proposed": proposed or "",
		"source": source,
		"action": "convert" if proposed and proposed != (current or "") else "unchanged" if proposed else "skip",
		"reason": reason,
	}


def _roll_mappings():
	rows = []
	for roll in frappe.get_all(
		"SmartEdge Roll",
		fields=["name", "business_barcode", "finished_item", "current_meter_quantity", "source_production_job"],
		order_by="name asc",
		limit_page_length=100000,
	):
		generator = frappe.db.get_value("SmartEdge Production Job", roll.source_production_job, "final_eb_bom_generator")
		if not generator or not roll.finished_item or flt(roll.current_meter_quantity) <= 0:
			rows.append(_mapping("SmartEdge Roll", roll.name, roll.business_barcode, None, "Roll", "Missing production, item or positive meter reference"))
			continue
		proposed = make_grouped_roll_business_barcode(roll.finished_item, roll.current_meter_quantity, generator)
		rows.append(_mapping("SmartEdge Roll", roll.name, roll.business_barcode, proposed, "Roll", ""))
	return rows


def _group_mappings():
	rows = []
	for group in frappe.get_all(
		"SmartEdge Roll Group",
		fields=["name", "business_barcode", "finished_item", "roll_size_meter", "final_eb_bom_generator"],
		order_by="name asc",
		limit_page_length=100000,
	):
		if not group.final_eb_bom_generator or not group.finished_item or flt(group.roll_size_meter) <= 0:
			rows.append(_mapping("SmartEdge Roll Group", group.name, group.business_barcode, None, "Roll Group", "Missing production, item or positive roll-size reference"))
			continue
		proposed = make_grouped_roll_business_barcode(group.finished_item, group.roll_size_meter, group.final_eb_bom_generator)
		rows.append(_mapping("SmartEdge Roll Group", group.name, group.business_barcode, proposed, "Roll Group", ""))
	return rows


def _lot_mappings():
	rows = []
	for lot in frappe.get_all(
		"SmartEdge Production Lot",
		fields=["name", "business_barcode", "finished_item", "produced_quantity", "quantity_uom", "final_eb_bom_generator", "operation", "operation_output_identity"],
		order_by="name asc",
		limit_page_length=100000,
	):
		if not is_meter_uom(lot.quantity_uom):
			rows.append(_mapping("SmartEdge Production Lot", lot.name, lot.business_barcode, None, "Production Lot", "Non-meter UOM; preserve generic barcode semantics"))
			continue
		if not lot.final_eb_bom_generator or not lot.finished_item or flt(lot.produced_quantity) <= 0:
			rows.append(_mapping("SmartEdge Production Lot", lot.name, lot.business_barcode, None, "Production Lot", "Missing production, item or positive quantity reference"))
			continue
		proposed = make_production_lot_business_barcode(
			lot.finished_item, round_meter_quantity(lot.produced_quantity), lot.quantity_uom,
			lot.final_eb_bom_generator, operation=lot.operation,
			operation_output_identity=lot.operation_output_identity,
		)
		rows.append(_mapping("SmartEdge Production Lot", lot.name, lot.business_barcode, proposed, "Production Lot", ""))
	return rows


def _collision_report(rows):
	by_doctype = defaultdict(list)
	for row in rows:
		if row["action"] == "convert":
			by_doctype[(row["doctype"], row["proposed"])].append(row)
	collisions = []
	for (doctype, value), members in by_doctype.items():
		if len(members) > 1:
			collisions.append({
				"doctype": doctype,
				"barcode": value,
				"record_names": [row["name"] for row in members],
				"expected_shared_identity": doctype == "SmartEdge Roll",
			})
	return collisions


def get_conversion_dry_run(scope="all"):
	"""Return a complete read-only conversion mapping for the current site."""
	builders = {
		"rolls": _roll_mappings,
		"groups": _group_mappings,
		"lots": _lot_mappings,
	}
	if scope == "all":
		rows = _roll_mappings() + _group_mappings() + _lot_mappings()
	elif scope in builders:
		rows = builders[scope]()
	else:
		frappe.throw(_("Unknown barcode conversion scope: {0}").format(scope))
	return {
		"read_only": True,
		"scope": scope,
		"records": rows,
		"counts": {
			"total": len(rows),
			"convert": sum(row["action"] == "convert" for row in rows),
			"unchanged": sum(row["action"] == "unchanged" for row in rows),
			"skipped": sum(row["action"] == "skip" for row in rows),
		},
		"collisions": _collision_report(rows),
		"writes_performed": 0,
	}


def apply_conversion(*, backup_verified=False, dry_run=False, scope="all"):
	"""Apply an already-reviewed mapping only after explicit backup confirmation."""
	if dry_run:
		return get_conversion_dry_run(scope)
	if not backup_verified:
		frappe.throw(_("A verified database backup is required before barcode conversion."))
	plan = get_conversion_dry_run(scope)
	if any(row["action"] == "skip" for row in plan["records"]):
		frappe.throw(_("Barcode conversion contains skipped records; resolve the dry-run findings first."))
	if any(not collision["expected_shared_identity"] for collision in plan["collisions"]):
		frappe.throw(_("Barcode conversion contains an unintended collision; resolve the dry-run findings first."))
	frappe.db.savepoint("smartedge_barcode_conversion")
	try:
		for row in plan["records"]:
			if row["action"] == "convert":
				frappe.db.set_value(row["doctype"], row["name"], "business_barcode", row["proposed"], update_modified=False)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback(save_point="smartedge_barcode_conversion")
		raise
	plan["read_only"] = False
	plan["writes_performed"] = plan["counts"]["convert"]
	return plan


def rollback_conversion(mapping):
	"""Restore values from a reviewed dry-run mapping inside one transaction."""
	if not mapping or not mapping.get("records"):
		frappe.throw(_("A reviewed barcode conversion mapping is required for rollback."))
	frappe.db.savepoint("smartedge_barcode_conversion_rollback")
	try:
		for row in mapping["records"]:
			if row.get("action") == "convert":
				frappe.db.set_value(row["doctype"], row["name"], "business_barcode", row.get("current") or None, update_modified=False)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback(save_point="smartedge_barcode_conversion_rollback")
		raise
	return {"rolled_back": sum(row.get("action") == "convert" for row in mapping["records"])}
