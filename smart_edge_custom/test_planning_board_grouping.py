from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smart_edge_custom.manufacturing.planning import (
	assign_planning_execution_keys,
	get_planning_execution_key,
	get_partial_planning_summary,
	get_released_productions,
	get_week_start,
	is_unreleased_material_entry,
	make_operation_card,
)


class TestPlanningBoardGrouping(IntegrationTestCase):
	def test_explicit_week_is_normalized_to_monday(self):
		self.assertEqual(str(get_week_start("2026-10-19")), "2026-10-19")
		self.assertEqual(str(get_week_start("2026-10-25")), "2026-10-19")
		self.assertEqual(str(get_week_start("2027-01-01")), "2026-12-28")

	@patch("smart_edge_custom.manufacturing.planning.nowdate", return_value="2026-10-28")
	def test_missing_week_defaults_to_current_site_week(self, _nowdate):
		self.assertEqual(str(get_week_start()), "2026-10-26")

	def test_sequence_reset_creates_separate_final_eb_execution_groups(self):
		rows = [
			self.make_row("PLAN-1", "2026-10-01 09:00:00", 1),
			self.make_row("PLAN-2", "2026-10-01 09:00:01", 2),
			self.make_row("PLAN-3", "2026-10-02 09:00:00", 1),
			self.make_row("PLAN-4", "2026-10-02 09:00:01", 2),
		]
		assign_planning_execution_keys(rows)
		self.assertEqual(rows[0].execution_key, rows[1].execution_key)
		self.assertEqual(rows[2].execution_key, rows[3].execution_key)
		self.assertNotEqual(rows[0].execution_key, rows[2].execution_key)

	def test_follow_up_packing_plan_stays_in_original_execution_group(self):
		rows = [
			frappe._dict(name="EXTRUSION", final_eb_bom_generator="FEBG-1", creation="2026-11-18 10:00:00", sequence=1, planning_category="Extrusion"),
			frappe._dict(name="QC", final_eb_bom_generator="FEBG-1", creation="2026-11-18 10:00:01", sequence=2, planning_category="QC", released_from_plan_entry="EXTRUSION"),
			frappe._dict(name="PACK-1", final_eb_bom_generator="FEBG-1", creation="2026-11-18 10:00:02", sequence=3, planning_category="Packing", released_from_plan_entry="QC"),
			frappe._dict(name="PACK-2", final_eb_bom_generator="FEBG-1", creation="2026-11-18 11:00:00", sequence=3, planning_category="Packing", released_from_plan_entry="QC"),
		]
		assign_planning_execution_keys(rows)
		self.assertEqual(rows[2].execution_key, rows[0].execution_key)
		self.assertEqual(rows[3].execution_key, rows[0].execution_key)

	def test_follow_up_packing_keeps_materials_on_the_original_card(self):
		rows = [
			self.make_material_row("MATERIAL", "Compound", "WO-1"),
			self.make_row("EXTRUSION", "2026-11-18 10:00:00", 1),
			frappe._dict(
				name="QC", final_eb_bom_generator="FEBG-1", creation="2026-11-18 10:00:01",
				sequence=2, planning_category="Extrusion", released_from_plan_entry="EXTRUSION",
			),
			frappe._dict(
				name="PACK-1", final_eb_bom_generator="FEBG-1", creation="2026-11-18 10:00:02",
				sequence=3, planning_category="Packing", released_from_plan_entry="QC",
			),
			frappe._dict(
				name="PACK-2", final_eb_bom_generator="FEBG-1", creation="2026-11-18 11:00:00",
				sequence=3, planning_category="Packing", released_from_plan_entry="QC",
			),
		]
		assign_planning_execution_keys(rows)
		self.assertEqual(len({row.execution_key for row in rows}), 1)

	def test_material_executions_are_separated_by_work_order(self):
		rows = [
			frappe._dict(
				{
					"name": "PLAN-MAT-1",
					"plan_type": "Required Material",
					"work_order": "WO-1",
				}
			),
			frappe._dict(
				{
					"name": "PLAN-MAT-2",
					"plan_type": "Required Material",
					"work_order": "WO-2",
				}
			),
		]
		assign_planning_execution_keys(rows)
		self.assertNotEqual(rows[0].execution_key, rows[1].execution_key)
		self.assertEqual(get_planning_execution_key(rows[0]), ("Required Material", "WO-1"))
		self.assertEqual(get_planning_execution_key(rows[1]), ("Required Material", "WO-2"))

	def test_compound_and_base_colour_materials_share_one_mixing_execution(self):
		rows = [
			self.make_material_row("PLAN-COMPOUND", "Compound", "WO-1"),
			self.make_material_row("PLAN-COLOUR", "Base Colour", "WO-2"),
		]
		for row in rows:
			row.final_eb_bom_generator = "FEBG-1"

		assign_planning_execution_keys(rows)

		self.assertEqual(rows[0].execution_key, "production:FEBG-1:mixing")
		self.assertEqual(rows[0].execution_key, rows[1].execution_key)
		self.assertEqual(get_planning_execution_key(rows[0]), ("Final EB", "production:FEBG-1:mixing"))

	@patch("smart_edge_custom.manufacturing.planning.frappe.db.get_value", return_value="Compound")
	@patch(
		"smart_edge_custom.manufacturing.planning.get_scheduled_start_eligibility",
		return_value={"allowed": True, "message": None},
	)
	@patch("smart_edge_custom.manufacturing.planning.get_card_workstation", return_value="Mixer-1")
	def test_material_card_uses_decimal_planned_quantity(self, _workstation, _eligibility, _item_name):
		row = frappe._dict(
			{
				"name": "PLAN-MAT",
				"plan_type": "Required Material",
				"planning_category": "Mixing",
				"production_quantity": 195,
				"planned_kg": 194.55,
				"planned_meter": 3,
				"final_eb_bom_generator": "FEBG-1",
				"operation": "Mixing",
				"sequence": 0,
				"planned_batches": 3,
				"weight_per_batch": 64.85,
				"quantity_uom": "Kg",
				"material_item": "COMPOUND",
				"material_type": "Compound",
				"status": "Pending",
				"workstation": "Mixer-1",
			}
		)

		card = make_operation_card(row)

		self.assertEqual(card["planned_quantity"], 194.55)
		self.assertEqual(card["planned_weight_kg"], 194.55)

	@patch("smart_edge_custom.manufacturing.planning.frappe.db.get_value", return_value="Compound")
	@patch(
		"smart_edge_custom.manufacturing.planning.get_scheduled_start_eligibility",
		return_value={"allowed": True, "message": None},
	)
	@patch("smart_edge_custom.manufacturing.planning.get_card_workstation", return_value="Mixer-1")
	def test_material_card_preserves_linked_finished_product_identity(self, _workstation, _eligibility, _item_name):
		row = frappe._dict(
			{
				"name": "PLAN-MAT",
				"plan_type": "Required Material",
				"planning_category": "Mixing",
				"production_quantity": 195,
				"planned_kg": 194.55,
				"final_eb_bom_generator": "FEBG-1",
				"finished_item": "FG-001",
				"finished_item_name": "Finished Product",
				"finished_product_quantity": 3000,
				"finished_product_uom": "Meter",
				"finished_product_weight_kg": 59.4,
				"operation": "Mixing",
				"sequence": 0,
				"planned_batches": 3,
				"weight_per_batch": 64.85,
				"quantity_uom": "Kg",
				"material_item": "COMPOUND",
				"material_type": "Compound",
				"status": "Pending",
				"workstation": "Mixer-1",
			}
		)

		card = make_operation_card(row)

		self.assertEqual(card["finished_item"], "COMPOUND")
		self.assertEqual(card["production_finished_item"], "FG-001")
		self.assertEqual(card["production_finished_item_name"], "Finished Product")
		self.assertEqual(card["production_quantity"], 3000)
		self.assertEqual(card["production_uom"], "Meter")
		self.assertEqual(card["production_weight_kg"], 59.4)

	def test_material_processes_share_parent_card_without_changing_fg_sequences(self):
		rows = [
			self.make_material_row("PLAN-SHADE", "Base Colour", "WO-SHADE"),
			self.make_row("PLAN-FINAL-1", "2026-10-01 09:00:02", 1),
			self.make_material_row("PLAN-COMPOUND", "Compound", "WO-COMPOUND"),
			self.make_row("PLAN-FINAL-2", "2026-10-01 09:00:03", 2),
		]

		assign_planning_execution_keys(rows)

		self.assertEqual(len({row.execution_key for row in rows}), 1)
		self.assertEqual(get_planning_execution_key(rows[0]), get_planning_execution_key(rows[1]))
		sequences = {row.name: row.board_sequence for row in rows}
		self.assertEqual(sequences["PLAN-COMPOUND"], 1)
		self.assertEqual(sequences["PLAN-SHADE"], 2)
		self.assertEqual(sequences["PLAN-FINAL-1"], 3)
		self.assertEqual(sequences["PLAN-FINAL-2"], 4)
		self.assertEqual([row.sequence for row in rows if row.plan_type == "Final EB"], [1, 2])

	def test_materials_attach_only_to_latest_execution_and_correct_parent(self):
		rows = [
			self.make_row("OLD-1", "2026-10-01 09:00:00", 1),
			self.make_row("OLD-2", "2026-10-01 09:00:01", 2),
			self.make_row("NEW-1", "2026-10-02 09:00:00", 1),
			self.make_row("NEW-2", "2026-10-02 09:00:01", 2),
			self.make_material_row("MAT-1", "Compound", "WO-1"),
			self.make_material_row("MAT-2", "Base Colour", "WO-2"),
		]
		other = self.make_material_row("OTHER-MAT", "Compound", "WO-OTHER")
		other.final_eb_bom_generator = "FEBG-OTHER"
		rows.append(other)
		assign_planning_execution_keys(rows)
		self.assertNotEqual(rows[0].execution_key, rows[2].execution_key)
		self.assertEqual(rows[4].execution_key, rows[2].execution_key)
		self.assertEqual(rows[5].execution_key, rows[2].execution_key)
		self.assertEqual(other.execution_key, "material:WO-OTHER")

	def test_linked_material_is_hidden_until_finished_product_release(self):
		material = self.make_material_row("PLAN-COMPOUND", "Compound", "WO-COMPOUND")
		released = get_released_productions([material])

		self.assertTrue(is_unreleased_material_entry(material, released))

		final = self.make_row("PLAN-FINAL-1", "2026-10-01 09:00:02", 1)
		released = get_released_productions([material, final])
		self.assertFalse(is_unreleased_material_entry(material, released))

	@patch("smart_edge_custom.manufacturing.planning.frappe.get_all")
	def test_partial_planning_counts_distinct_required_route_steps(self, get_all):
		get_all.side_effect = [
			[
				frappe._dict(parent="FEBG-1", name="ROUTE-1", operation="Mixing", idx=1),
				frappe._dict(parent="FEBG-1", name="ROUTE-2", operation="Mixing", idx=2),
				frappe._dict(parent="FEBG-1", name="ROUTE-3", operation="Packing", idx=3),
			],
			[
				frappe._dict(final_eb_bom_generator="FEBG-1", operation_row="ROUTE-1", status="Completed"),
				frappe._dict(final_eb_bom_generator="FEBG-1", operation_row="ROUTE-1", status="Completed"),
				frappe._dict(final_eb_bom_generator="FEBG-1", operation_row="ROUTE-2", status="Planned"),
			],
			[],
		]

		self.assertEqual(
			get_partial_planning_summary({"FEBG-1"}),
			{
				"FEBG-1": {
					"planned_count": 2,
					"completed_count": 1,
					"total_count": 3,
					"unplanned_count": 1,
					"unplanned_operations": ["Packing"],
				}
			},
		)

	@patch("smart_edge_custom.manufacturing.planning.frappe.get_all")
	def test_ready_without_schedule_is_not_accounted_as_planned(self, get_all):
		get_all.side_effect = [
			[frappe._dict(parent="FEBG-1", name="ROUTE-1", operation="Packing", idx=1)],
			[frappe._dict(final_eb_bom_generator="FEBG-1", operation_row="ROUTE-1", status="Ready")],
			[],
		]

		self.assertEqual(get_partial_planning_summary({"FEBG-1"}), {})

	@patch("smart_edge_custom.manufacturing.planning.frappe.get_all")
	def test_ready_with_schedule_is_accounted_as_planned(self, get_all):
		get_all.side_effect = [
			[
				frappe._dict(parent="FEBG-1", name="ROUTE-1", operation="Packing", idx=1),
				frappe._dict(parent="FEBG-1", name="ROUTE-2", operation="QC", idx=2),
			],
			[
				frappe._dict(
					final_eb_bom_generator="FEBG-1",
					operation_row="ROUTE-1",
					status="Ready",
					planned_date="2026-11-16",
				),
			],
			[],
		]

		result = get_partial_planning_summary({"FEBG-1"})
		self.assertEqual(result["FEBG-1"]["planned_count"], 1)
		self.assertEqual(result["FEBG-1"]["unplanned_operations"], ["QC"])

	@patch("smart_edge_custom.manufacturing.planning.frappe.get_all")
	def test_pending_with_schedule_is_accounted_as_planned(self, get_all):
		get_all.side_effect = [
			[
				frappe._dict(parent="FEBG-1", name="ROUTE-1", operation="Mixing", idx=1),
				frappe._dict(parent="FEBG-1", name="ROUTE-2", operation="Packing", idx=2),
			],
			[
				frappe._dict(
					name="PLAN-1",
					final_eb_bom_generator="FEBG-1",
					operation_row="ROUTE-1",
					status="Pending",
					planned_date="2026-11-16",
				),
			],
			[],
		]

		result = get_partial_planning_summary({"FEBG-1"})
		self.assertEqual(result["FEBG-1"]["planned_count"], 1)
		self.assertEqual(result["FEBG-1"]["unplanned_count"], 1)

	@patch("smart_edge_custom.manufacturing.planning.frappe.get_all")
	def test_completed_material_operation_counts_toward_partial_route(self, get_all):
		get_all.side_effect = [
			[
				frappe._dict(parent="FEBG-1", name="ROUTE-1", operation="Extrusion", idx=1),
				frappe._dict(parent="FEBG-1", name="ROUTE-2", operation="QC", idx=2),
				frappe._dict(parent="FEBG-1", name="ROUTE-3", operation="Packing", idx=3),
			],
			[
				frappe._dict(
					name="MAT-1",
					final_eb_bom_generator="FEBG-1",
					operation_row=None,
					operation="Base Colour Mixing",
					plan_type="Required Material",
					material_type="Base Colour",
					status="Completed",
				),
				frappe._dict(name="PLAN-1", final_eb_bom_generator="FEBG-1", operation_row="ROUTE-1", status="Pending"),
				frappe._dict(name="PLAN-2", final_eb_bom_generator="FEBG-1", operation_row="ROUTE-2", status="Pending"),
				frappe._dict(name="PLAN-3", final_eb_bom_generator="FEBG-1", operation_row="ROUTE-3", status="Pending"),
			],
			[],
		]

		result = get_partial_planning_summary({"FEBG-1"})
		self.assertEqual(result["FEBG-1"]["total_count"], 4)
		self.assertEqual(result["FEBG-1"]["completed_count"], 1)
		self.assertEqual(result["FEBG-1"]["unplanned_count"], 3)

	@patch("smart_edge_custom.manufacturing.planning.frappe.get_all")
	def test_partial_planning_summary_omits_unplanned_and_fully_planned_routes(self, get_all):
		get_all.side_effect = [
			[
				frappe._dict(parent="FEBG-1", name="ROUTE-1", operation="Mixing", idx=1),
				frappe._dict(parent="FEBG-1", name="ROUTE-2", operation="Packing", idx=2),
				frappe._dict(parent="FEBG-2", name="ROUTE-3", operation="Mixing", idx=1),
			],
			[
				frappe._dict(final_eb_bom_generator="FEBG-2", operation_row="ROUTE-3"),
			],
			[],
		]

		self.assertEqual(get_partial_planning_summary({"FEBG-1", "FEBG-2"}), {})

	def make_row(self, name, creation, sequence):
		return frappe._dict(
			{
				"name": name,
				"creation": creation,
				"sequence": sequence,
				"plan_type": "Final EB",
				"final_eb_bom_generator": "FEBG-1",
			}
		)

	def make_material_row(self, name, material_type, work_order):
		return frappe._dict(
			{
				"name": name,
				"creation": "2026-10-01 09:00:00",
				"sequence": 0,
				"plan_type": "Required Material",
				"material_type": material_type,
				"work_order": work_order,
				"final_eb_bom_generator": "FEBG-1",
			}
		)
