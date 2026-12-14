"""Dedicated Phase 7.2 integration runner.

This intentionally uses Frappe's normal site/database initialization through
``bench execute`` and does not invoke the global test-record preload runner.
It is disposable-site-only and creates uniquely named synthetic records.
"""

import json
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils import flt

from smart_edge_custom.manufacturing.final_bom_generator import (
	MULTI_BASE_ROLL_METHOD,
	_send_multi_product_to_planning,
	calculate_multi_product_preview,
)


PREFIX = "P72Z-"
DISPOSABLE_SITE = "smartedge-multiproduct-test-04"
DISPOSABLE_DB = "smartedge_multiproduct_test_04"


def _run_prefix():
	"""Return a unique prefix for every disposable integration run."""
	return f"{PREFIX}{uuid4().hex[:10]}-"


def _assert_disposable_site():
	site = frappe.local.site
	if site != DISPOSABLE_SITE or frappe.conf.db_name != DISPOSABLE_DB:
		frappe.throw(_("Phase 7.2 may run only on the provisioned disposable MariaDB site."))
	if not frappe.conf.get("smartedge_phase74_authorized"):
		frappe.throw(_("Phase 7.4 authorization marker is missing on the disposable site."))


def _existing_company():
	return frappe.db.get_value("Company", {"name": "_Test Company"}, "name") or frappe.db.get_value("Company", {}, "name")


def _warehouse(company):
	return frappe.db.get_value("Warehouse", {"company": company, "is_group": 0}, "name")


