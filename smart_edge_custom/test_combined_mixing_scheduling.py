from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

import frappe

from smart_edge_custom.manufacturing import machine_capacity
from smart_edge_custom.manufacturing import planning


class _Entry(dict):
	def __getattr__(self, key):
		return self.get(key)

	def as_dict(self):
		return dict(self)


class TestCombinedMixingScheduling(TestCase):
	def test_combined_capacity_entry_sums_material_weights(self):
		entries = [
			_Entry(name="PLAN-C", material_type="Compound", planned_kg=129.7, planned_meter=0),
			_Entry(name="PLAN-B", material_type="Base Colour", planned_kg=600, planned_meter=0),
		]

		result = planning._make_combined_capacity_entry(entries)

		self.assertEqual(result.name, "PLAN-C")
		self.assertAlmostEqual(result.planned_kg, 729.7)
		self.assertEqual(result.quantity_uom, "Kg")

	@patch.object(planning.frappe, "get_all")
	def test_shared_sibling_is_excluded_but_external_booking_remains(self, get_all):
		get_all.side_effect = [
			[
				frappe._dict(name="PLAN-C", operation="Mixing", status="Planned", work_order=None,
					planned_start_datetime=datetime(2026, 12, 9, 9), planned_end_datetime=datetime(2026, 12, 9, 10)),
				frappe._dict(name="PLAN-EXTERNAL", operation="Extrusion", status="Planned", work_order=None,
					planned_start_datetime=datetime(2026, 12, 9, 9), planned_end_datetime=datetime(2026, 12, 9, 10)),
			],
			[],
		]

		with patch.object(planning, "ACTIVE_WORK_ORDER_STATUSES", ("Not Started", "In Process")):
			conflicts = planning.get_overlapping_entries(
				"Mixer-1",
				datetime(2026, 12, 9, 9),
				datetime(2026, 12, 9, 10),
				exclude_entries={"PLAN-C", "PLAN-B"},
			)

		self.assertEqual([row["name"] for row in conflicts], ["PLAN-EXTERNAL"])

	@patch.object(machine_capacity, "get_capacity_availability")
	def test_shared_entries_do_not_double_count_existing_machine_load(self, get_availability):
		get_availability.return_value = {
			"configured": 1,
			"net_hours": 24,
			"reservation_hours_by_reference": {},
		}
		allocations = {
			"PLAN-C": frappe._dict(workstation="Mixer-1", planned_date="2026-12-09", allocation_hours=4),
			"PLAN-B": frappe._dict(workstation="Mixer-1", planned_date="2026-12-09", allocation_hours=4),
			"PLAN-EXTERNAL": frappe._dict(workstation="Mixer-1", planned_date="2026-12-09", allocation_hours=3),
		}

		metrics = machine_capacity.get_context_capacity_metrics(
			("Mixer-1", "2026-12-09", None),
			allocations,
			excluded_plan_entries={"PLAN-C", "PLAN-B"},
		)

		self.assertEqual(metrics["total_allocated_hours"], 3)

	@patch.object(machine_capacity, "get_downtime_intervals", return_value=[])
	@patch.object(machine_capacity, "get_workstation_schedule", return_value=([], False, None, False))
	@patch.object(machine_capacity.frappe, "get_doc")
	@patch.object(machine_capacity.frappe, "get_all")
	def test_combined_reservation_is_counted_once(self, get_all, _get_doc, _get_schedule, _get_downtime):
		interval_start = datetime(2026, 12, 9, 9)
		interval_end = datetime(2026, 12, 9, 13)
		get_all.side_effect = [
			[
				frappe._dict(
					name="PLAN-C", work_order="WO-C", operation="Mixing", plan_type="Required Material",
					material_type="Compound", final_eb_bom_generator="FEBG-1",
					planned_start_datetime=interval_start, planned_end_datetime=interval_end,
				),
				frappe._dict(
					name="PLAN-B", work_order="WO-B", operation="Mixing", plan_type="Required Material",
					material_type="Base Colour", final_eb_bom_generator="FEBG-1",
					planned_start_datetime=interval_start, planned_end_datetime=interval_end,
				),
			],
			[],
		]

		reservations = machine_capacity.get_reservation_intervals(
			"Mixer-1", datetime(2026, 12, 9, 0), datetime(2026, 12, 9, 23)
		)

		self.assertEqual(len(reservations), 1)
