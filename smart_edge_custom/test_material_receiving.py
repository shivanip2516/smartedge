"""Site-backed Phase 3 receiving tests; receipts never post ERPNext stock."""

import unittest
from unittest.mock import patch

import frappe

from smart_edge_custom.manufacturing.material_receiving import (
	confirm_material_receipt,
	get_pending_material,
	get_receipt_balances,
	get_receiving_context,
	_receipt_quantity,
	resolve_eligible_material_candidates,
	scan_business_barcode,
)
from smart_edge_custom.manufacturing.material_allocation import (
	allocate_received_material,
	get_receipt_allocation_balance,
	mark_allocations_consumed,
)


class TestMaterialReceiving(unittest.TestCase):
	def setUp(self):
		self.original_user = frappe.session.user
		frappe.set_user("Administrator")
		self.source_plan = "SE-PLAN-2026-00009"
		self.roll_production = "FEBG-00003"
		suffix = frappe.generate_hash(length=8)
		self.roll_destination = self._destination(self.source_plan, f"PHASE23-QC-ROLL-{suffix}")
		self.lot_destination = self._destination("SE-PLAN-2026-00010", f"PHASE23-QC-LOT-{suffix}")

	def tearDown(self):
		frappe.set_user(self.original_user)

	def _destination(self, released_from, operation_row):
		return frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB",
			"operation_row": operation_row,
			"operation": "QC After Extrusion",
			"planning_category": "QC",
			"sequence": 2,
			"status": "Pending",
			"workstation": "QC After Extrusion",
			"production_quantity": 8500,
			"quantity_uom": "Meter",
			"released_from_plan_entry": released_from,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True).name

	def _receive(self, destination, physical, quantity, key, **extra):
		if physical and "business_barcode" not in extra:
			for doctype in ("SmartEdge Roll", "SmartEdge Production Lot"):
				barcode = frappe.db.get_value(doctype, {"physical_output_id": physical}, "business_barcode")
				if barcode:
					extra["business_barcode"] = barcode
					break
		return confirm_material_receipt(
			destination_plan_entry=destination,
			unique_physical_identity=physical,
			received_quantity=quantity,
			idempotency_key=key,
			**extra,
		)

	def test_partial_packing_consumes_only_selected_roll_allocations(self):
		"""A partial Packing completion must leave the other roll allocatable."""
		from smart_edge_custom.manufacturing import material_allocation
		rows = [
			frappe._dict(name="ALLOC-3000", smart_edge_roll="SE-ROLL-3000", status="In Process", production_job="PACK-JOB", quantity=3000),
			frappe._dict(name="ALLOC-290", smart_edge_roll="SE-ROLL-290", status="In Process", production_job="PACK-JOB", quantity=290),
		]
		with patch.object(material_allocation, "_allocation_rows", return_value=rows), patch.object(
			material_allocation.frappe.db, "set_value"
		) as set_value:
			mark_allocations_consumed("PACK-PLAN", "PACK-JOB", ["SE-ROLL-3000"])
		set_value.assert_any_call("SmartEdge Material Allocation", "ALLOC-3000", "status", "Consumed", update_modified=False)
		set_value.assert_any_call(
			"SmartEdge Material Allocation", "ALLOC-290",
			{"status": "Cancelled", "production_job": None}, update_modified=False,
		)

	def test_direct_existing_roll_reservation_regroups_after_non_packing_completion(self):
		from smart_edge_custom.manufacturing import material_allocation

		with patch.object(material_allocation, "_allocation_rows", return_value=[]), \
			patch.object(material_allocation.frappe.db, "get_value", return_value="Offline Printing"), \
			patch.object(material_allocation.frappe, "get_all", return_value=["SE-ROLL-1"]), \
			patch("smart_edge_custom.manufacturing.grouped_roll.regroup_rolls_after_operation") as regroup:
			result = mark_allocations_consumed("OFP-PLAN", "OFP-JOB")

		self.assertEqual(result, [])
		regroup.assert_called_once_with("OFP-JOB", "OFP-PLAN", roll_outputs=None)

	def test_direct_roll_reservation_does_not_regroup_packing_completion(self):
		from smart_edge_custom.manufacturing import material_allocation

		with patch.object(material_allocation, "_allocation_rows", return_value=[]), \
			patch.object(material_allocation.frappe.db, "get_value", return_value="Packing"), \
			patch.object(material_allocation.frappe, "get_all", return_value=["SE-ROLL-1"]), \
			patch("smart_edge_custom.manufacturing.grouped_roll.regroup_rolls_after_operation") as regroup:
			mark_allocations_consumed("PACK-PLAN", "PACK-JOB")

		regroup.assert_not_called()

	def test_roll_receipt_quantity_deduplicates_continuation_lineage(self):
		"""The same physical roll visible through two plan ancestors counts once."""
		rows = [
			{"unique_physical_identity": "ROLL-3000", "smart_edge_roll": "SE-ROLL-00039", "operation_output_identity": "OUT:1", "received_quantity": 3000},
			{"unique_physical_identity": "ROLL-3000", "smart_edge_roll": "SE-ROLL-00039", "operation_output_identity": "OUT:1", "received_quantity": 3000},
			{"unique_physical_identity": "ROLL-290", "smart_edge_roll": "SE-ROLL-00040", "operation_output_identity": "OUT:2", "received_quantity": 290},
		]
		self.assertEqual(_receipt_quantity(rows, roll_based=True), 3290)

	def test_identical_business_barcode_requires_physical_selection(self):
		result = scan_business_barcode(self.roll_destination, "XYZ-3000-M")
		self.assertTrue(result["ambiguous"])
		self.assertEqual({row["unique_physical_identity"] for row in result["candidates"]}, {"SE-ROLL-00004", "SE-ROLL-00005"})
		with self.assertRaisesRegex(frappe.ValidationError, "ambiguous"):
			self._receive(self.roll_destination, None, 3000, "ambiguous-1", business_barcode="XYZ-3000-M")

	def test_selected_roll_requires_matching_scanned_barcode(self):
		before = frappe.db.count("SmartEdge Material Receipt")
		with self.assertRaisesRegex(frappe.ValidationError, "Barcode mismatch"):
			self._receive(self.roll_destination, "SE-ROLL-00005", 3000, f"mismatch-{frappe.generate_hash(length=8)}", business_barcode="XYZ-2500-M")
		self.assertEqual(frappe.db.count("SmartEdge Material Receipt"), before)

	def test_receipt_requires_operator_barcode(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Scan or enter the barcode"):
			confirm_material_receipt(
				destination_plan_entry=self.roll_destination,
				unique_physical_identity="SE-ROLL-00005",
				received_quantity=3000,
				idempotency_key=f"blank-barcode-{frappe.generate_hash(length=8)}",
			)

	def test_receipt_updates_only_selected_roll_stage(self):
		selected = frappe.get_doc("SmartEdge Roll", "SE-ROLL-00006")
		other = frappe.get_doc("SmartEdge Roll", "SE-ROLL-00005")
		selected_before_history = len(selected.operation_history or [])
		other_before = {
			"stage": other.material_receiving_status,
			"history": len(other.operation_history or []),
		}
		key = f"roll-stage-{frappe.generate_hash(length=8)}"
		result = self._receive(self.roll_destination, "SE-ROLL-00006", 2500, key)
		selected.reload()
		other.reload()
		self.assertEqual(selected.material_receiving_status, "Received at QC")
		self.assertEqual(selected.current_operation, "QC After Extrusion")
		self.assertEqual(selected.current_workstation, "QC After Extrusion")
		self.assertEqual(selected.latest_material_receipt, result["name"])
		self.assertEqual(len(selected.operation_history), selected_before_history + 1)
		self.assertEqual(selected.operation_history[-1].event_type, "Material Received")
		self.assertEqual(other.material_receiving_status, other_before["stage"])
		self.assertEqual(len(other.operation_history), other_before["history"])
		with self.assertRaisesRegex(frappe.ValidationError, "pending source quantity"):
			self._receive(self.roll_destination, "SE-ROLL-00006", 2500, f"roll-stage-duplicate-{frappe.generate_hash(length=8)}")
		selected.reload()
		self.assertEqual(len(selected.operation_history), selected_before_history + 1)

	def test_multiple_roll_receipts_update_each_roll_independently(self):
		first = frappe.get_doc("SmartEdge Roll", "SE-ROLL-00004")
		second = frappe.get_doc("SmartEdge Roll", "SE-ROLL-00005")
		first_before = len(first.operation_history or [])
		second_before = len(second.operation_history or [])
		first_receipt = self._receive(self.roll_destination, "SE-ROLL-00004", 3000, f"multi-stage-1-{frappe.generate_hash(length=8)}")
		second_receipt = self._receive(self.roll_destination, "SE-ROLL-00005", 3000, f"multi-stage-2-{frappe.generate_hash(length=8)}")
		first.reload()
		second.reload()
		self.assertEqual(first.material_receiving_status, "Received at QC")
		self.assertEqual(second.material_receiving_status, "Received at QC")
		self.assertEqual(first.latest_material_receipt, first_receipt["name"])
		self.assertEqual(second.latest_material_receipt, second_receipt["name"])
		self.assertEqual(len(first.operation_history), first_before + 1)
		self.assertEqual(len(second.operation_history), second_before + 1)

	def test_receipt_and_roll_stage_rollback_together(self):
		roll = frappe.get_doc("SmartEdge Roll", "SE-ROLL-00006")
		before_stage = roll.material_receiving_status
		before_history = len(roll.operation_history or [])
		key = f"rollback-stage-{frappe.generate_hash(length=8)}"
		with patch("smart_edge_custom.manufacturing.roll_tracking._save_roll", side_effect=RuntimeError("synthetic Roll Master failure")):
			with self.assertRaisesRegex(RuntimeError, "synthetic Roll Master failure"):
				self._receive(self.roll_destination, "SE-ROLL-00006", 2500, key)
		self.assertFalse(frappe.db.exists("SmartEdge Material Receipt", {"idempotency_key": key}))
		roll.reload()
		self.assertEqual(roll.material_receiving_status, before_stage)
		self.assertEqual(len(roll.operation_history), before_history)

	def test_fresh_two_roll_receipts_persist_roll_master_stage(self):
		suffix = frappe.generate_hash(length=8)
		destination = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB",
			"operation_row": f"FRESH-ROLL-STAGE-{suffix}",
			"operation": "QC After Extrusion",
			"planning_category": "QC",
			"sequence": 2,
			"status": "Pending",
			"workstation": "QC After Extrusion",
			"production_quantity": 3290,
			"quantity_uom": "Meter",
			"released_from_plan_entry": self.source_plan,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		rolls = []
		for sequence, quantity in ((1, 3000), (2, 290)):
			rolls.append(frappe.get_doc({
				"doctype": "SmartEdge Roll",
				"finished_item": "XYZ",
				"business_barcode": f"FRESH-{suffix}-{quantity}-M",
				"physical_output_id": f"FRESH-{suffix}-ROLL-{sequence}",
				"source_production_job": "SE-JOB-2026-00007",
				"source_plan_entry": self.source_plan,
				"source_operation": "Single Mould Extrusion",
				"roll_sequence": sequence,
				"original_meter_quantity": quantity,
				"current_meter_quantity": quantity,
				"qc_status": "Pending",
				"process_status": "Available for QC",
				"packing_status": "Not Available",
				"operation_output_identity": f"FRESH-{suffix}:ROLL:{sequence}",
			}).insert(ignore_permissions=True, ignore_mandatory=True))
		for roll in rolls:
			result = self._receive(destination.name, roll.physical_output_id, roll.current_meter_quantity, f"fresh-stage-{suffix}-{roll.roll_sequence}", business_barcode=roll.business_barcode)
			persisted = frappe.get_doc("SmartEdge Roll", roll.name)
			self.assertEqual(persisted.material_receiving_status, "Received at QC")
			self.assertEqual(persisted.current_operation, "QC After Extrusion")
			self.assertEqual(persisted.current_workstation, "QC After Extrusion")
			self.assertTrue(persisted.material_received_datetime)
			self.assertEqual(persisted.material_received_by, frappe.session.user)
			self.assertEqual(persisted.latest_material_receipt, result["name"])
			self.assertEqual(persisted.operation_output_identity, roll.operation_output_identity)
			self.assertEqual(persisted.qc_status, "Pending")
			self.assertEqual(persisted.process_status, "Available for QC")

	def test_selected_confirmed_receipts_allocate_without_barcode_ambiguity(self):
		destination = frappe.get_doc("SmartEdge Production Plan Entry", self._destination(self.source_plan, f"ALLOC-SELECTED-{frappe.generate_hash(length=8)}"))
		for roll_name in ("SE-ROLL-00037", "SE-ROLL-00038"):
			roll = frappe.get_doc("SmartEdge Roll", roll_name)
			self._receive(destination.name, roll.physical_output_id, roll.current_meter_quantity, f"alloc-receipt-{frappe.generate_hash(length=8)}", business_barcode=roll.business_barcode)
		receipts = frappe.get_all(
			"SmartEdge Material Receipt",
			filters={"destination_plan_entry": destination.name, "receipt_status": "Received"},
			fields=["name", "operation_output_identity", "unique_physical_identity", "received_quantity"],
			order_by="creation asc",
		)
		self.assertEqual({row.unique_physical_identity for row in receipts}, {"FRESH-87061c21-ROLL-1", "FRESH-87061c21-ROLL-2"})
		result = allocate_received_material(
			destination,
			material_receipt_ids=[row.name for row in receipts],
			operation_output_identities=[row.operation_output_identity for row in receipts],
			physical_output_identities=[row.unique_physical_identity for row in receipts],
			idempotency_key=f"selected-receipts-{frappe.generate_hash(length=8)}",
		)
		self.assertTrue(result["allocated"])
		allocations = frappe.get_all(
			"SmartEdge Material Allocation",
			filters={"destination_plan_entry": destination.name},
			fields=["unique_physical_identity", "operation_output_identity", "quantity", "status"],
		)
		self.assertEqual({row.unique_physical_identity for row in allocations}, {"FRESH-87061c21-ROLL-1", "FRESH-87061c21-ROLL-2"})
		self.assertEqual(sum(row.quantity for row in allocations), 3290)

	def test_packing_roll_document_ids_allocate_after_receipt(self):
		"""Packing's persisted Roll IDs must resolve without rescanning barcodes."""
		suffix = frappe.generate_hash(length=8)
		packing = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"PACK-ID-{suffix}",
			"operation": "Packing", "planning_category": "Packing",
			"sequence": 3, "status": "Pending", "workstation": "Packing",
			"production_quantity": 3290, "quantity_uom": "Meter",
			"released_from_plan_entry": self.source_plan,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		rolls = []
		for sequence, quantity in ((1, 3000), (2, 290)):
			rolls.append(frappe.get_doc({
				"doctype": "SmartEdge Roll", "finished_item": "XYZ",
				"business_barcode": f"PACK-ID-{suffix}-{quantity}-M",
				"physical_output_id": f"PACK-ID-{suffix}-ROLL-{sequence}",
				"operation_output_identity": f"PACK-ID-{suffix}:ROLL:{sequence}",
				"source_production_job": "SE-JOB-2026-00007", "source_plan_entry": self.source_plan,
				"source_operation": "Single Mould Extrusion", "roll_sequence": sequence,
				"original_meter_quantity": quantity, "current_meter_quantity": quantity,
				"qc_status": "Passed", "process_status": "Available for Packing",
				"packing_status": "Available",
			}).insert(ignore_permissions=True, ignore_mandatory=True))
		for roll in rolls:
			self._receive(packing.name, roll.physical_output_id, roll.current_meter_quantity, f"pack-id-{suffix}-{roll.roll_sequence}", business_barcode=roll.business_barcode)
		result = allocate_received_material(packing, roll_ids=[rolls[1].name])
		self.assertTrue(result["allocated"])
		self.assertEqual(result["quantity"], 290)
		from smart_edge_custom.manufacturing import planning
		scheduled = planning.schedule_operation(
			packing,
			planned_date="2030-01-15",
			workstation="Packing",
			planned_start="09:00",
			duration_hours=1,
			roll_ids=[rolls[1].name],
			override_sequence=1,
		)
		self.assertEqual(scheduled["message"], "Operation scheduled.")
		self.assertEqual(frappe.db.get_value("SmartEdge Production Plan Entry", packing.name, "planned_meter"), 290)
		self.assertEqual(
			frappe.db.count("SmartEdge Material Allocation", {"destination_plan_entry": packing.name, "status": "Scheduled"}),
			1,
		)
		started = planning.start_production_job(packing.name, workstation="Packing")
		self.assertTrue(started["production_job"])
		completed = planning.complete_production_job(
			packing.name,
			completion_type="Full Completion",
			packing_roll_ids=[rolls[1].name],
			actual_qty_meter=290,
			good_qty=290,
			rejected_qty=0,
			rework_qty=0,
		)
		self.assertEqual(completed["status"], "Completed")

	def test_incremental_packing_continuation_reuses_original_receipts(self):
		"""A continuation plan schedules, starts, and completes its unconsumed roll."""
		from smart_edge_custom.manufacturing import planning
		suffix = frappe.generate_hash(length=8)
		parent = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"PACK-PARENT-{suffix}",
			"operation": "Packing", "planning_category": "Packing",
			"sequence": 3, "status": "Pending", "workstation": "Packing",
			"production_quantity": 3290, "planned_meter": 3290,
			"released_qty_meter": 3290, "quantity_uom": "Meter",
			"released_from_plan_entry": self.source_plan,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		rolls = []
		for sequence, quantity in ((1, 3000), (2, 290)):
			rolls.append(frappe.get_doc({
				"doctype": "SmartEdge Roll", "finished_item": "XYZ",
				"business_barcode": f"PACK-CONT-{suffix}-{quantity}-M",
				"physical_output_id": f"PACK-CONT-{suffix}-ROLL-{sequence}",
				"operation_output_identity": f"PACK-CONT-{suffix}:ROLL:{sequence}",
				"source_production_job": "SE-JOB-2026-00007", "source_plan_entry": self.source_plan,
				"source_operation": "Single Mould Extrusion", "roll_sequence": sequence,
				"original_meter_quantity": quantity, "current_meter_quantity": quantity,
				"qc_status": "Passed", "process_status": "Available for Packing",
				"packing_status": "Available",
			}).insert(ignore_permissions=True, ignore_mandatory=True))
		for roll in rolls:
			self._receive(parent.name, roll.physical_output_id, roll.current_meter_quantity, f"pack-cont-{suffix}-{roll.roll_sequence}", business_barcode=roll.business_barcode)

		allocate_received_material(parent, roll_ids=[rolls[0].name])
		planning.schedule_operation(parent, "2030-02-15", "Packing", planned_start="09:00", duration_hours=1, override_sequence=1, roll_ids=[rolls[0].name])
		planning.start_production_job(parent.name, workstation="Packing")
		first = planning.complete_production_job(
			parent.name, completion_type="Full Completion", actual_qty_meter=3000,
			good_qty=3000, rejected_qty=0, rework_qty=0, packing_roll_ids=[rolls[0].name],
		)
		self.assertEqual(first["status"], "Completed")
		rolls[0].reload(); rolls[1].reload()
		self.assertEqual(rolls[0].process_status, "Packed")
		self.assertNotEqual(rolls[1].process_status, "Packed")

		parent.reload()
		continuation = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"PACK-CONT-{suffix}",
			"operation": "Packing", "planning_category": "Packing",
			"sequence": 3, "status": "Ready", "workstation": "Packing",
			"production_quantity": 290, "planned_meter": 290,
			"released_qty_meter": 290, "quantity_uom": "Meter",
			"released_from_plan_entry": parent.name,
			"released_from_production_job": parent.production_job,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		# No receipt is created for the continuation. The original parent receipt
		# must remain authoritative through the saved plan lineage.
		allocate_received_material(continuation, roll_ids=[rolls[1].name])
		planning.schedule_operation(continuation, "2030-02-16", "Packing", planned_start="09:00", duration_hours=1, override_sequence=1, roll_ids=[rolls[1].name])
		planning.start_production_job(continuation.name, workstation="Packing")
		last = planning.complete_production_job(
			continuation.name, completion_type="Full Completion", actual_qty_meter=290,
			good_qty=290, rejected_qty=0, rework_qty=0, packing_roll_ids=[rolls[1].name],
		)
		self.assertEqual(last["status"], "Completed")
		rolls[0].reload(); rolls[1].reload()
		self.assertEqual(rolls[0].process_status, "Packed")
		self.assertEqual(rolls[1].process_status, "Packed")
		self.assertEqual(
			frappe.db.count("SmartEdge Material Receipt", {"destination_plan_entry": parent.name}),
			2,
		)

	def test_downstream_receiving_keeps_qc_rolls_individual(self):
		suffix = frappe.generate_hash(length=8)
		qc = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"QC-ROLLS-{suffix}",
			"operation": "QC After Extrusion", "planning_category": "QC",
			"sequence": 2, "status": "Completed", "workstation": "QC After Extrusion",
			"production_quantity": 3290, "quantity_uom": "Meter",
			"released_from_plan_entry": self.source_plan,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		packing = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"PACK-ROLLS-{suffix}",
			"operation": "Packing", "planning_category": "Packing",
			"sequence": 3, "status": "Pending", "workstation": "Packing",
			"production_quantity": 3290, "quantity_uom": "Meter",
			"released_from_plan_entry": qc.name,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		rolls = []
		for sequence, quantity in ((1, 3000), (2, 290)):
			rolls.append(frappe.get_doc({
				"doctype": "SmartEdge Roll", "finished_item": "XYZ",
				"business_barcode": f"DOWNSTREAM-{suffix}-{quantity}-M",
				"physical_output_id": f"DOWNSTREAM-{suffix}-ROLL-{sequence}",
				"operation_output_identity": f"DOWNSTREAM-{suffix}:ROLL:{sequence}",
				"source_production_job": "SE-JOB-2026-00007", "source_plan_entry": self.source_plan,
				"source_operation": "Single Mould Extrusion", "roll_sequence": sequence,
				"original_meter_quantity": quantity, "current_meter_quantity": quantity,
				"qc_status": "Passed", "process_status": "Available for Packing",
				"packing_status": "Available",
			}).insert(ignore_permissions=True, ignore_mandatory=True))
		context = get_receiving_context(packing.name)
		candidate_ids = {row["unique_physical_identity"] for row in context["candidates"]}
		self.assertTrue({row.physical_output_id for row in rolls}.issubset(candidate_ids))
		self.assertEqual({row["doctype"] for row in context["candidates"]}, {"SmartEdge Roll"})
		self.assertGreaterEqual(context["pending_quantity"], 3290)
		receipt = self._receive(
			packing.name, rolls[0].physical_output_id, 3000,
			f"downstream-roll-receipt-{suffix}", business_barcode=rolls[0].business_barcode,
		)
		rolls[0].reload()
		self.assertEqual(rolls[0].material_receiving_status, "Received at Packing")
		self.assertEqual(rolls[0].current_operation, "Packing")
		self.assertEqual(rolls[0].current_workstation, "Packing")
		self.assertEqual(rolls[0].latest_material_receipt, receipt["name"])
		self.assertEqual(rolls[1].material_receiving_status or "Not Received", "Not Received")

	def test_roll_parent_lot_is_excluded_from_receiving_totals(self):
		suffix = frappe.generate_hash(length=8)
		destination = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"ROLL-PARENT-EXCLUDE-{suffix}",
			"operation": "QC After Extrusion", "planning_category": "QC",
			"sequence": 2, "status": "Pending", "workstation": "QC After Extrusion",
			"production_quantity": 3290, "quantity_uom": "Meter",
			"released_from_plan_entry": "SE-PLAN-2026-00010",
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		rolls = []
		for sequence, quantity in ((1, 3000), (2, 290)):
			rolls.append(frappe.get_doc({
				"doctype": "SmartEdge Roll", "finished_item": "XYZ",
				"business_barcode": f"PARENT-EXCLUDE-{suffix}-{quantity}-M",
				"physical_output_id": f"PARENT-EXCLUDE-{suffix}-ROLL-{sequence}",
				"operation_output_identity": f"PARENT-EXCLUDE-{suffix}:ROLL:{sequence}",
				"source_production_job": "SE-JOB-2026-00008", "source_plan_entry": "SE-PLAN-2026-00010",
				"source_production_lot": "EXT-SE-JOB-2026-00008-02",
				"source_operation": "Dynamic Compound Extrusion", "roll_sequence": sequence,
				"original_meter_quantity": quantity, "current_meter_quantity": quantity,
				"qc_status": "Pending", "process_status": "Available for QC", "packing_status": "Not Available",
			}).insert(ignore_permissions=True, ignore_mandatory=True))
		context = get_receiving_context(destination.name)
		target_ids = {row.physical_output_id for row in rolls}
		target_rows = [row for row in context["candidates"] if row["unique_physical_identity"] in target_ids]
		self.assertEqual({row["name"] for row in target_rows}, {row.name for row in rolls})
		self.assertEqual({row["doctype"] for row in context["candidates"]}, {"SmartEdge Roll"})
		self.assertEqual(sum(row["pending_quantity"] for row in target_rows), 3290)
		with self.assertRaisesRegex(frappe.ValidationError, "No eligible"):
			resolve_eligible_material_candidates(destination.name, "XYZ-8500-M")
		self._receive(destination.name, rolls[1].physical_output_id, 290, f"parent-exclude-290-{suffix}", business_barcode=rolls[1].business_barcode)
		context = get_receiving_context(destination.name)
		target_rows = [row for row in context["candidates"] if row["unique_physical_identity"] in target_ids]
		self.assertEqual(sum(row["received_quantity"] for row in target_rows), 290)
		self.assertEqual(sum(row["pending_quantity"] for row in target_rows), 3000)
		self._receive(destination.name, rolls[0].physical_output_id, 3000, f"parent-exclude-3000-{suffix}", business_barcode=rolls[0].business_barcode)
		context = get_receiving_context(destination.name)
		target_rows = [row for row in context["candidates"] if row["unique_physical_identity"] in target_ids]
		self.assertEqual(sum(row["received_quantity"] for row in target_rows), 3290)
		self.assertEqual(sum(row["pending_quantity"] for row in target_rows), 0)

	def test_selected_confirmed_receipts_schedule_without_ambiguity(self):
		from smart_edge_custom.manufacturing import planning
		destination = frappe.get_doc("SmartEdge Production Plan Entry", self._destination(self.source_plan, f"SCHEDULE-SELECTED-{frappe.generate_hash(length=8)}"))
		for roll_name in ("SE-ROLL-00037", "SE-ROLL-00038"):
			roll = frappe.get_doc("SmartEdge Roll", roll_name)
			self._receive(destination.name, roll.physical_output_id, roll.current_meter_quantity, f"schedule-receipt-{frappe.generate_hash(length=8)}", business_barcode=roll.business_barcode)
		receipts = frappe.get_all(
			"SmartEdge Material Receipt",
			filters={"destination_plan_entry": destination.name, "receipt_status": "Received"},
			fields=["name", "operation_output_identity", "unique_physical_identity"],
		)
		result = planning.schedule_operation(
			destination,
			planned_date="2026-12-01",
			workstation="QC After Extrusion",
			planned_start="09:00",
			duration_hours=1,
			override_sequence=1,
			material_receipt_ids=[row.name for row in receipts],
			operation_output_identities=[row.operation_output_identity for row in receipts],
			physical_output_identities=[row.unique_physical_identity for row in receipts],
		)
		self.assertEqual(result["message"], "Operation scheduled.")
		self.assertEqual(frappe.db.get_value("SmartEdge Production Plan Entry", destination.name, "status"), "Planned")
		self.assertEqual(
			frappe.db.count("SmartEdge Material Allocation", {"destination_plan_entry": destination.name, "status": "Scheduled"}),
			2,
		)

	def test_individual_rolls_and_partial_group_receiving(self):
		before = frappe.db.count("SmartEdge Material Receipt")
		first = self._receive(self.roll_destination, "SE-ROLL-00004", 3000, f"roll-1-{frappe.generate_hash(length=8)}")
		second = self._receive(self.roll_destination, "SE-ROLL-00005", 3000, f"roll-2-{frappe.generate_hash(length=8)}")
		self.assertNotEqual(first["name"], second["name"])
		pending = get_pending_material(first["destination_plan_entry"])
		self.assertEqual({row["unique_physical_identity"] for row in pending["candidates"]}, {"SE-ROLL-00006"})
		self.assertEqual(pending["total_pending_quantity"], 2500)
		self.assertEqual(frappe.db.count("SmartEdge Material Receipt"), before + 2)

	def test_duplicate_roll_and_idempotent_retry(self):
		key = f"roll-retry-{frappe.generate_hash(length=8)}"
		first = self._receive(self.roll_destination, "SE-ROLL-00004", 3000, key)
		retry = self._receive(self.roll_destination, "SE-ROLL-00004", 3000, key)
		self.assertEqual(first["name"], retry["name"])
		with self.assertRaisesRegex(frappe.ValidationError, "pending source quantity"):
			self._receive(first["destination_plan_entry"], "SE-ROLL-00004", 3000, f"roll-duplicate-{frappe.generate_hash(length=8)}")

	def test_roll_cannot_be_split_and_wrong_destination_is_rejected(self):
		with self.assertRaisesRegex(frappe.ValidationError, "one physical unit"):
			self._receive(self.roll_destination, "SE-ROLL-00004", 1, "roll-partial")
		with self.assertRaisesRegex(frappe.ValidationError, "workstation"):
			self._receive(self.roll_destination, "SE-ROLL-00004", 3000, "wrong-workstation", workstation="Packing")

	def test_non_roll_partial_and_excess_quantity(self):
		destination = self.lot_destination
		first = self._receive(destination, "EXT-SE-JOB-2026-00008-02", 3000, f"lot-1-{frappe.generate_hash(length=8)}")
		second = self._receive(destination, "EXT-SE-JOB-2026-00008-02", 5500, f"lot-2-{frappe.generate_hash(length=8)}")
		self.assertEqual(first["operation_output_identity"], second["operation_output_identity"])
		balances = get_receipt_balances(first["destination_plan_entry"], first["operation_output_identity"])
		self.assertEqual(balances["receipts"][first["operation_output_identity"]]["received_quantity"], 8500)
		self.assertEqual(balances["total_eligible_source_quantity"], 8500)
		self.assertEqual(balances["total_pending_quantity"], 0)
		with self.assertRaisesRegex(frappe.ValidationError, "pending source quantity"):
			self._receive(first["destination_plan_entry"], "EXT-SE-JOB-2026-00008-02", 1, f"lot-excess-{frappe.generate_hash(length=8)}")

	def test_invalid_barcode_and_disabled_production(self):
		with self.assertRaisesRegex(frappe.ValidationError, "No eligible"):
			resolve_eligible_material_candidates(self.roll_destination, "NOT-A-BARCODE", physical=True)
		disabled = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry", "final_eb_bom_generator": "FEBG-00001",
			"plan_type": "Final EB", "operation_row": "PHASE23-DISABLED", "operation": "QC After Extrusion",
			"planning_category": "QC", "sequence": 2, "status": "Pending", "workstation": "QC After Extrusion",
		}).insert(ignore_permissions=True, ignore_mandatory=True).name
		with self.assertRaisesRegex(frappe.ValidationError, "disabled"):
			scan_business_barcode(disabled, "XYZ-3000-M")

	def test_wrong_production_route_is_rejected(self):
		wrong_production = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry", "final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"PHASE23-WRONG-{frappe.generate_hash(length=8)}",
			"operation": "QC After Extrusion", "planning_category": "QC", "sequence": 2,
			"status": "Pending", "workstation": "QC After Extrusion", "released_from_plan_entry": "SE-PLAN-2026-00001",
		}).insert(ignore_permissions=True, ignore_mandatory=True).name
		with self.assertRaisesRegex(frappe.ValidationError, "No eligible"):
			scan_business_barcode(wrong_production, "XYZ-3000-M")

	def test_receipt_is_a_non_stock_auditable_record(self):
		stock_entries = frappe.db.count("Stock Entry")
		bins = frappe.db.sql("select item_code, warehouse, actual_qty, stock_value from tabBin order by item_code, warehouse")
		key = f"no-stock-{frappe.generate_hash(length=8)}"
		self._receive(self.roll_destination, "SE-ROLL-00006", 2500, key)
		self.assertEqual(frappe.db.count("Stock Entry"), stock_entries)
		self.assertEqual(frappe.db.sql("select item_code, warehouse, actual_qty, stock_value from tabBin order by item_code, warehouse"), bins)
		receipt = frappe.get_all("SmartEdge Material Receipt", filters={"idempotency_key": key}, fields=["received_by", "destination_operation_row", "operation_output_identity"])[0]
		self.assertTrue(receipt.destination_operation_row.startswith("PHASE23-QC-ROLL-"))
		self.assertTrue(receipt.operation_output_identity)

	def test_receipt_is_immutable_after_creation(self):
		created = self._receive(self.roll_destination, "SE-ROLL-00006", 2500, f"immutable-{frappe.generate_hash(length=8)}")
		receipt = frappe.get_doc("SmartEdge Material Receipt", created["name"])
		receipt.received_quantity = 1
		with self.assertRaisesRegex(frappe.ValidationError, "immutable"):
			receipt.save(ignore_permissions=True)

	def test_allocation_requires_receipt_and_tracks_incremental_identity_balance(self):
		destination = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry", "final_eb_bom_generator": self.roll_production,
			"plan_type": "Final EB", "operation_row": f"PHASE4-ALLOC-{frappe.generate_hash(length=8)}",
			"operation": "QC After Extrusion", "planning_category": "QC", "sequence": 2,
			"status": "Pending", "workstation": "QC After Extrusion", "planned_meter": 3000,
			"released_from_plan_entry": self.source_plan,
		}).insert(ignore_permissions=True, ignore_mandatory=True).name
		with self.assertRaisesRegex(frappe.ValidationError, "No eligible material"):
			allocate_received_material(destination, roll_ids=["SE-ROLL-00004"])
		self._receive(destination, "SE-ROLL-00004", 3000, f"alloc-receipt-{frappe.generate_hash(length=8)}")
		result = allocate_received_material(destination, roll_ids=["SE-ROLL-00004"], idempotency_key=f"alloc-{frappe.generate_hash(length=8)}")
		self.assertTrue(result["allocated"])
		balance = get_receipt_allocation_balance(destination)
		self.assertEqual(balance["received_quantity"], 3000)
		self.assertEqual(balance["allocated_quantity"], 3000)
		self.assertEqual(balance["available_quantity"], 0)
		with self.assertRaisesRegex(frappe.ValidationError, "No eligible"):
			allocate_received_material(destination, roll_ids=["SE-ROLL-00004"])