def _ensure_base_colour(company, prefix=PREFIX):
	name = prefix + "BASE"
	for group_name in ("Base Colour", "Finished Goods"):
		if not frappe.db.exists("Item Group", group_name):
			frappe.get_doc({
				"doctype": "Item Group", "item_group_name": group_name,
				"parent_item_group": "All Item Groups", "is_group": 0,
			}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", name):
		frappe.get_doc({
			"doctype": "Item", "item_code": name, "item_name": name,
			"item_group": "Base Colour", "stock_uom": "Kg", "is_stock_item": 1,
			"include_item_in_manufacturing": 1, "is_sales_item": 0,
		}).insert(ignore_permissions=True)
	if not frappe.db.exists("Base Colour", name):
		frappe.get_doc({"doctype": "Base Colour", "colour_name": name, "base_colour_item": name, "weightage": 1, "enabled": 1}).insert(ignore_permissions=True)
	return name


def _ensure_size(name, thickness, width):
	if frappe.db.exists("Size Weight", name):
		return name
	frappe.get_doc({
		"doctype": "Size Weight", "size_name": name,
		"thickness": thickness, "width": width, "factor": 1.5,
	}).insert(ignore_permissions=True)
	return name


def _ensure_item(name, size, base_colour):
	if frappe.db.exists("Item", name):
		return name
	if not frappe.db.exists("Material Type", "PHYS-TEST-TYPE"):
		frappe.get_doc({"doctype": "Material Type", "material_type_name": "PHYS-TEST-TYPE"}).insert(ignore_permissions=True)
	if not frappe.db.exists("PVC Type Finish", "PHYS-TEST-FINISH"):
		frappe.get_doc({
			"doctype": "PVC Type Finish", "type_finish": "PHYS-TEST-FINISH",
			"abbreviation": "PTF",
		}).insert(ignore_permissions=True)
	item = frappe.get_doc({
		"doctype": "Item", "item_code": name, "item_name": name,
		"item_group": "Finished Goods", "stock_uom": "Meter", "is_stock_item": 1,
		"include_item_in_manufacturing": 1, "is_sales_item": 0,
		"custom_size": size, "custom_base_colour": base_colour,
		"custom_product_type_design_category": "PHYS-TEST-TYPE",
		"custom_type_finish": "PHYS-TEST-FINISH",
	}).insert(ignore_permissions=True)
	return item.name


def _source_context(company, generator):
	operation = "QC After Extrusion"
	operation_row = frappe.db.get_value(
		"SmartEdge Route Operation",
		{"parent": "Solid EB - Single Mould", "operation": operation},
		"name",
	)
	if not operation_row:
		frappe.throw(_("The isolated site lacks the source route operation fixture."))
	entry = frappe.get_doc({
		"doctype": "SmartEdge Production Plan Entry", "final_eb_bom_generator": generator,
		"plan_type": "Final EB", "operation": operation, "operation_row": operation_row, "sequence": 2,
		"planning_category": "QC", "status": "Completed",
	}).insert(ignore_permissions=True)
	job = frappe.get_doc({
		"doctype": "SmartEdge Production Job", "plan_entry": entry.name,
		"final_eb_bom_generator": generator, "operation": operation,
		"workstation": frappe.db.get_value("Operation", operation, "workstation"),
		"company": company, "status": "In Progress",
	}).insert(ignore_permissions=True)
	return job, entry


def _ensure_source_generator(company, warehouse, base_colour, product, prefix=PREFIX):
	name = prefix + "SOURCE-GENERATOR"
	if frappe.db.exists("Final EB BOM Generator", name):
		return name
	doc = frappe.new_doc("Final EB BOM Generator")
	doc.name = name
	doc.naming_series = "FEBG-.#####"
	doc.company = company
	doc.finished_item = product
	doc.base_colour_item = base_colour
	doc.source_warehouse = warehouse
	doc.base_roll_production_method = "Plan Fresh Production"
	doc.stock_posting_mode = "Physical WIP"
	# This is an inert source identifier for synthetic roll genealogy. The actual
	# release under test still runs through the normal multi-product service.
	doc.flags.ignore_validate = True
	doc.insert(ignore_permissions=True, ignore_mandatory=True)
	return doc.name


def _stock_receipt(company, warehouse, lines):
	entry = frappe.get_doc({
		"doctype": "Stock Entry", "stock_entry_type": "Material Receipt",
		"company": company, "to_warehouse": warehouse,
		"items": [{"item_code": item, "qty": qty, "t_warehouse": warehouse, "basic_rate": 1} for item, qty in lines],
	}).insert(ignore_permissions=True)
	entry.submit()
	return entry.name


def _roll_group(item, company, warehouse, job, generator, length, count):
	group = frappe.get_doc({
		"doctype": "SmartEdge Roll Group", "final_eb_bom_generator": generator,
		"source_production_job": job.name, "finished_item": item,
		"roll_size_meter": length, "company": company, "warehouse": warehouse,
		"group_status": "Active", "physical_roll_count": count,
		"total_meter": length * count, "current_roll_count": count,
		"current_meter": length * count, "available_roll_count": count,
		"available_meter": length * count, "original_roll_count": count,
		"original_meter": length * count, "stock_posting_mode": "Physical WIP",
	}).insert(ignore_permissions=True)
	group.flags.smartedge_group_internal = True
	# The controller allows internal creation only before insert; this flag is
	# assigned above for clarity, then the record is created through insert below.
	return group


def _create_group(item, company, warehouse, job, generator, length, count, grouping_prefix=None):
	group = frappe.new_doc("SmartEdge Roll Group")
	group.flags.smartedge_group_internal = True
	group.name = f"{grouping_prefix or PREFIX}GROUP-{int(length)}"
	for field, value in {
		"final_eb_bom_generator": generator, "source_production_job": job.name,
		"finished_item": item, "roll_size_meter": length, "company": company,
		"warehouse": warehouse, "group_status": "Active", "physical_roll_count": count,
		"total_meter": length * count, "current_roll_count": count,
		"current_meter": length * count, "available_roll_count": count,
		"available_meter": length * count, "original_roll_count": count,
		"original_meter": length * count, "stock_posting_mode": "Physical WIP",
		"grouping_key": f"{grouping_prefix or PREFIX}GROUPING-{int(length)}",
	}.items():
		group.set(field, value)
	group.insert(ignore_permissions=True)
	return group


def _create_rolls(item, group, company, warehouse, job, entry, length, count):
	from smart_edge_custom.manufacturing.grouped_roll import sync_groups_for_rolls
	created = []
	for index in range(count):
		roll = frappe.new_doc("SmartEdge Roll")
		roll.flags.smartedge_roll_internal = True
		roll.name = f"{PREFIX}ROLL-{int(length)}-{index + 1:02d}"
		for field, value in {
			"finished_item": item, "source_production_job": job.name,
			"source_plan_entry": entry.name, "current_roll_group": group.name if group else None,
			"source_warehouse": warehouse, "current_warehouse": warehouse,
			"roll_sequence": index + 1, "original_meter_quantity": length,
			"current_meter_quantity": length, "qc_status": "Passed",
			"process_status": "Available for Packing", "packing_status": "Available",
			"current_operation": entry.operation,
			"current_route_operation_reference": entry.operation_row or entry.name,
		}.items():
			roll.set(field, value)
		roll.insert(ignore_permissions=True)
		created.append(roll.name)
	if created and not group:
		sync_groups_for_rolls(created)


def _parent(company, warehouse, base_colour, products, allocations):
	doc = frappe.new_doc("Final EB BOM Generator")
	doc.base_roll_production_method = MULTI_BASE_ROLL_METHOD
	doc.base_colour_item = base_colour
	doc.company = company
	doc.source_warehouse = warehouse
	doc.stock_posting_mode = "Physical WIP"
	for product in products:
		doc.append("multi_product_items", {"finished_item": product})
	selection = {
		"version": 2, "method": MULTI_BASE_ROLL_METHOD,
		"groups": allocations["groups"], "product_allocations": [],
	}
	for row, product in zip(doc.multi_product_items, products):
		for length, count in allocations["by_product"][product].items():
			selection["product_allocations"].append({
				"product_row": row.name, "finished_item": product,
				"roll_length": length, "selected_roll_count": count,
				"selected_meters": length * count,
			})
	selection["total_selected_rolls"] = sum(row["selected_roll_count"] for row in selection["product_allocations"])
	selection["total_selected_meters"] = sum(row["selected_meters"] for row in selection["product_allocations"])
	doc.base_roll_selection = json.dumps(selection)
	doc.insert(ignore_permissions=True)
	# Child row names are finalized during insert; persist the stable row links
	# used by the release service after that normalization.
	for allocation in selection["product_allocations"]:
		for row in doc.multi_product_items:
			if row.finished_item == allocation["finished_item"]:
				allocation["product_row"] = row.name
				break
	doc.base_roll_selection = json.dumps(selection)
	doc.save(ignore_permissions=True)
	return doc


def run():
	"""Create one disposable fixture and execute the real release service."""
	_assert_disposable_site()
	if not frappe.conf.get("smartedge_enable_multi_product_release"):
		frappe.throw(_("The isolated multi-product release safeguard is disabled."))
	run_prefix = _run_prefix()
	company = _existing_company()
	warehouse = _warehouse(company)
	if not company or not warehouse:
		frappe.throw(_("The isolated site lacks a usable Company/Warehouse fixture."))
	base_colour = _ensure_base_colour(company, run_prefix)
	sizes = [_ensure_size(run_prefix + "SIZE-A", .45, 22), _ensure_size(run_prefix + "SIZE-B", .45, 25), _ensure_size(run_prefix + "SIZE-C", .8, 22)]
	products = [_ensure_item(run_prefix + "PRODUCT-A", sizes[0], base_colour), _ensure_item(run_prefix + "PRODUCT-B", sizes[1], base_colour), _ensure_item(run_prefix + "PRODUCT-C", sizes[2], base_colour)]
	source_generator = _ensure_source_generator(company, warehouse, base_colour, products[0], run_prefix)
	contexts = []
	for product, length, count in zip(products, (2000, 2000, 1000), (13, 0, 10)):
		if count:
			job, entry = _source_context(company, source_generator)
			group = _create_group(product, company, warehouse, job, source_generator, length, count, grouping_prefix=run_prefix)
			_create_rolls(product, group, company, warehouse, job, entry, length, count)
			contexts.append((product, length, count))
	# Product B shares the 2000m pool created for Product A; the synthetic stock
	# receipt backs all 23 physical Rolls without writing Roll quantities.
	_stock_receipt(company, warehouse, [(products[0], 26000), (products[1], 16000), (products[2], 10000)])
	allocations = {
		"by_product": {products[0]: {2000: 5}, products[1]: {2000: 8}, products[2]: {1000: 10}},
		"groups": [
			{"roll_length": 2000, "selected_roll_count": 13, "selected_meters": 26000},
			{"roll_length": 1000, "selected_roll_count": 10, "selected_meters": 10000},
		],
	}
	doc = _parent(company, warehouse, base_colour, products, allocations)
	preview = calculate_multi_product_preview(doc.as_dict())
	if not preview.get("readiness", {}).get("ready"):
		frappe.throw(_("Synthetic multi-product preview was not ready: {0}; groups={1}").format(preview.get("readiness"), preview.get("groups")))
	result = _send_multi_product_to_planning(doc)
	frappe.db.commit()
	return {
		"parent": doc.name,
		"result": result,
		"products": products,
		"selected_rolls": 23,
		"selected_meters": 36000,
		"message": "Synthetic fixture committed on disposable site only.",
	}


def run_shared_pool_scenario():
	"""Run an independent 20-roll shared-pool release on the same disposable site."""
	_assert_disposable_site()
	if not frappe.conf.get("smartedge_enable_multi_product_release"):
		frappe.throw(_("The isolated multi-product release safeguard is disabled."))
	run_prefix = _run_prefix()
	company = _existing_company()
	warehouse = _warehouse(company)
	base_colour = _ensure_base_colour(company, run_prefix)
	sizes = [_ensure_size(run_prefix + "SIZE-A", .45, 22), _ensure_size(run_prefix + "SIZE-B", .45, 25)]
	products = [_ensure_item(run_prefix + "PRODUCT-A", sizes[0], base_colour), _ensure_item(run_prefix + "PRODUCT-B", sizes[1], base_colour)]
	source_generator = _ensure_source_generator(company, warehouse, base_colour, products[0], run_prefix)
	job, entry = _source_context(company, source_generator)
	group = _create_group(products[0], company, warehouse, job, source_generator, 2000, 20, grouping_prefix=run_prefix)
	_create_rolls(products[0], group, company, warehouse, job, entry, 2000, 20)
	_stock_receipt(company, warehouse, [(products[0], 40000), (products[1], 40000)])
	doc = _parent(company, warehouse, base_colour, products, {
		"by_product": {products[0]: {2000: 8}, products[1]: {2000: 10}},
		"groups": [{"roll_length": 2000, "selected_roll_count": 18, "selected_meters": 36000}],
	})
	preview = calculate_multi_product_preview(doc.as_dict())
	if not preview.get("readiness", {}).get("ready"):
		frappe.throw(_("Shared-pool preview was not ready: {0}").format(preview.get("readiness")))
	result = _send_multi_product_to_planning(doc)
	reserved = frappe.get_all("SmartEdge Roll", filters={"reserved_for_plan_entry": ["is", "set"], "finished_item": products[0]}, fields=["name", "reserved_for_plan_entry"], limit_page_length=100)
	return {
		"parent": doc.name,
		"result": result,
		"products": products,
		"reserved_rolls": len(reserved),
		"remaining_unreserved_rolls": 20 - len(reserved),
		"reserved_roll_ids": [row.name for row in reserved],
		"message": "Shared-pool scenario committed on disposable site only.",
	}


def check_parent_cancel_guard(parent_name):
	"""Read-only invocation of the released-parent cancellation guard."""
	_assert_disposable_site()
	doc = frappe.get_doc("Final EB BOM Generator", parent_name)
	from smart_edge_custom.manufacturing.grouped_roll import prevent_multi_product_parent_cancellation
	try:
		prevent_multi_product_parent_cancellation(doc)
	except Exception as error:
		frappe.db.rollback()
		return {"blocked": True, "message": str(error)}
	return {"blocked": False}


def prepare_manual_acceptance_scenario():
	"""Create stock and masters only; do not create a release parent."""
	_assert_disposable_site()
	company = _existing_company()
	warehouse = _warehouse(company)
	base_colour = _ensure_base_colour(company)
	sizes = [_ensure_size("P75M-SIZE-A", .45, 22), _ensure_size("P75M-SIZE-B", .45, 25), _ensure_size("P75M-SIZE-C", .8, 22)]
	products = [_ensure_item("P75M-PRODUCT-A", sizes[0], base_colour), _ensure_item("P75M-PRODUCT-B", sizes[1], base_colour), _ensure_item("P75M-PRODUCT-C", sizes[2], base_colour)]
	source_generator = _ensure_source_generator(company, warehouse, base_colour, products[0])
	for index, (product, length, count) in enumerate(zip(products, (2000, 2000, 1000), (13, 0, 10)), start=1):
		if not count:
			continue
		job, entry = _source_context(company, source_generator)
		group = _create_group(product, company, warehouse, job, source_generator, length, count, grouping_prefix="P75M-")
		_create_rolls(product, group, company, warehouse, job, entry, length, count)
	_stock_receipt(company, warehouse, [(products[0], 26000), (products[1], 16000), (products[2], 10000)])
	frappe.db.commit()
	return {
		"site": frappe.local.site,
		"company": company,
		"source_warehouse": warehouse,
		"base_colour": base_colour,
		"products": products,
		"sizes": sizes,
		"available_rolls": {"2000": 13, "1000": 10},
		"suggested_selection": {"P75M-PRODUCT-A": {"2000": 5}, "P75M-PRODUCT-B": {"2000": 8}, "P75M-PRODUCT-C": {"1000": 10}},
		"selected_meters": 36000,
		"message": "Manual acceptance stock prepared; no multi-product parent was created or released.",
	}
