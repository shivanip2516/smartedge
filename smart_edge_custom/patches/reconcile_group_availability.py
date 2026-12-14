"""Reconcile Roll Group availability after the QC/receipt eligibility correction."""

import frappe


def execute():
	from smart_edge_custom.manufacturing.grouped_roll import reconcile_group

	for group_name in frappe.get_all("SmartEdge Roll Group", pluck="name"):
		reconcile_group(group_name)

	frappe.clear_cache(doctype="SmartEdge Roll Group")
