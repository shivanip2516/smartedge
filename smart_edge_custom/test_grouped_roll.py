import json
import unittest
from unittest.mock import patch

import frappe

from smart_edge_custom.manufacturing.grouped_roll import (
	_group_quantity_summary,
	_completion_history_event,
	get_base_roll_stock_availability,
	grouped_roll_master_enabled,
	make_grouping_key,
	PERSISTED_GROUP_QUANTITY_FIELDS,
)


class TestGroupedRollFoundation(unittest.TestCase):
	def test_completion_history_event_uses_allowed_semantic_values(self):
		self.assertEqual(_completion_history_event(frappe._dict(planning_category="Packing", operation="Any packing route")), "Packing Completed")
		self.assertEqual(_completion_history_event(frappe._dict(planning_category="Extrusion", operation="Extrusion")), "Released")
		self.assertEqual(_completion_history_event(frappe._dict(planning_category="Printing", operation="Offline Printing")), "Released")

	def test_existing_base_roll_generator_can_save_without_compound_item(self):
		"""Exercise the real document validation path on the local site data."""
		if not frappe.db.exists("Final EB BOM Generator", "FEBG-00055"):
			self.skipTest("Local smart-edge fixture FEBG-00055 is unavailable")

		source = frappe.get_doc("Final EB BOM Generator", "FEBG-00055")
		doc = frappe.copy_doc(source)
		doc.name = None
		doc.base_roll_production_method = "Utilize Existing Base Roll Stock"
		doc.compound_item = None
		doc.compound_consumption_batches = 0
		doc.shade_consumption_batches = 0
		doc.base_roll_selection = json.dumps({
			"custom_size": "0.45x22",
			"base_colour_item": "IT-000027",
			"groups": [
				{"roll_group": "SE-RGRP-00002", "roll_length": 1000, "selected_roll_count": 1, "selected_meters": 1000},
				{"roll_group": "SE-RGRP-00003", "roll_length": 2000, "selected_roll_count": 1, "selected_meters": 2000},
			],
			"total_selected_rolls": 2,
			"total_selected_meters": 3000,
		})

		try:
			doc.insert(ignore_permissions=True)
			doc.reload()
			self.assertEqual(doc.base_roll_production_method, "Utilize Existing Base Roll Stock")
			self.assertEqual(json.loads(doc.base_roll_selection)["total_selected_meters"], 3000)
			self.assertFalse(doc.compound_item)
		finally:
			if doc.name and frappe.db.exists("Final EB BOM Generator", doc.name):
				frappe.delete_doc("Final EB BOM Generator", doc.name, force=True, ignore_permissions=True)
				frappe.db.commit()

		so_doc = frappe.copy_doc(frappe.get_doc("Final EB BOM Generator", "FEBG-00050"))
		so_doc.name = None
		so_doc.base_roll_production_method = "Utilize Existing Base Roll Stock"
		so_doc.compound_item = None
		so_doc.compound_consumption_batches = 0
		so_doc.shade_consumption_batches = 0
		so_doc.base_roll_selection = doc.base_roll_selection
		try:
			so_doc.insert(ignore_permissions=True)
			so_doc.reload()
			self.assertEqual(json.loads(so_doc.base_roll_selection)["total_selected_meters"], 3000)
		finally:
			if so_doc.name and frappe.db.exists("Final EB BOM Generator", so_doc.name):
				frappe.delete_doc("Final EB BOM Generator", so_doc.name, force=True, ignore_permissions=True)
				frappe.db.commit()

		fresh_doc = frappe.copy_doc(frappe.get_doc("Final EB BOM Generator", "FEBG-00055"))
		fresh_doc.name = None
		fresh_doc.base_roll_production_method = "Plan Fresh Production"
		fresh_doc.compound_item = None
		with self.assertRaisesRegex(frappe.ValidationError, "Compound Item is required"):
			fresh_doc.insert(ignore_permissions=True)

	def test_grouped_roll_feature_is_enabled_by_default_and_can_be_disabled(self):
		with patch.object(frappe, "conf", frappe._dict()):
			self.assertTrue(grouped_roll_master_enabled())
		with patch.object(frappe, "conf", frappe._dict(smartedge_grouped_roll_master=0)):
			self.assertFalse(grouped_roll_master_enabled())

	def test_grouping_key_is_deterministic(self):
		context = {
			"final_eb_bom_generator": "FEBG-00035",
			"finished_item": "ITEM-1",
			"roll_size_meter": 1000,
			"route_operation_reference": "ROW-1",
			"workstation": "WS-1",
			"warehouse": "WIP - CO",
			"company": "CO",
			"stock_ownership": "CO|WIP - CO",
		}
		self.assertEqual(make_grouping_key(context), make_grouping_key(dict(context)))

	def test_grouping_key_separates_size_route_and_warehouse_context(self):
		base = {
			"final_eb_bom_generator": "FEBG-00035",
			"finished_item": "ITEM-1",
			"roll_size_meter": 1000,
			"route_operation_reference": "ROW-1",
			"workstation": "WS-1",
			"warehouse": "WIP - CO",
			"company": "CO",
			"stock_ownership": "CO|WIP - CO",
		}
		for fieldname, value in (("roll_size_meter", 500), ("route_operation_reference", "ROW-2"), ("warehouse", "WIP-2 - CO")):
			variant = dict(base)
			variant[fieldname] = value
			self.assertNotEqual(make_grouping_key(base), make_grouping_key(variant), fieldname)

	def test_quantity_summary_deduplicates_receipts_and_separates_states(self):
		rolls = [
			frappe._dict(name="R-1", original_meter_quantity=100, current_meter_quantity=100, qc_status="Passed", process_status="Available for Packing", packing_status="Available"),
			frappe._dict(name="R-2", original_meter_quantity=1000, current_meter_quantity=1000, qc_status="Pending", process_status="Available for QC", packing_status="Not Available"),
			frappe._dict(name="R-3", original_meter_quantity=500, current_meter_quantity=500, qc_status="Passed", process_status="Packed", packing_status="Packed"),
		]
		receipts = [
			frappe._dict(smart_edge_roll="R-1", unique_physical_identity="P-1", received_quantity=100),
			# Continuation evidence must not count the physical Roll twice.
			frappe._dict(smart_edge_roll="R-1", unique_physical_identity="P-1", received_quantity=100),
			frappe._dict(smart_edge_roll="R-3", unique_physical_identity="P-3", received_quantity=500),
		]
		allocations = [frappe._dict(smart_edge_roll="R-3", quantity=500, status="Consumed")]

		def fake_get_all(doctype, **kwargs):
			if doctype == "SmartEdge Roll":
				return rolls
			if doctype == "SmartEdge Material Receipt":
				return receipts
			if doctype == "SmartEdge Material Allocation":
				return allocations
			return []

		with patch("smart_edge_custom.manufacturing.grouped_roll.frappe.get_all", side_effect=fake_get_all):
			result = _group_quantity_summary("GROUP-1")
		self.assertEqual(result["original_roll_count"], 3)
		self.assertEqual(result["original_meter"], 1600)
		self.assertEqual(result["received_roll_count"], 2)
		self.assertEqual(result["received_meter"], 600)
		self.assertEqual(result["awaiting_receipt_roll_count"], 1)
		self.assertEqual(result["available_roll_count"], 1)
		self.assertEqual(result["available_meter"], 100)
		self.assertEqual(result["consumed_roll_count"], 1)
		self.assertEqual(result["packed_roll_count"], 1)
		self.assertEqual(result["total_physical_roll_count"], 3)
		self.assertEqual(result["total_physical_meter"], 1600)

	def test_calculated_summary_fields_are_not_persisted_projection_fields(self):
		self.assertNotIn("total_physical_roll_count", PERSISTED_GROUP_QUANTITY_FIELDS)
		self.assertNotIn("total_physical_meter", PERSISTED_GROUP_QUANTITY_FIELDS)
		meta = frappe.get_meta("SmartEdge Roll Group")
		self.assertTrue(all(meta.has_field(fieldname) for fieldname in PERSISTED_GROUP_QUANTITY_FIELDS))

	def test_qc_passed_roll_is_available_without_downstream_receipt(self):
		rolls = [frappe._dict(
			name="R-QC-PASSED",
			original_meter_quantity=2000,
			current_meter_quantity=2000,
			qc_status="Passed",
			process_status="Available for Packing",
			packing_status="Available",
			operation_output_identity="OUTPUT-1",
		)]

		def fake_get_all(doctype, **kwargs):
			if doctype == "SmartEdge Roll":
				return rolls
			return []

		with patch("smart_edge_custom.manufacturing.grouped_roll.frappe.get_all", side_effect=fake_get_all):
			result = _group_quantity_summary("GROUP-QC-PASSED")
		self.assertEqual(result["available_roll_count"], 1)
		self.assertEqual(result["available_meter"], 2000)
		self.assertEqual(result["awaiting_receipt_roll_count"], 1)

	def test_base_roll_availability_matches_size_and_colour_across_source_items(self):
		rolls = [
			frappe._dict(name="R-A", current_roll_group="G-A", current_meter_quantity=2000, qc_status="Passed", process_status="Available for Packing", packing_status="Available", operation_output_identity="O-A"),
			frappe._dict(name="R-B", current_roll_group="G-B", current_meter_quantity=1000, qc_status="Passed", process_status="Available for Packing", packing_status="Available", operation_output_identity="O-B"),
			frappe._dict(name="R-C", current_roll_group="G-C", current_meter_quantity=500, qc_status="Passed", process_status="Available for Packing", packing_status="Available", operation_output_identity="O-C"),
		]

		def fake_get_all(doctype, **kwargs):
			if doctype == "Item":
				return ["ITEM-A", "ITEM-B"]
			if doctype == "SmartEdge Roll":
				return rolls
			if doctype == "SmartEdge Material Allocation":
				return [frappe._dict(smart_edge_roll="R-C", operation_output_identity="O-C")]
			if doctype == "SmartEdge Roll Group":
				return [
					frappe._dict(name="G-A", roll_size_meter=2000),
					frappe._dict(name="G-B", roll_size_meter=1000),
				]
			return []

		with patch("smart_edge_custom.manufacturing.grouped_roll.frappe.get_all", side_effect=fake_get_all), patch(
			"smart_edge_custom.manufacturing.grouped_roll.frappe.db.get_value", return_value="BASE-RED"
		):
			result = get_base_roll_stock_availability("2x24", "ITEM-BASE-RED")
		self.assertEqual(result["available_roll_count"], 2)
		self.assertEqual(result["available_meter"], 3000)
		self.assertEqual([row["roll_size_meter"] for row in result["groups"]], [1000, 2000])

	def test_base_roll_availability_consolidates_same_length_across_groups(self):
		rolls = [
			frappe._dict(name="R-1", current_roll_group="G-1", current_meter_quantity=1000, qc_status="Passed", process_status="Available for Packing", packing_status="Available", operation_output_identity="O-1"),
			frappe._dict(name="R-2", current_roll_group="G-2", current_meter_quantity=1000, qc_status="Passed", process_status="Available for Packing", packing_status="Available", operation_output_identity="O-2"),
			frappe._dict(name="R-3", current_roll_group="G-3", current_meter_quantity=2000, qc_status="Passed", process_status="Available for Packing", packing_status="Available", operation_output_identity="O-3"),
		]

		def fake_get_all(doctype, **kwargs):
			if doctype == "Item":
				return ["ITEM-A", "ITEM-B"]
			if doctype == "SmartEdge Roll":
				return rolls
			if doctype == "SmartEdge Roll Group":
				return [
					frappe._dict(name="G-1", roll_size_meter=1000, finished_item="ITEM-A", source_production_job="JOB-1"),
					frappe._dict(name="G-2", roll_size_meter=1000, finished_item="ITEM-B", source_production_job="JOB-2"),
					frappe._dict(name="G-3", roll_size_meter=2000, finished_item="ITEM-A", source_production_job="JOB-3"),
				]
			return []

		with patch("smart_edge_custom.manufacturing.grouped_roll.frappe.get_all", side_effect=fake_get_all), patch(
			"smart_edge_custom.manufacturing.grouped_roll.frappe.db.get_value", return_value="BASE-RED"
		):
			result = get_base_roll_stock_availability("2x24", "ITEM-BASE-RED")
		by_length = {row["roll_size_meter"]: row for row in result["groups"]}
		self.assertEqual(by_length[1000]["available_roll_count"], 2)
		self.assertEqual(by_length[1000]["available_meter"], 2000)
		self.assertEqual({row["name"] for row in by_length[1000]["source_groups"]}, {"G-1", "G-2"})
		self.assertEqual(result["available_roll_count"], 3)
		self.assertEqual(result["available_meter"], 4000)

	def test_multi_product_single_item_matches_single_product_availability(self):
		rolls = [
			frappe._dict(
				name="R-1904", finished_item="ITEM-1", current_roll_group="G-1904",
				current_meter_quantity=1904, qc_status="Passed",
				process_status="Available for Packing", packing_status="Available",
				operation_output_identity="O-1904", reserved_for_plan_entry=None,
				current_warehouse=None, source_warehouse="WIP - CO",
				source_production_job="JOB-1", source_plan_entry="PLAN-1",
				current_route_operation_reference=None, current_operation="QC After Extrusion",
			),
			frappe._dict(
				name="R-2000", finished_item="ITEM-1", current_roll_group="G-2000",
				current_meter_quantity=2000, qc_status="Passed",
				process_status="Available for Packing", packing_status="Available",
				operation_output_identity="O-2000", reserved_for_plan_entry=None,
				current_warehouse=None, source_warehouse="WIP - CO",
				source_production_job="JOB-1", source_plan_entry="PLAN-1",
				current_route_operation_reference=None, current_operation="QC After Extrusion",
			),
		]

		def fake_get_all(doctype, **kwargs):
			if doctype == "Item":
				return ["ITEM-1"]
			if doctype == "SmartEdge Roll":
				return rolls
			if doctype == "SmartEdge Material Allocation":
				return []
			if doctype == "SmartEdge Production Job":
				return [frappe._dict(name="JOB-1", company="CO", final_eb_bom_generator="FEBG-1")]
			if doctype == "SmartEdge Production Plan Entry":
				return [frappe._dict(name="PLAN-1", planning_category="Extrusion")]
			if doctype == "SmartEdge Roll Group":
				return [
					frappe._dict(name="G-1904", roll_size_meter=1904, finished_item="ITEM-1", company="CO", warehouse="Stores - CO", source_production_job="JOB-1"),
					frappe._dict(name="G-2000", roll_size_meter=2000, finished_item="ITEM-1", company="CO", warehouse="Stores - CO", source_production_job="JOB-1"),
				]
			return []

		with patch("smart_edge_custom.manufacturing.grouped_roll.frappe.get_all", side_effect=fake_get_all), patch(
			"smart_edge_custom.manufacturing.grouped_roll.frappe.db.get_value", return_value="BASE-RED"
		), patch(
			"smart_edge_custom.manufacturing.final_bom_generator.get_finished_item_configuration",
			return_value={"custom_size": "2x24", "base_colour_item": "ITEM-BASE-RED"},
		), patch("erpnext.stock.utils.get_stock_balance", return_value=5000):
			single = get_base_roll_stock_availability(
				custom_size="2x24", base_colour_item="ITEM-BASE-RED", company="CO", source_warehouse="Stores - CO"
			)
			multi = get_base_roll_stock_availability(
				base_colour_item="ITEM-BASE-RED", selected_finished_items=["ITEM-1"], company="CO", source_warehouse="Stores - CO"
			)

		self.assertEqual((multi["available_roll_count"], multi["available_meter"]), (single["available_roll_count"], single["available_meter"]))
		self.assertEqual({row["name"] for group in multi["groups"] for source in group["source_groups"] for row in source["rolls"]}, {"R-1904", "R-2000"})


if __name__ == "__main__":
	unittest.main()
