"""Phase 4.3 transaction-overlap tests.

Workers are separate ``bench execute`` processes.  The parent creates all
fixtures first, then releases both workers through a filesystem barrier so
the test cannot accidentally become a sequential duplicate-request test.
"""

import json
import os
import subprocess
import tempfile
import time
import unittest

import frappe

from smart_edge_custom.manufacturing.material_allocation import (
	allocate_received_material,
	get_receipt_allocation_balance,
)
from smart_edge_custom.manufacturing.material_receiving import confirm_material_receipt


SITE = "smartedge-physical-test-47"
BENCH = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
BENCH_CMD = [os.path.join(BENCH, "env", "bin", "python"), "-m", "frappe.utils.bench_helper", "frappe"]


def _write_result(path, payload):
	with open(path, "w", encoding="utf-8") as handle:
		json.dump(payload, handle, default=str)


def worker_allocate(destination, physical_id, quantity, barrier, result):
	"""Separate-process worker used by C1/C2/C3."""
	frappe.set_user("Administrator")
	ready = result + ".ready"
	_write_result(ready, {"pid": os.getpid()})
	deadline = time.time() + 30
	while not os.path.exists(barrier) and time.time() < deadline:
		time.sleep(0.02)
	try:
		value = allocate_received_material(
			destination,
			quantity=quantity,
			roll_ids=[physical_id],
			idempotency_key=f"phase43-{os.getpid()}-{physical_id}",
		)
		frappe.db.commit()
		_write_result(result, {"status": "committed", "value": value})
	except Exception as exc:
		frappe.db.rollback()
		_write_result(result, {"status": "rejected", "error": f"{type(exc).__name__}: {exc}", "traceback": frappe.get_traceback()})
	return result


def worker_receipt(destination, physical_id, quantity, barrier, result):
	frappe.set_user("Administrator")
	ready = result + ".ready"
	_write_result(ready, {"pid": os.getpid()})
	deadline = time.time() + 30
	while not os.path.exists(barrier) and time.time() < deadline:
		time.sleep(0.02)
	try:
		value = confirm_material_receipt(
			destination_plan_entry=destination,
			unique_physical_identity=physical_id,
			received_quantity=quantity,
			idempotency_key=f"phase43-receipt-{os.getpid()}-{physical_id}",
		)
		frappe.db.commit()
		_write_result(result, {"status": "committed", "value": value})
	except Exception as exc:
		frappe.db.rollback()
		_write_result(result, {"status": "rejected", "error": f"{type(exc).__name__}: {exc}", "traceback": frappe.get_traceback()})
	return result


def worker_schedule(destination, barrier, result):
	from smart_edge_custom.manufacturing.planning import schedule_operation
	from frappe.utils import add_days, nowdate
	frappe.set_user("Administrator")
	_write_result(result + ".ready", {"pid": os.getpid()})
	deadline = time.time() + 30
	while not os.path.exists(barrier) and time.time() < deadline:
		time.sleep(0.02)
	try:
		value = schedule_operation(
			destination, planned_date=add_days(nowdate(), 1), workstation="Single Mould Extrusion",
			planned_start="09:00", duration_hours=1,
		)
		frappe.db.commit()
		_write_result(result, {"status": "committed", "value": value})
	except Exception as exc:
		frappe.db.rollback()
		_write_result(result, {"status": "rejected", "error": f"{type(exc).__name__}: {exc}", "traceback": frappe.get_traceback()})
	return result


def worker_unplan(destination, barrier, result):
	from smart_edge_custom.manufacturing.planning import unplan_operation
	frappe.set_user("Administrator")
	_write_result(result + ".ready", {"pid": os.getpid()})
	deadline = time.time() + 30
	while not os.path.exists(barrier) and time.time() < deadline:
		time.sleep(0.02)
	try:
		value = unplan_operation(destination)
		frappe.db.commit()
		_write_result(result, {"status": "committed", "value": value})
	except Exception as exc:
		frappe.db.rollback()
		_write_result(result, {"status": "rejected", "error": f"{type(exc).__name__}: {exc}", "traceback": frappe.get_traceback()})
	return result


