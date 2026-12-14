"""Synchronize the grouped Roll Master projection DocType definitions."""

import frappe


def execute():
	frappe.reload_doc("smart_edge_custom", "doctype", "smartedge_roll")
	frappe.reload_doc("smart_edge_custom", "doctype", "smartedge_roll_group")
	# Older local projections could be missing their deterministic key because
	# the initial creator did not assign the function argument to the field.
	# Repair only projection metadata; physical Rolls and stock are untouched.
	from smart_edge_custom.manufacturing.grouped_roll import make_grouping_key
	for group in frappe.get_all(
		"SmartEdge Roll Group",
		filters={"grouping_key": ["is", "not set"]},
		fields=[
			"name", "source_production_job", "source_batch", "final_eb_bom_generator", "finished_item",
			"roll_size_meter", "route_operation_reference", "workstation", "warehouse", "company",
			"stock_ownership", "stock_posting_mode",
		],
	):
		key = make_grouping_key(group)
		if not frappe.db.exists("SmartEdge Roll Group", {"grouping_key": key}):
			frappe.db.set_value("SmartEdge Roll Group", group.name, "grouping_key", key, update_modified=False)
	frappe.clear_cache(doctype="SmartEdge Roll")
	frappe.clear_cache(doctype="SmartEdge Roll Group")