def worker_complete(destination, barrier, result):
	from smart_edge_custom.manufacturing.planning import complete_production_job
	frappe.set_user("Administrator")
	_write_result(result + ".ready", {"pid": os.getpid()})
	deadline = time.time() + 30
	while not os.path.exists(barrier) and time.time() < deadline:
		time.sleep(0.02)
	try:
		value = complete_production_job(
			destination, actual_qty_meter=3000, actual_qty_kg=3000, good_qty=3000,
			roll_count=1, roll_packing_details=[{"roll_no": 1, "meter_quantity": 3000}],
		)
		frappe.db.commit()
		_write_result(result, {"status": "committed", "value": value})
	except Exception as exc:
		frappe.db.rollback()
		_write_result(result, {"status": "rejected", "error": f"{type(exc).__name__}: {exc}", "traceback": frappe.get_traceback()})
	return result


class TestPhase43Concurrency(unittest.TestCase):
	"""C1-C3 use real service entry points and independent DB connections."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.created = {"SmartEdge Material Receipt": [], "SmartEdge Material Allocation": [], "SmartEdge Production Plan Entry": []}
		self.created_jobs = []
		self.created_lots = []
		self.created_rolls = []
		self.created_batches = []
		self.created_wip = []
		self.created_capacity_rates = []
		self.original_batch_flag = frappe.db.get_value("Item", "XYZ", "has_batch_no")
		self.source_plan = "SE-PLAN-2026-00009"
		self.generator = "FEBG-00003"

	def tearDown(self):
		# These tests create only receipt/allocation/plan rows; no stock or WIP
		# records are created.  Allocation deletion is intentionally scoped to
		# this test's generated names because the production DocType is immutable.
		for name in self.created["SmartEdge Material Allocation"]:
			frappe.db.sql("delete from `tabSmartEdge Material Allocation` where name=%s", name)
		for name in self.created["SmartEdge Material Receipt"]:
			frappe.db.sql("delete from `tabSmartEdge Material Receipt` where name=%s", name)
		for name in self.created["SmartEdge Production Plan Entry"]:
			frappe.db.sql("delete from `tabSmartEdge Production Plan Entry` where name=%s", name)
		for table, names in (
			("tabSmartEdge WIP Ledger Entry", self.created_wip),
			("tabSmartEdge Batch Genealogy Movement", []),
			("tabBatch", self.created_batches),
			("tabSmartEdge Roll", self.created_rolls),
			("tabSmartEdge Production Lot", self.created_lots),
			("tabSmartEdge Production Job", self.created_jobs),
		):
			for name in names:
				frappe.db.sql(f"delete from `{table}` where name=%s", name)
		for name in self.created_capacity_rates:
			frappe.db.sql("delete from `tabSmartEdge Workstation Capacity Rate` where name=%s", name)
		frappe.db.set_value("Item", "XYZ", "has_batch_no", self.original_batch_flag, update_modified=False)
		frappe.db.commit()

	def _destination(self, label, source_plan=None):
		name = frappe.get_doc({
			"doctype": "SmartEdge Production Plan Entry",
			"final_eb_bom_generator": self.generator,
			"plan_type": "Final EB",
			"operation_row": f"PHASE43-{label}-{frappe.generate_hash(length=8)}",
			"operation": "QC After Extrusion",
			"planning_category": "QC",
			"sequence": 2,
			"status": "Pending",
			"workstation": "QC After Extrusion",
			"production_quantity": 9000,
			"planned_meter": 9000,
			"quantity_uom": "Meter",
			"released_from_plan_entry": source_plan or self.source_plan,
			"stock_movement_type": "Non-Stock Operation",
		}).insert(ignore_permissions=True, ignore_mandatory=True).name
		self.created["SmartEdge Production Plan Entry"].append(name)
		return name

	def _receipt(self, destination, physical_id, quantity):
		barcode = None
		for doctype in ("SmartEdge Roll", "SmartEdge Production Lot"):
			barcode = frappe.db.get_value(doctype, {"physical_output_id": physical_id}, "business_barcode")
			if barcode:
				break
		row = confirm_material_receipt(
			destination_plan_entry=destination,
			unique_physical_identity=physical_id,
			received_quantity=quantity,
			business_barcode=barcode,
			idempotency_key=f"phase43-fixture-{frappe.generate_hash(length=16)}",
		)
		self.created["SmartEdge Material Receipt"].append(row["name"])
		return row

	def _run_workers(self, worker, args):
		with tempfile.TemporaryDirectory(prefix="smartedge-phase43-") as directory:
			barrier = os.path.join(directory, "go")
			commands = []
			for index, values in enumerate(args):
				values = dict(values)
				worker_name = values.pop("_worker", worker)
				result = os.path.join(directory, f"result-{index}.json")
				commands.append((result, subprocess.Popen([
					*BENCH_CMD, "--site", SITE, "execute", worker_name,
					"--kwargs", json.dumps({**values, "barrier": barrier, "result": result}),
				], cwd=os.path.join(BENCH, "sites"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
			for result, process in commands:
				ready = result + ".ready"
				deadline = time.time() + 30
				while not os.path.exists(ready) and time.time() < deadline:
					time.sleep(0.02)
				self.assertTrue(os.path.exists(ready), f"worker did not reach barrier: {process.stderr.read()}")
			open(barrier, "w", encoding="utf-8").close()
			outputs = []
			for result, process in commands:
				stdout, stderr = process.communicate(timeout=60)
				self.assertEqual(process.returncode, 0, f"worker failed: {stdout}\n{stderr}")
				with open(result, encoding="utf-8") as handle:
					outputs.append(json.load(handle))
			return outputs

	def test_c1_concurrent_roll_allocation(self):
		destination = self._destination("C1")
		self._receipt(destination, "SE-ROLL-00006", 2500)
		frappe.db.commit()
		outputs = self._run_workers("smart_edge_custom.test_phase43_concurrency.worker_allocate", [
			{"destination": destination, "physical_id": "SE-ROLL-00006", "quantity": 2500},
			{"destination": destination, "physical_id": "SE-ROLL-00006", "quantity": 2500},
		])
		self.assertEqual(sum(row["status"] == "committed" for row in outputs), 1)
		rows = frappe.get_all("SmartEdge Material Allocation", filters={"destination_plan_entry": destination}, fields=["name", "quantity"])
		self.created["SmartEdge Material Allocation"] += [row.name for row in rows]
		balance = get_receipt_allocation_balance(destination)
		self.assertEqual(len(rows), 1)
		self.assertEqual(balance["allocated_quantity"], 2500)
		self.assertEqual(balance["available_quantity"], 0)

	def test_c2_concurrent_non_roll_allocation(self):
		destination = self._destination("C2", "SE-PLAN-2026-00010")
		self._receipt(destination, "EXT-SE-JOB-2026-00008-02", 6000)
		frappe.db.commit()
		outputs = self._run_workers("smart_edge_custom.test_phase43_concurrency.worker_allocate", [
			{"destination": destination, "physical_id": "EXT-SE-JOB-2026-00008-02", "quantity": 4000},
			{"destination": destination, "physical_id": "EXT-SE-JOB-2026-00008-02", "quantity": 4000},
		])
		self.assertEqual(sum(row["status"] == "committed" for row in outputs), 1)
		rows = frappe.get_all("SmartEdge Material Allocation", filters={"destination_plan_entry": destination}, fields=["name", "quantity"])
		self.created["SmartEdge Material Allocation"] += [row.name for row in rows]
		balance = get_receipt_allocation_balance(destination)
		self.assertEqual(sum(row.quantity for row in rows), 4000)
		self.assertEqual(balance["available_quantity"], 2000)
		self.assertLessEqual(balance["allocated_quantity"], 6000)

	def test_c3_concurrent_receipt_and_allocation(self):
		destination = self._destination("C3")
		frappe.db.commit()
		outputs = self._run_workers(
			"smart_edge_custom.test_phase43_concurrency.worker_allocate",
			[{"destination": destination, "physical_id": "SE-ROLL-00006", "quantity": 2500},
			 {"_worker": "smart_edge_custom.test_phase43_concurrency.worker_receipt",
			  "destination": destination, "physical_id": "SE-ROLL-00006", "quantity": 2500}],
		)
		self.assertEqual(len(outputs), 2)
		balance = get_receipt_allocation_balance(destination)
		self.assertLessEqual(balance["allocated_quantity"], balance["received_quantity"])
		self.assertEqual(balance["received_quantity"], 2500)
		rows = frappe.get_all("SmartEdge Material Allocation", {"destination_plan_entry": destination})
		self.created["SmartEdge Material Allocation"] += [row.name for row in rows]
		frappe.db.commit()

	def test_c4_concurrent_scheduling(self):
		destination = self._destination("C4", "SE-PLAN-2026-00010")
		capacity_rate = frappe.get_doc({
			"doctype": "SmartEdge Workstation Capacity Rate",
			"workstation": "Single Mould Extrusion", "operation": "Single Mould Extrusion",
			"company": frappe.db.get_value("Final EB BOM Generator", self.generator, "company"),
			"capacity_rate": 10000, "capacity_uom": "Meter/Hour", "enabled": 1,
			"product_size": "PHYS-TEST-SIZE",
		}).insert(ignore_permissions=True, ignore_mandatory=True)
		self.created_capacity_rates.append(capacity_rate.name)
		# The disposable site uses the actual non-roll source route at 000010;
		# keep this fixture's route identity explicit and isolated.
		frappe.db.set_value("SmartEdge Production Plan Entry", destination, {
			"operation": "Single Mould Extrusion", "planning_category": "Extrusion",
			"workstation": "Single Mould Extrusion", "released_from_plan_entry": "SE-PLAN-2026-00010",
			"planned_meter": 3000, "production_quantity": 3000,
		}, update_modified=False)
		self._receipt(destination, "EXT-SE-JOB-2026-00008-02", 3000)
		allocation = allocate_received_material(destination, quantity=3000, roll_ids=["EXT-SE-JOB-2026-00008-02"], idempotency_key=f"phase43-c4-{frappe.generate_hash(length=8)}")
		rows = frappe.get_all("SmartEdge Material Allocation", {"destination_plan_entry": destination})
		self.created["SmartEdge Material Allocation"] += [row.name for row in rows]
		frappe.db.commit()
		outputs = self._run_workers("smart_edge_custom.test_phase43_concurrency.worker_schedule", [
			{"destination": destination}, {"destination": destination},
		])
		self.assertEqual(len(outputs), 2)
		self.assertTrue(any(row["status"] == "committed" for row in outputs))
		self.assertEqual(frappe.db.count("SmartEdge Material Allocation", {"destination_plan_entry": destination}), 1)
		self.assertEqual(frappe.db.get_value("SmartEdge Production Plan Entry", destination, "status"), "Planned")

	def test_c5_concurrent_unplan_and_allocation(self):
		destination = self._destination("C5")
		self._receipt(destination, "SE-ROLL-00006", 2500)
		allocate_received_material(destination, quantity=2500, roll_ids=["SE-ROLL-00006"], idempotency_key=f"phase43-c5-{frappe.generate_hash(length=8)}")
		rows = frappe.get_all("SmartEdge Material Allocation", {"destination_plan_entry": destination})
		self.created["SmartEdge Material Allocation"] += [row.name for row in rows]
		frappe.db.commit()
		outputs = self._run_workers("smart_edge_custom.test_phase43_concurrency.worker_unplan", [
			{"destination": destination},
			{"_worker": "smart_edge_custom.test_phase43_concurrency.worker_allocate", "destination": destination, "physical_id": "SE-ROLL-00006", "quantity": 2500},
		])
		self.assertEqual(len(outputs), 2)
		active = frappe.get_all("SmartEdge Material Allocation", {"destination_plan_entry": destination, "status": ["in", ["Planned", "Scheduled", "In Process"]]})
		self.assertLessEqual(len(active), 1)
		balance = get_receipt_allocation_balance(destination)
		self.assertGreaterEqual(balance["available_quantity"], 0)

	def test_c6_concurrent_completion(self):
		from smart_edge_custom.manufacturing.planning import start_production_job
		from datetime import timedelta
		from frappe.utils import now_datetime, nowdate
		destination = self._destination("C6", "SE-PLAN-2026-00010")
		frappe.db.set_value("SmartEdge Production Plan Entry", destination, {
			"operation": "Single Mould Extrusion", "planning_category": "Extrusion",
			"workstation": "Single Mould Extrusion", "released_from_plan_entry": "SE-PLAN-2026-00010",
			"planned_meter": 3000, "production_quantity": 3000,
		}, update_modified=False)
		self._receipt(destination, "EXT-SE-JOB-2026-00008-02", 3000)
		allocate_received_material(destination, quantity=3000, roll_ids=["EXT-SE-JOB-2026-00008-02"], idempotency_key=f"phase43-c6-{frappe.generate_hash(length=8)}")
		rows = frappe.get_all("SmartEdge Material Allocation", {"destination_plan_entry": destination})
		self.created["SmartEdge Material Allocation"] += [row.name for row in rows]
		frappe.db.set_value("Item", "XYZ", "has_batch_no", 1, update_modified=False)
		start_dt = now_datetime()
		frappe.db.set_value("SmartEdge Production Plan Entry", destination, {
			"status": "Planned", "planned_date": nowdate(),
			"planned_start_datetime": start_dt, "planned_end_datetime": start_dt + timedelta(hours=1),
		}, update_modified=False)
		frappe.db.set_value("SmartEdge Material Allocation", rows[0].name, "status", "Scheduled", update_modified=False)
		start = start_production_job(destination)
		self.created_jobs.append(start["production_job"])
		frappe.db.commit()
		outputs = self._run_workers("smart_edge_custom.test_phase43_concurrency.worker_complete", [
			{"destination": destination}, {"destination": destination},
		])
		committed = [row for row in outputs if row["status"] == "committed"]
		self.assertEqual(len(committed), 2)
		job = frappe.get_doc("SmartEdge Production Job", start["production_job"])
		self.assertEqual(job.status, "Completed")
		self.assertEqual(frappe.db.count("SmartEdge Production Lot", {"production_job": job.name}), 1)
		self.assertEqual(frappe.db.count("SmartEdge Material Allocation", {"production_job": job.name}), 1)
		self.assertEqual(frappe.db.count("SmartEdge WIP Ledger Entry", {"production_job": job.name}), 1)
		lot = frappe.db.get_value("SmartEdge Production Lot", {"production_job": job.name}, "name")
		self.created_lots.append(lot)
		self.created_rolls += frappe.get_all("SmartEdge Roll", {"source_production_job": job.name}, pluck="name")
		self.created_batches += frappe.get_all("Batch", filters={"custom_operation_lot": lot}, pluck="name")
		self.created_wip += frappe.get_all("SmartEdge WIP Ledger Entry", {"production_job": job.name}, pluck="name")

	def test_partial_receipt_limits_with_explicit_physical_identities(self):
		from smart_edge_custom.manufacturing.material_receiving import get_receipt_balances
		destination = self._destination("PARTIAL")
		for index, roll in enumerate(("SE-ROLL-00004", "SE-ROLL-00005"), 1):
			self._receipt(destination, roll, 3000)
		frappe.db.commit()
		balances = get_receipt_allocation_balance(destination)
		self.assertEqual(balances["incoming_quantity"], 8500)
		self.assertEqual(balances["received_quantity"], 6000)
		self.assertEqual(balances["awaiting_receipt_quantity"], 2500)
		self.assertEqual(balances["available_quantity"], 6000)
		with self.assertRaisesRegex(frappe.ValidationError, "exceeds"):
			allocate_received_material(destination, quantity=8500, roll_ids=["SE-ROLL-00004", "SE-ROLL-00005"])
		frappe.db.rollback()
		allocate_received_material(destination, quantity=3000, roll_ids=["SE-ROLL-00004"], idempotency_key=f"phase43-partial-{frappe.generate_hash(length=8)}")
		frappe.db.commit()
		balance = get_receipt_allocation_balance(destination)
		self.assertEqual(balance["allocated_quantity"], 3000)
		self.assertEqual(balance["available_quantity"], 3000)
		with self.assertRaisesRegex(frappe.ValidationError, "exceeds|split"):
			allocate_received_material(destination, quantity=4000, roll_ids=["SE-ROLL-00005"])
		frappe.db.rollback()
		self._receipt(destination, "SE-ROLL-00006", 2500)
		balance = get_receipt_allocation_balance(destination)
		self.assertEqual(balance["received_quantity"], 8500)
		self.assertEqual(balance["allocated_quantity"], 3000)
		self.assertEqual(balance["available_quantity"], 5500)


def run_case(method):
	"""Supported-site entry point for isolated execution when the native runner
	filters this subprocess-oriented module as an unspecified legacy category."""
	case = TestPhase43Concurrency(method)
	case.setUp()
	try:
		getattr(case, method)()
	finally:
		case.tearDown()
	return {"method": method, "status": "PASS"}


def cleanup_phase43_orphans():
	"""Scoped recovery for an interrupted Phase 4.3 worker run."""
	plans = frappe.get_all(
		"SmartEdge Production Plan Entry",
		filters={"operation_row": ["like", "PHASE43-%"]},
		pluck="name",
	)
	jobs = frappe.get_all("SmartEdge Production Job", filters={"plan_entry": ["in", plans or ["__none__"]]}, pluck="name")
	lots = frappe.get_all("SmartEdge Production Lot", filters={"production_job": ["in", jobs or ["__none__"]]}, pluck="name")
	rolls = frappe.get_all("SmartEdge Roll", filters={"source_production_job": ["in", jobs or ["__none__"]]}, pluck="name")
	batches = frappe.get_all("Batch", filters={"custom_operation_lot": ["in", lots or ["__none__"]]}, pluck="name")
	wip = frappe.get_all("SmartEdge WIP Ledger Entry", filters={"production_job": ["in", jobs or ["__none__"]]}, pluck="name")
	for table, field, values in (
		("tabSmartEdge WIP Ledger Entry", "name", wip),
		("tabBatch", "name", batches),
		("tabSmartEdge Roll", "name", rolls),
		("tabSmartEdge Production Lot", "name", lots),
		("tabSmartEdge Production Job", "name", jobs),
	):
		for value in values:
			frappe.db.sql(f"delete from `{table}` where `{field}`=%s", value)
	for table in ("tabSmartEdge Material Allocation", "tabSmartEdge Material Receipt"):
		for plan in plans:
			frappe.db.sql(f"delete from `{table}` where destination_plan_entry=%s", plan)
	for plan in plans:
		frappe.db.sql("delete from `tabSmartEdge Production Plan Entry` where name=%s", plan)
	# C6 can create its first roll before the parent test process receives the
	# result file.  This exact generated name is the only orphan observed from
	# the interrupted run; remove its child history with it.
	frappe.db.sql("delete from `tabSmartEdge Roll Operation History` where parent=%s", "SE-ROLL-00010")
	frappe.db.sql("delete from `tabSmartEdge Roll` where name=%s", "SE-ROLL-00010")
	frappe.db.commit()
	return {"plans": plans, "jobs": jobs, "lots": lots, "rolls": rolls, "batches": batches, "wip": wip}


if __name__ == "__main__":
	unittest.main()
