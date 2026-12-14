import json

import frappe
from frappe import _
from frappe.utils import cint, flt

from smart_edge_custom.manufacturing.batch_manufacturing import get_active_batch_bom
from smart_edge_custom.manufacturing.fifo_batch_selection import (
	get_fifo_batch_allocations,
	get_kg_to_stock_factor,
)

MATERIAL_TOLERANCE = 0.00001
PER_MM_PER_METER = "Per mm per meter"
LOCKED_BATCH_ALLOCATION_STATUSES = {
	"Partially Planned",
	"Planned",
	"In Production",
	"Completed",
	"On Hold",
	"Cancelled",
}
IMMUTABLE_BATCH_ALLOCATION_STATUSES = {"Completed", "Cancelled"}
GENERATOR_LIFECYCLE_STATUSES = {
	"Draft",
	"Ready for Planning",
	"Partially Planned",
	"Planned",
	"In Production",
	"Completed",
	"On Hold",
	"Cancelled",
}
GENERATOR_VISIBLE_STATUSES = (
	"Draft",
	"Material Pending",
	"Material In Progress",
	"Ready for Planning",
	"Partially Planned",
	"Planned",
	"In Production",
	"Completed",
	"Cancelled",
)
LEGACY_TO_VISIBLE_STATUS = {
	"Draft": "Draft",
	"Material Configuration Pending": "Material Pending",
	"Material Production In Progress": "Material In Progress",
	"Material Production Planned": "Material In Progress",
	"Ready to Send to Planning": "Ready for Planning",
	"Sent to Planning": "Ready for Planning",
	"Materials Produced": "Ready for Planning",
	"Production Completed": "Completed",
	"Material Planning Pending": "Material Pending",
	"Material Planning Completed": "Ready for Planning",
	"Material Production Pending": "Material Pending",
	"Material Ready": "Ready for Planning",
	"Production Planning Pending": "Ready for Planning",
	"Partially Planned": "Partially Planned",
	"Fully Planned": "Planned",
	"Planned": "Planned",
	"In Production": "In Production",
	"Completed": "Completed",
	"Cancelled": "Cancelled",
}
WEIGHT_FACTOR_LOCKED_STATUSES = {
	"Ready for Planning",
	"Partially Planned",
	"Planned",
	"In Production",
	"Completed",
	"On Hold",
	"Cancelled",
	"Sent to Planning",
	"Materials Produced",
	"Production Completed",
}
ALREADY_SENT_TO_PLANNING_MESSAGE = _(
	"This Finished Product has already been sent to Production Planning. Duplicate planning is not allowed."
)
PRODUCTION_QUANTITY_TOLERANCE = 0.000001
LEGACY_NON_STOCK = "Legacy Non-Stock"
PHYSICAL_WIP = "Physical WIP"
PHYSICAL_MOVEMENT_TYPES = {"Stockable WIP Output", "WIP Transfer / Processing"}
EXISTING_BASE_ROLL_METHOD = "Utilize Existing Base Roll Stock"
MULTI_BASE_ROLL_METHOD = "Utilize Multiple Base Rolls from Stock"

# Only these fields belong to the operation-preview child table. Preview
# responses also contain Frappe child-document metadata; copying that metadata
# into new grid rows can create duplicate or blank rows on save/reload.
OPERATION_PREVIEW_FIELDS = (
	"sequence", "operation", "workstation", "planning_category",
	"standard_time", "time_uom", "planned_rate", "machine_cost",
	"labour_cost", "mandatory", "is_qc", "is_printing", "is_slitting",
	"is_extrusion", "stock_movement_type", "physical_processing_mode",
	"wip_warehouse", "barcode_receiving_enabled", "barcode_receiving_config_version",
)


def operation_preview_row_payload(row, sequence=None):
	"""Return safe child-row data without Frappe parent/idx metadata."""
	value = row.get if hasattr(row, "get") else lambda key, default=None: default
	payload = {fieldname: value(fieldname) for fieldname in OPERATION_PREVIEW_FIELDS}
	if sequence is not None:
		payload["sequence"] = sequence
	if value("name"):
		payload["name"] = value("name")
	return payload


def operation_barcode_receiving_snapshot(operation):
	"""Resolve the current Operation Master value for a release candidate."""
	from smart_edge_custom.manufacturing.barcode import get_operation_barcode_receiving_snapshot

	return get_operation_barcode_receiving_snapshot(operation)


def uses_existing_base_roll_stock(doc):
	return (doc.get("base_roll_production_method") if hasattr(doc, "get") else None) == EXISTING_BASE_ROLL_METHOD


def uses_multiple_base_roll_stock(doc):
	return (doc.get("base_roll_production_method") if hasattr(doc, "get") else None) == MULTI_BASE_ROLL_METHOD


def validate_multi_product_configuration(doc):
	"""Validate and snapshot the Phase 2 product-selection foundation only."""
	if not uses_multiple_base_roll_stock(doc):
		return []
	rows = list(doc.get("multi_product_items") or [])
	if not rows:
		frappe.throw(_("Select at least one Finished Product for multi-product Base Roll utilization."))

	seen = set()
	configurations = []
	for row in rows:
		item_code = row.get("finished_item")
		if not item_code:
			frappe.throw(_("Every Finished Products row must have a Finished Product Item."))
		if item_code in seen:
			frappe.throw(_("Finished Product {0} is selected more than once.").format(frappe.bold(item_code)))
		seen.add(item_code)
		config = get_finished_item_configuration(item_code)
		if not config.get("finished_item_name"):
			frappe.throw(_("Finished Product Item {0} has incomplete configuration.").format(frappe.bold(item_code)))
		if config.get("disabled") or config.get("include_item_in_manufacturing") == 0:
			frappe.throw(_("Finished Product Item {0} is disabled or not enabled for manufacturing.").format(frappe.bold(item_code)))
		for fieldname in ("finished_item_name", "custom_size", "thickness_mm", "width_mm", "weight_factor", "stock_uom"):
			if callable(getattr(row, "set", None)):
				row.set(fieldname, config.get(fieldname))
			else:
				row[fieldname] = config.get(fieldname)
		configurations.append((row, config))

	if not doc.get("base_colour_item"):
		frappe.throw(_("Base Colour Item is required for multi-product Base Roll utilization."))
	validate_prepared_item(doc.base_colour_item, "Base Colour", _("Base Colour Item"))
	incompatible = []
	for row, config in configurations:
		expected = config.get("base_colour_item")
		if expected and expected != doc.base_colour_item:
			incompatible.append(f"{row.finished_item} ({expected})")
	if incompatible:
		frappe.throw(
			_("The selected Base Colour Item is incompatible with: {0}.").format(", ".join(incompatible)),
			title=_("Incompatible Base Colour"),
		)
	return configurations


def get_selected_base_roll_meters(doc):
	try:
		selection = frappe.parse_json(doc.get("base_roll_selection") or "{}")
	except (TypeError, ValueError):
		return 0
	return sum(flt(row.get("selected_meters")) for row in selection.get("groups") or [])


def _parse_base_roll_selection(doc):
	try:
		value = frappe.parse_json(doc.get("base_roll_selection") or "{}")
	except (TypeError, ValueError):
		frappe.throw(_("Base Roll selection is invalid. Refresh the stock availability and try again."))
	if not isinstance(value, dict):
		frappe.throw(_("Base Roll selection is invalid. Refresh the stock availability and try again."))
	return value


def _multi_product_row_map(doc):
	rows = {}
	for row in (doc.get("multi_product_items") or []):
		if not row.get("finished_item"):
			continue
		# New unsaved grid rows can be renamed by Frappe during parent insert;
		# retain both stable identities so product allocations created before
		# save remain valid without weakening the selected-product check.
		rows[str(row.get("name") or row.get("finished_item"))] = row
		rows.setdefault(str(row.get("finished_item")), row)
	return rows


def validate_multi_product_base_roll_selection(doc):
	"""Validate product-owned, roll-length selections without reserving stock."""
	if not uses_multiple_base_roll_stock(doc):
		return 0

	selection = _parse_base_roll_selection(doc)
	allocations = selection.get("product_allocations") or []
	if not allocations:
		frappe.throw(_("Assign at least one Base Roll to a Finished Product."))

	products = _multi_product_row_map(doc)
	valid_items = {str(row.get("finished_item")) for row in products.values()}
	if not products:
		frappe.throw(_("Select at least one Finished Product before selecting Base Rolls."))
	# The map intentionally contains both child-row and finished-item aliases.
	# Normalize those aliases to one canonical row before accumulating totals;
	# otherwise each selected product is counted twice during preview validation.
	unique_products = {
		str(row.get("name") or row.get("finished_item")): row
		for row in products.values()
	}
	product_aliases = {
		str(alias): str(row.get("name") or row.get("finished_item"))
		for alias, row in products.items()
	}

	from smart_edge_custom.manufacturing.grouped_roll import get_base_roll_stock_availability

	availability = get_base_roll_stock_availability(
		base_colour_item=doc.get("base_colour_item"),
		selected_finished_items=sorted(valid_items),
		company=doc.get("company"),
		source_warehouse=doc.get("source_warehouse"),
	)
	available_groups = {
		flt(row.get("roll_size_meter")): row for row in availability.get("groups") or []
	}
	if not available_groups:
		frappe.throw(_("No eligible shared Base Roll stock is available for the selected Finished Products."))

	pool_totals = {}
	product_totals = {key: {"rolls": 0, "meters": 0} for key in unique_products}
	normalized_allocations = []
	for raw in allocations:
		product_row = str(raw.get("product_row") or raw.get("finished_item") or "")
		product = products.get(product_row)
		if not product or product.get("finished_item") not in valid_items:
			frappe.throw(_("A Base Roll allocation refers to an unselected Finished Product."))
		length = flt(raw.get("roll_length"))
		group = available_groups.get(length)
		try:
			count = int(raw.get("selected_roll_count"))
		except (TypeError, ValueError):
			count = -1
		try:
			raw_count = float(raw.get("selected_roll_count"))
		except (TypeError, ValueError):
			raw_count = -1
		if not group or count < 0 or raw_count != count:
			frappe.throw(_("Invalid Roll quantity for {0} Meter stock.").format(length or "unknown"))
		pool_totals[length] = pool_totals.get(length, 0) + count
		meters = count * length
		product_key = product_aliases.get(product_row) or product_row
		product_totals[product_key]["rolls"] += count
		product_totals[product_key]["meters"] += meters
		normalized_allocations.append({
			"product_row": product_row,
			"finished_item": product.get("finished_item"),
			"roll_length": length,
			"selected_roll_count": count,
			"selected_meters": meters,
		})

	for length, count in pool_totals.items():
		if count > cint(available_groups[length].get("available_roll_count")):
			frappe.throw(
				_("Selected Rolls for {0} Meter stock ({1}) exceed the shared available quantity ({2}).").format(
					length, count, cint(available_groups[length].get("available_roll_count"))
				)
			)

		requested_groups = {
			flt(row.get("roll_length")): int(row.get("selected_roll_count") or 0)
			for row in (selection.get("groups") or [])
		}
		if set(requested_groups) != set(pool_totals) or any(requested_groups.get(length, 0) != count for length, count in pool_totals.items()):
			frappe.throw(_("Product-wise Roll allocations must match the selected shared pool quantities."))

	if not any(total["rolls"] for total in product_totals.values()):
		frappe.throw(_("Select at least one Base Roll before continuing."))

	products_summary = []
	for product_row, total in product_totals.items():
		product = unique_products[product_row]
		weight = total["meters"] * flt(product.get("thickness_mm")) * flt(product.get("width_mm")) * flt(product.get("weight_factor")) / 1000
		products_summary.append({
			"product_row": product_row,
			"finished_item": product.get("finished_item"),
			"selected_rolls": total["rolls"],
			"selected_meters": total["meters"],
			"input_weight_kg": weight,
		})

	selection["version"] = 2
	selection["method"] = MULTI_BASE_ROLL_METHOD
	selection["product_allocations"] = normalized_allocations
	selection["products"] = products_summary
	selection["groups"] = [
		{
			"roll_length": length,
			"selected_roll_count": count,
			"selected_meters": count * length,
		}
		for length, count in sorted(pool_totals.items())
		if count > 0
	]
	selection["total_selected_rolls"] = sum(row["selected_roll_count"] for row in selection["groups"])
	selection["total_selected_meters"] = sum(row["selected_meters"] for row in selection["groups"])
	set_doc_value(doc, "base_roll_selection", frappe.as_json(selection))
	return selection["total_selected_meters"]


def _multi_product_stage_context(selection, availability, product_row=None):
	"""Return the possible current stages for the selected shared stock pools.

	The Phase 4 selection stores roll length and quantity, not a physical-roll
	reservation.  A preview must therefore be conservative: if a shared length
	pool contains rolls at different stages, the route cannot safely choose one
	starting operation before Phase 6 allocation resolves the physical rolls.
	"""
	groups_by_length = {
		flt(row.get("roll_size_meter")): row for row in availability.get("groups") or []
	}
	stages = set()
	lengths = {
		flt(row.get("roll_length"))
		for row in (selection.get("product_allocations") or [])
		if (product_row is None or row.get("product_row") == product_row)
		and cint(row.get("selected_roll_count"))
	}
	for row in selection.get("groups") or []:
		if not cint(row.get("selected_roll_count")) or flt(row.get("roll_length")) not in lengths:
			continue
		group = groups_by_length.get(flt(row.get("roll_length"))) or {}
		for roll in group.get("eligible_rolls") or []:
			stages.add((roll.get("current_route_operation_reference"), roll.get("current_operation")))
	return stages


def _route_operation_index(route_doc, reference, operation):
	for index, row in enumerate(sorted(route_doc.get("operations") or [], key=lambda item: item.sequence)):
		if reference and row.get("name") == reference:
			return index
		if operation and row.get("operation") == operation:
			return index
	return None


def _multi_product_downstream_operations(operations, route_doc, stage_context):
	"""Filter only operations after the selected roll's completed stage."""
	if not stage_context:
		return [], _("The selected Base Roll stock has no resolvable processing stage.")
	if len(stage_context) != 1:
		return [], _("Selected Base Roll stock contains multiple processing stages; physical roll allocation is required before choosing a starting operation.")
	reference, operation = next(iter(stage_context))
	if not reference and not operation:
		return [], _("The selected Base Roll stock has no resolvable processing stage.")
	completed_index = _route_operation_index(route_doc, reference, operation)
	if completed_index is None:
		return [], _("The selected Base Roll stage is not present in the applicable Process Route.")
	route_rows = sorted(route_doc.get("operations") or [], key=lambda item: item.sequence)
	allowed_references = {row.get("name") for row in route_rows[completed_index + 1:] if row.get("name")}
	allowed_operations = {row.get("operation") for row in route_rows[completed_index + 1:] if row.get("operation")}
	filtered = [
		row for row in operations
		if (row.get("route_operation_reference") and row.get("route_operation_reference") in allowed_references)
		or (not row.get("route_operation_reference") and row.get("operation") in allowed_operations)
	]
	if not filtered:
		return [], _("No downstream operation remains after the selected Base Roll stage.")
	return filtered, None


def _multi_product_operation_summary(product_previews):
	consolidated = {}
	for product in product_previews:
		for operation in product.get("operations") or []:
			key = (
				product.get("route"), operation.get("sequence"), operation.get("operation"), operation.get("workstation"),
				operation.get("stock_movement_type"), operation.get("physical_processing_mode"),
			)
			row = consolidated.setdefault(key, {
				"sequence": operation.get("sequence"),
				"route_operation_reference": operation.get("route_operation_reference"),
				"operation": operation.get("operation"),
				"workstation": operation.get("workstation"),
				"route": product.get("route"),
				"planning_category": operation.get("planning_category"),
				"stock_movement_type": operation.get("stock_movement_type"),
				"physical_processing_mode": operation.get("physical_processing_mode"),
				"products": [],
			})
			row["products"].append({
				"product_row": product.get("product_row"),
				"finished_item": product.get("finished_item"),
				"selected_rolls": product.get("selected_rolls"),
				"selected_meters": product.get("selected_meters"),
			})
	return list(consolidated.values())


@frappe.whitelist()
def calculate_multi_product_preview(source):
	"""Return product-wise route/material requirements only; no stock mutation."""
	if isinstance(source, str):
		source = frappe.parse_json(source)
	doc = frappe._dict(source or {})
	doc.multi_product_items = [frappe._dict(row) for row in (doc.get("multi_product_items") or [])]
	validate_multi_product_configuration(doc)
	selected_meters = validate_multi_product_base_roll_selection(doc)
	selection = _parse_base_roll_selection(doc)
	from smart_edge_custom.manufacturing.grouped_roll import get_base_roll_stock_availability
	availability = get_base_roll_stock_availability(
		base_colour_item=doc.get("base_colour_item"),
		selected_finished_items=[row.get("finished_item") for row in doc.multi_product_items if row.get("finished_item")],
		company=doc.get("company"),
		source_warehouse=doc.get("source_warehouse"),
	)
	product_previews = []
	consolidated = {}
	readiness_issues = []
	if not doc.get("company"):
		readiness_issues.append({"finished_item": None, "message": _("Company is required for production readiness.")})
	if not doc.get("source_warehouse"):
		readiness_issues.append({"finished_item": None, "message": _("Source Warehouse is required for production readiness.")})
	for product in selection.get("products") or []:
		product_doc = frappe._dict(dict(doc))
		product_doc.finished_item = product["finished_item"]
		product_config = get_finished_item_configuration(product["finished_item"])
		for fieldname in (
			"custom_product_type_design_category", "printing_type", "printing_route",
			"extrusion_type", "slitting_requirement", "custom_size", "thickness_mm",
			"width_mm", "weight_factor", "stock_uom", "source_warehouse",
		):
			if product_config.get(fieldname) not in (None, ""):
				product_doc[fieldname] = product_config.get(fieldname)
		product_doc.base_roll_production_method = EXISTING_BASE_ROLL_METHOD
		product_doc.production_quantity = product["selected_meters"]
		product_doc.name = None
		product_doc.operation_preview = []
		product_doc.operation_preview_customized = 0
		product_doc._refresh_route = 1
		product_doc.base_roll_selection = frappe.as_json({
			"groups": [
				row for row in selection.get("product_allocations") or []
				if row.get("product_row") == product["product_row"]
			]
		})
		try:
			preview = calculate_bom_preview(product_doc)
			route_doc, route_warning = resolve_process_route(product_doc)
			stage_context = _multi_product_stage_context(selection, availability, product["product_row"])
			downstream_operations, stage_warning = _multi_product_downstream_operations(
				preview.get("operations") or [], route_doc, stage_context
			) if route_doc else ([], route_warning or _("No Process Route is configured for this Finished Product."))
			product_issues = [warning for warning in (route_warning, stage_warning) if warning]
			if not product["selected_rolls"]:
				product_issues.append(_("Select at least one Base Roll for this Finished Product."))
			if product_issues:
				readiness_issues.extend({"finished_item": product["finished_item"], "message": issue} for issue in product_issues)
			product_materials = []
			for material in preview.get("materials") or []:
				product_materials.append({**material, "finished_item": product["finished_item"], "product_row": product["product_row"]})
			product_previews.append({
				**product,
				"finished_item_name": product_config.get("finished_item_name"),
				"custom_size": product_config.get("custom_size"),
				"materials": product_materials,
				"operations": downstream_operations,
				"route_summary": preview.get("route_summary") or [],
				"warnings": preview.get("warnings") or "",
				"route": preview.get("selected_route"),
				"starting_operation": downstream_operations[0].get("operation") if downstream_operations else None,
				"readiness_issues": product_issues,
			})
			for material in product_materials:
				key = (material.get("item_code"), material.get("uom"))
				row = consolidated.setdefault(key, {
					"item_code": material.get("item_code"),
					"uom": material.get("uom"),
					"total_quantity": 0,
					"products": [],
				})
				row["total_quantity"] += flt(material.get("total_quantity"))
				row["products"].append({"finished_item": product["finished_item"], "quantity": flt(material.get("total_quantity"))})
		except Exception as error:
			message = str(error)
			readiness_issues.append({"finished_item": product["finished_item"], "message": message})
			product_previews.append({**product, "materials": [], "operations": [], "route_summary": [], "warnings": message, "readiness_issues": [message], "ready": False})
	global_readiness_blocked = any(not issue.get("finished_item") for issue in readiness_issues)
	for product in product_previews:
		product["ready"] = not global_readiness_blocked and not product.get("readiness_issues") and bool(product.get("selected_rolls"))
	return {
		"products": selection.get("products") or [],
		"product_previews": product_previews,
		"consolidated_materials": list(consolidated.values()),
		"consolidated_operations": _multi_product_operation_summary(product_previews),
		"readiness": {"ready": not readiness_issues and bool(product_previews), "issues": readiness_issues},
		"stock_summary": {
			"available_roll_count": availability.get("available_roll_count", 0),
			"available_meter": availability.get("available_meter", 0),
			"remaining_roll_count": max(cint(availability.get("available_roll_count")) - cint(selection.get("total_selected_rolls")), 0),
			"remaining_meter": max(flt(availability.get("available_meter")) - flt(selection.get("total_selected_meters")), 0),
		},
		"groups": selection.get("groups") or [],
		"total_selected_rolls": selection.get("total_selected_rolls", 0),
		"total_selected_meters": selected_meters,
		"note": _("Downstream BOM and route requirements remain product-specific and are preview-only in this phase."),
	}


def _route_wip_warehouse(doc, route_operation, movement_type):
	"""Resolve a physical route row's WIP warehouse without a site-specific name."""
	warehouse = route_operation.get("wip_warehouse")
	if warehouse or movement_type not in PHYSICAL_MOVEMENT_TYPES:
		return warehouse
	if get_stock_posting_mode(doc) != PHYSICAL_WIP or not doc.get("company"):
		return warehouse
	# Company configuration is authoritative; never hardcode a warehouse name.
	warehouse = frappe.db.get_value("Company", doc.company, "default_wip_warehouse") or warehouse
	if warehouse:
		return warehouse
	abbr = frappe.db.get_value("Company", doc.company, "abbr")
	if abbr:
		candidate = f"Work In Progress - {abbr}"
		if frappe.db.exists("Warehouse", {"name": candidate, "company": doc.company, "is_group": 0}):
			return candidate
	# A unique enabled leaf WIP warehouse is safe to infer; ambiguity is left
	# unresolved so normal validation can request an explicit choice.
	rows = frappe.get_all(
		"Warehouse",
		filters={"company": doc.company, "is_group": 0, "name": ["like", "%Work In Progress%"]},
		pluck="name",
		limit_page_length=10,
	)
	return rows[0] if len(rows) == 1 else None


class InsufficientMaterialQuantityError(frappe.ValidationError):
	pass


def validate_production_quantity_requirement(doc, show_warning=True):
	"""Validate the authoritative SO allocation and warn when it exceeds production."""
	reference_rows = doc.get("sales_order_references") or []
	sales_order_linked = bool(doc.get("sales_order") or reference_rows)

	if reference_rows:
		required_quantity = 0
		for row in reference_rows:
			converted_quantity = flt(row.get("converted_production_quantity"))
			if converted_quantity <= PRODUCTION_QUANTITY_TOLERANCE:
				frappe.throw(
					_("A valid Converted Production Quantity is required for every Sales Order reference before planning."),
					title=_("Production Quantity Requirement Unavailable"),
				)
			required_quantity += converted_quantity
	else:
		required_quantity = flt(doc.get("required_production_quantity"))

	if required_quantity <= PRODUCTION_QUANTITY_TOLERANCE:
		if sales_order_linked:
			frappe.throw(
				_("Required Production Quantity could not be determined from the linked Sales Order allocation."),
				title=_("Production Quantity Requirement Unavailable"),
			)
		return {
			"required_production_quantity": 0,
			"production_quantity": flt(doc.get("production_quantity")),
			"shortfall": 0,
			"uom": doc.get("stock_uom") or "",
		}

	uom = doc.get("stock_uom")
	if not uom and doc.get("finished_item"):
		uom = frappe.db.get_value("Item", doc.finished_item, "stock_uom")
	if not uom:
		frappe.throw(
			_("Production Quantity UOM could not be determined for the required Sales Order allocation."),
			title=_("Production Quantity Requirement Unavailable"),
		)

	production_quantity = flt(doc.get("production_quantity"))
	shortfall = max(required_quantity - production_quantity, 0)
	if shortfall <= PRODUCTION_QUANTITY_TOLERANCE:
		return {
			"required_production_quantity": required_quantity,
			"production_quantity": production_quantity,
			"shortfall": 0,
			"uom": uom,
		}

	if show_warning:
		format_quantity = lambda value: f"{flt(value):,.6f}".rstrip("0").rstrip(".")
		frappe.msgprint(
			_(
				"Production Quantity is less than Required Production Quantity.\n\n"
				"Required Production Quantity: {0} {3}\n"
				"Current Production Quantity: {1} {3}\n"
				"Shortfall: {2} {3}\n\n"
				"Please review the quantity before proceeding. Planning can continue."
			).format(
				format_quantity(required_quantity),
				format_quantity(production_quantity),
				format_quantity(shortfall),
				uom,
			),
			title=_("Production Quantity Mismatch"),
			alert=True,
			indicator="orange",
		)

	return {
		"required_production_quantity": required_quantity,
		"production_quantity": production_quantity,
		"shortfall": shortfall,
		"uom": uom,
		"warning": True,
	}


def get_finished_item_configuration(finished_item):
	if not finished_item:
		return {}

	frappe.has_permission("Item", "read", throw=True)

	meta = frappe.get_meta("Item", cached=True)
	fields = [
		"name",
		"item_name",
		"item_group",
		"stock_uom",
		"include_item_in_manufacturing",
		"disabled",
	]
	for fieldname in (
		"custom_size",
		"custom_color",
		"custom_base_colour",
		"custom_product_category",
		"custom_product_type_design_category",
		"custom_type_finish",
		"custom_type_short_code",
		"custom_customer_order_code",
		"product_code",
	):
		if meta.has_field(fieldname):
			fields.append(fieldname)

	item = frappe.db.get_value("Item", finished_item, fields, as_dict=True)
	if not item:
		frappe.throw(_("Finished Product Item {0} does not exist.").format(frappe.bold(finished_item)))

	size_value = item.get("custom_size")
	if not size_value:
		frappe.throw(
			_("Finished Product Item {0} must have a Size Weight selected in the Size field.").format(
				frappe.bold(finished_item)
			)
		)

	size_details = get_size_details(size_value)
	if not size_details:
		frappe.throw(
			_("Size Weight {0} linked to Finished Product Item {1} does not exist.").format(
				frappe.bold(size_value), frappe.bold(finished_item)
			)
		)

	if flt(size_details.get("factor")) <= 0:
		frappe.throw(
			_("Size Weight {0} must have a valid Weight Factor greater than zero.").format(
				frappe.bold(size_value)
			)
		)

	printing_type = derive_printing_type(
		item.get("custom_product_type_design_category"),
		item.get("custom_type_finish"),
		item.get("custom_type_short_code"),
	)

	return {
		"finished_item_name": item.item_name,
		"item_group": item.item_group,
		"stock_uom": item.stock_uom,
		"include_item_in_manufacturing": item.get("include_item_in_manufacturing"),
		"disabled": item.get("disabled"),
		"custom_size": size_value,
		"custom_base_colour": item.get("custom_base_colour"),
		"base_colour_item": get_base_colour_item_for_finished_item(item),
		"custom_product_category": item.get("custom_product_category"),
		"custom_product_type_design_category": item.get("custom_product_type_design_category"),
		"custom_type_finish": item.get("custom_type_finish"),
		"custom_type_short_code": item.get("custom_type_short_code"),
		"custom_customer_order_code": item.get("custom_customer_order_code") or item.get("product_code"),
		"thickness_mm": size_details.get("thickness"),
		"width_mm": size_details.get("width"),
		"weight_factor": size_details.get("factor"),
		"printing_type": printing_type,
		"printing_route": "None" if printing_type == "Solid" else "",
		"extrusion_type": "Single Mould Extrusion",
		"slitting_requirement": "None",
		"source_warehouse": get_default_source_warehouse(finished_item),
	}


def get_base_colour_item_for_finished_item(item):
	"""Resolve Item.custom_base_colour through Base Colour.colour_name."""
	item_meta = frappe.get_meta("Item", cached=True)
	link_field = item_meta.get_field("custom_base_colour")
	if not link_field or link_field.fieldtype != "Link" or link_field.options != "Base Colour":
		return None

	base_colour_name = item.get("custom_base_colour")
	if not base_colour_name or not frappe.db.exists("Base Colour", base_colour_name):
		return None

	base_colour_meta = frappe.get_meta("Base Colour", cached=True)
	target_field = base_colour_meta.get_field("colour_name")
	if not target_field or target_field.fieldtype != "Link" or target_field.options != "Item":
		return None

	return frappe.db.get_value("Base Colour", base_colour_name, target_field.fieldname) or None


def get_size_details(size_name):
	if not size_name or not frappe.db.exists("DocType", "Size Weight"):
		return {}

	if not frappe.db.exists("Size Weight", size_name):
		return {}

	return frappe.db.get_value(
		"Size Weight",
		size_name,
		["thickness", "width", "factor"],
		as_dict=True,
	) or {}


def get_default_source_warehouse(item_code):
	if not item_code:
		return None

	return frappe.db.get_value("Item Default", {"parent": item_code}, "default_warehouse")


def derive_printing_type(product_type=None, finish=None, short_code=None):
	text = " ".join(str(value or "") for value in (product_type, finish, short_code)).lower()
	code = str(short_code or "").upper()

	if "wghg" in text or code == "WGHG":
		return "WGHG"
	if "high gloss" in text or code in {"HG", "SHG"} or "hg" in code:
		return "High Gloss"
	if "wood grain" in text or code in {"WG", "WGM"}:
		return "Wood Grain"
	return "Solid"


def calculate_weight(thickness_mm, width_mm, weight_factor, total_eb_weight_kg=0):
	weight_per_meter_gm = flt(thickness_mm) * flt(width_mm) * flt(weight_factor)
	weight_per_meter_kg = weight_per_meter_gm / 1000
	return {
		"weight_per_meter_gm": weight_per_meter_gm,
		"weight_per_meter_kg": weight_per_meter_kg,
		"total_eb_weight_kg": flt(total_eb_weight_kg),
	}


def calculate_production_quantity(total_eb_weight_kg, weight_per_meter_kg):
	total_eb_weight_kg = flt(total_eb_weight_kg)
	weight_per_meter_kg = flt(weight_per_meter_kg)
	if total_eb_weight_kg <= 0:
		return 0
	if weight_per_meter_kg <= 0:
		frappe.throw(
			_(
				"Weight / Meter (Kg) must be greater than zero to calculate Production Quantity. "
				"Configure Thickness, Width, and Weight Factor from Size Weight for the finished item."
			)
		)
	return total_eb_weight_kg / weight_per_meter_kg


def validate_prepared_item(item_code, item_group, label):
	if not item_code:
		return
	item = frappe.db.get_value("Item", item_code, ["item_group", "disabled", "include_item_in_manufacturing"], as_dict=True)
	if not item or item.item_group != item_group:
		frappe.throw(_("{0} must be an Item in Item Group {1}.").format(label, item_group))
	if item.disabled or not item.include_item_in_manufacturing:
		frappe.throw(_("{0} must be enabled for manufacturing.").format(label))


def get_stock_balance(item_code, warehouse=None):
	if not item_code:
		frappe.throw(_("A stock Item is required to check material availability."))
	if not warehouse:
		frappe.throw(_("Source Warehouse is required to check material availability."))
	if not frappe.db.exists("Item", item_code):
		frappe.throw(_("Stock Item {0} does not exist.").format(frappe.bold(item_code)))
	if not frappe.db.exists("Warehouse", warehouse):
		frappe.throw(_("Source Warehouse {0} does not exist.").format(frappe.bold(warehouse)))

	from erpnext.stock.utils import get_stock_balance as erpnext_get_stock_balance

	available = flt(erpnext_get_stock_balance(item_code, warehouse))
	frappe.logger("smart_edge_custom").info(
		"Material stock lookup: item=%s warehouse=%s available_stock_uom=%s method=erpnext.stock.utils.get_stock_balance",
		item_code,
		warehouse,
		available,
	)
	return available


def get_valuation_rate(item_code, company=None, warehouse=None):
	if not item_code:
		return 0

	return flt(frappe.db.get_value("Item", item_code, "valuation_rate"))


def calculate_component_requirements(doc):
	production_quantity = flt(doc.get("production_quantity"))
	compound_item = doc.get("compound_item")
	if uses_existing_base_roll_stock(doc):
		for fieldname in (
			"compound_consumption_per_meter",
			"compound_total_required",
			"compound_available_qty",
			"compound_shortage_qty",
			"shade_consumption_per_meter",
			"shade_total_required",
			"shade_available_qty",
			"shade_shortage_qty",
		):
			set_doc_value(doc, fieldname, 0)
		return []

	validate_prepared_item(compound_item, "Compounds", _("Compound Item"))
	base_colour_item = doc.get("base_colour_item")
	validate_prepared_item(base_colour_item, "Base Colour", _("Base Colour Item"))

	components = []
	legacy_consumption = {}
	for component_type, item_code, batch_count, legacy_fieldname, total_fieldname in (
		(
			"Compound",
			compound_item,
			doc.get("compound_consumption_batches"),
			"compound_consumption_per_meter",
			"compound_total_required",
		),
		(
			"Base Colour / Shade",
			base_colour_item,
			doc.get("shade_consumption_batches"),
			"shade_consumption_per_meter",
			"shade_total_required",
		),
	):
		if not item_code:
			continue

		item = frappe.db.get_value("Item", item_code, ["item_name", "stock_uom"], as_dict=True)
		batch_count = validate_batch_count(batch_count, component_type)
		batch_weight = get_prepared_component_batch_weight(item_code, component_type)
		if batch_count:
			total_quantity = batch_count * batch_weight
			consumption_per_meter = total_quantity / production_quantity if production_quantity else 0
		else:
			consumption_per_meter = flt(doc.get(legacy_fieldname))
			total_quantity = consumption_per_meter * production_quantity
		legacy_consumption[legacy_fieldname] = consumption_per_meter
		legacy_consumption[total_fieldname] = total_quantity
		available_stock = get_stock_balance_in_kg(
			item_code,
			item.stock_uom if item else None,
			doc.get("source_warehouse"),
		)
		valuation_rate = get_valuation_rate(item_code, doc.get("company"), doc.get("source_warehouse"))
		components.append(
			{
				"item_code": item_code,
				"item_name": item.item_name if item else item_code,
				"component_type": component_type,
				"consumption_per_meter": consumption_per_meter,
				"total_quantity": total_quantity,
				"uom": "Kg",
				"valuation_rate": valuation_rate,
				"amount": valuation_rate * total_quantity,
				"available_stock": available_stock,
				"shortage_qty": available_stock - total_quantity,
			}
		)

	for fieldname, value in legacy_consumption.items():
		set_doc_value(doc, fieldname, value)
	return components


def calculate_batch_allocations(doc, materials):
	if uses_existing_base_roll_stock(doc):
		return {"compound_batch_allocations": [], "shade_batch_allocations": []}

	allocations = {}
	for component_type, table_field, batch_field, item_code, label in (
		(
			"Compound",
			"compound_batch_allocations",
			"compound_consumption_batches",
			doc.get("compound_item"),
			"Compound",
		),
		(
			"Base Colour / Shade",
			"shade_batch_allocations",
			"shade_consumption_batches",
			doc.get("base_colour_item"),
			"Shade",
		),
	):
		existing = [allocation_row_as_dict(row) for row in doc.get(table_field) or []]
		force_refresh = bool(doc.get("_refresh_batch_allocations"))
		lifecycle_status = get_generator_lifecycle_status(doc)
		if force_refresh and lifecycle_status in IMMUTABLE_BATCH_ALLOCATION_STATUSES:
			frappe.throw(_("Batch allocations cannot be refreshed for a {0} production record.").format(lifecycle_status))
		if lifecycle_status in LOCKED_BATCH_ALLOCATION_STATUSES and not force_refresh:
			allocations[table_field] = existing
			continue

		material = next((row for row in materials if row.get("component_type") == component_type), {})
		batch_count = validate_batch_count(doc.get(batch_field), label)
		if not material or not batch_count:
			allocations[table_field] = []
			continue

		batch_weight = get_prepared_component_batch_weight(item_code, label)
		allocations[table_field] = get_fifo_batch_allocations(
			material.get("item_code"),
			doc.get("source_warehouse"),
			batch_count,
			batch_weight,
			label,
			raise_on_shortage=False,
		)

	return allocations


def allocation_row_as_dict(row):
	return {
		"item_code": row.get("item_code"),
		"batch_no": row.get("batch_no"),
		"warehouse": row.get("warehouse"),
		"receipt_datetime": row.get("receipt_datetime"),
		"available_qty": flt(row.get("available_qty")),
		"selected_qty": flt(row.get("selected_qty")),
		"uom": row.get("uom") or "Kg",
	}


def uses_batch_consumption(doc):
	if uses_existing_base_roll_stock(doc):
		return False
	return bool(
		validate_batch_count(doc.get("compound_consumption_batches"), "Compound")
		or validate_batch_count(doc.get("shade_consumption_batches"), "Base Colour / Shade")
	)


def apply_component_consumption_per_meter(doc, materials, production_quantity):
	production_quantity = flt(production_quantity)
	legacy_consumption = {}
	for row in materials:
		consumption_per_meter = flt(row.get("total_quantity")) / production_quantity if production_quantity else 0
		row["consumption_per_meter"] = consumption_per_meter
		if row.get("component_type") == "Compound":
			legacy_consumption["compound_consumption_per_meter"] = consumption_per_meter
			legacy_consumption["compound_total_required"] = row.get("total_quantity")
		elif row.get("component_type") == "Base Colour / Shade":
			legacy_consumption["shade_consumption_per_meter"] = consumption_per_meter
			legacy_consumption["shade_total_required"] = row.get("total_quantity")

	for fieldname, value in legacy_consumption.items():
		set_doc_value(doc, fieldname, value)


def get_stock_balance_in_kg(item_code, stock_uom, warehouse=None):
	stock_balance = get_stock_balance(item_code, warehouse)
	return convert_stock_qty_to_kg(item_code, stock_uom, stock_balance)


def convert_stock_qty_to_kg(item_code, stock_uom, quantity):
	if not stock_uom or stock_uom == "Kg":
		return flt(quantity)
	return flt(quantity) / get_kg_to_stock_factor(item_code, stock_uom)


def validate_material_availability(materials, warehouse):
	"""Recheck current stock and report every insufficient required material."""
	shortages = get_material_shortages(materials, warehouse)
	if shortages:
		throw_material_shortages(shortages)


def get_material_shortages(materials, warehouse):
	"""Return physical prepared-material shortages without treating plans as stock."""
	required_by_item = {}
	for row in materials or []:
		item_code = row.get("item_code")
		if not item_code:
			continue
		required_by_item.setdefault(
			item_code,
			{
				"item_name": row.get("item_name") or item_code,
				"uom": row.get("uom") or "Kg",
				"required": 0,
			},
		)
		required_by_item[item_code]["required"] += flt(row.get("total_quantity"))

	shortages = []
	for item_code, material in required_by_item.items():
		item = frappe.db.get_value("Item", item_code, ["item_name", "stock_uom"], as_dict=True) or {}
		available = get_stock_balance_in_kg(item_code, item.get("stock_uom"), warehouse)
		required = material["required"]
		frappe.logger("smart_edge_custom").info(
			"Material availability: material=%s item=%s source_warehouse=%s actual_warehouse=%s required_kg=%s available_kg=%s stock_uom=%s method=erpnext.stock.utils.get_stock_balance",
			material["item_name"],
			item_code,
			warehouse,
			warehouse,
			required,
			available,
			item.get("stock_uom"),
		)
		if required > available:
			shortages.append(
				{
					"item_code": item_code,
					"item_name": item.get("item_name") or material["item_name"],
					"warehouse": warehouse,
					"uom": material["uom"],
					"required": required,
					"available": available,
					"shortage": required - available,
				}
			)

	return shortages


def throw_material_shortages(shortages):
	frappe.throw(
		json.dumps({"type": "insufficient_material_quantity", "shortages": shortages}),
		title=_("Insufficient Material Quantity"),
		exc=InsufficientMaterialQuantityError,
	)


def validate_batch_count(value, label):
	if value in (None, ""):
		return 0
	if isinstance(value, bool) or flt(value) < 0 or int(flt(value)) != flt(value):
		frappe.throw(_("{0} consumption batches must be a non-negative whole number.").format(label))
	return int(flt(value))


def get_prepared_component_batch_weight(item_code, label):
	if not item_code:
		return 0
	bom_no = get_active_batch_bom(item_code)
	if not bom_no:
		frappe.throw(_("An active submitted one-batch BOM is required for {0} Item {1}.").format(label, item_code))
	quantity = frappe.db.get_value("BOM", bom_no, "quantity")
	if flt(quantity) <= 0:
		frappe.throw(_("{0} Weight per Batch must be greater than zero in BOM {1}.").format(label, bom_no))
	stock_uom = frappe.db.get_value("Item", item_code, "stock_uom")
	return convert_stock_qty_to_kg(item_code, stock_uom, quantity)


def get_component_weight_kg(materials):
	return sum(normalize_material_qty_to_kg(row.get("total_quantity"), row.get("uom")) for row in materials)


def normalize_material_qty_to_kg(quantity, uom):
	uom = str(uom or "").strip().lower()
	if uom in {"g", "gm", "gram", "grams"}:
		return flt(quantity) / 1000
	return flt(quantity)


def calculate_consumable_costs(doc, route_doc):
	rows = []
	missing = []
	width = flt(doc.get("width_mm"))
	production_quantity = flt(doc.get("production_quantity"))
	total_weight = flt(doc.get("total_eb_weight_kg"))

	if not route_doc:
		return rows, missing

	for route_cost in route_doc.get("cost_heads") or []:
		if not route_cost.cost_head:
			continue

		cost_head = frappe.db.get_value(
			"SmartEdge Cost Head",
			route_cost.cost_head,
			["name", "linked_item", "basis", "rate", "enabled"],
			as_dict=True,
		)
		if not cost_head or not cost_head.enabled:
			missing.append(route_cost.cost_head)
			continue

		cost_per_meter, total_cost = calculate_cost_head_amount(
			cost_head.basis,
			cost_head.rate,
			width,
			production_quantity,
			total_weight,
		)
		rows.append(
			{
				"cost_head": cost_head.name,
				"item": cost_head.linked_item,
				"rate_basis": cost_head.basis,
				"rate": flt(cost_head.rate),
				"width": width,
				"cost_per_meter": cost_per_meter,
				"total_cost": total_cost,
			}
		)

	return rows, missing


def calculate_cost_head_amount(basis, rate, width, production_quantity, total_weight):
	rate = flt(rate)
	if basis == "Per mm per meter":
		cost_per_meter = width * rate
		return cost_per_meter, cost_per_meter * production_quantity
	if basis == "Per meter":
		return rate, rate * production_quantity
	if basis == "Per Kg":
		total_cost = rate * total_weight
		return (total_cost / production_quantity if production_quantity else 0), total_cost
	if basis == "Fixed":
		return (rate / production_quantity if production_quantity else 0), rate
	return 0, 0


def resolve_process_route(doc, throw=False):
	if not frappe.db.exists("DocType", "SmartEdge Process Route"):
		message = _("SmartEdge Process Route DocType is not installed.")
		if throw:
			frappe.throw(message)
		return None, message

	product_type = get_route_filter_value(
		doc.get("custom_product_type_design_category") or doc.get("printing_type")
	)
	filters = {
		"enabled": 1,
		"printing_type": get_route_filter_value(doc.get("printing_type"), "Solid"),
		"printing_route": get_route_filter_value(doc.get("printing_route"), "None"),
		"extrusion_type": get_route_filter_value(doc.get("extrusion_type"), "Single Mould Extrusion"),
		"slitting_type": get_route_filter_value(doc.get("slitting_requirement"), "None"),
	}

	product_type_filters = [product_type, ""] if product_type else [""]
	for product_type_filter in product_type_filters:
		for printing_type_filter in (filters["printing_type"], ""):
			route_filters = filters.copy()
			route_filters["product_type"] = product_type_filter
			route_filters["printing_type"] = printing_type_filter
			route_name = find_process_route(route_filters)
			if route_name:
				return frappe.get_doc("SmartEdge Process Route", route_name), None

	message = _(
		"No active SmartEdge Process Route found for: {0} / {1} / {2} / {3} / {4}."
	).format(
		product_type or "-",
		filters["printing_type"],
		filters["printing_route"],
		filters["extrusion_type"],
		filters["slitting_type"],
	)
	if throw:
		frappe.throw(message)
	return None, message


def find_process_route(route_filters):
	candidates = frappe.get_all(
		"SmartEdge Process Route",
		filters={
			"enabled": route_filters["enabled"],
			"printing_route": route_filters["printing_route"],
			"extrusion_type": route_filters["extrusion_type"],
			"slitting_type": route_filters["slitting_type"],
		},
		fields=["name", "product_type", "printing_type"],
		order_by="route_name asc",
	)
	for candidate in candidates:
		if get_route_filter_value(candidate.product_type) != route_filters["product_type"]:
			continue
		if get_route_filter_value(candidate.printing_type) != route_filters["printing_type"]:
			continue
		return candidate.name

	return None


def get_route_filter_value(value, fallback=""):
	value = str(value or "").strip()
	return value or fallback


def build_eb_route(configuration):
	route_doc, message = resolve_process_route(frappe._dict(configuration), throw=True)
	if message:
		frappe.throw(message)
	return [(row.operation, row.workstation) for row in sorted(route_doc.get("operations"), key=lambda row: row.sequence)]


def get_route_operations(doc, route_doc):
	rows = []
	warnings = []
	production_quantity = flt(doc.get("production_quantity"))

	# Once the user customizes the preview, the saved child rows are the
	# authoritative route for this generator.  Refresh Route is the only
	# supported way to request replacement with the Process Route default.
	if doc.get("operation_preview_customized") and not doc.get("_refresh_route"):
		return normalize_operation_preview_rows(doc, route_doc, production_quantity)

	# Older saved generators may not have the customization marker. Their
	# persisted operation snapshot is still authoritative; do not rebuild it
	# from Process Route after rows have been removed or reordered.
	if doc.get("name") and doc.get("operation_preview") and not doc.get("_refresh_route"):
		return normalize_operation_preview_rows(doc, route_doc, production_quantity)

	# Existing releases retain their saved operation snapshot and row identities.
	if doc.get("operation_preview") and not doc.get("_refresh_route") and (
		uses_existing_base_roll_stock(doc)
		or (doc.get("name") and frappe.db.exists(
		"SmartEdge Production Plan Entry",
		{"final_eb_bom_generator": doc.get("name"), "plan_type": "Final EB", "status": ["!=", "Cancelled"]},
		))):
		return [
			row.as_dict() if callable(getattr(row, "as_dict", None)) else dict(row)
			for row in doc.get("operation_preview")
		], warnings

	if not route_doc:
		return rows, warnings

	for route_operation in sorted(route_doc.get("operations") or [], key=lambda row: row.sequence):
		operation_name = route_operation.operation
		workstation = route_operation.workstation
		planning_category = route_operation.get("planning_category") or get_operation_planning_category(operation_name)
		# Older route masters may carry the extrusion category onto the QC
		# checkpoint.  Normalize the generated snapshot from the operation's
		# authoritative name so QC remains an intentional non-stock checkpoint
		# unless its route row explicitly selects a physical movement type.
		operation_text = str(operation_name or "")
		if planning_category != "QC" and ("qc" in operation_text.lower() or "quality" in operation_text.lower()):
			planning_category = "QC"
		stock_movement_type = route_operation.get("stock_movement_type") or "Non-Stock Operation"
		physical_processing_mode = route_operation.get("physical_processing_mode") or "New Operation Batch Transformation"
		wip_warehouse = _route_wip_warehouse(doc, route_operation, stock_movement_type)
		if not frappe.db.exists("Operation", operation_name):
			warnings.append(_("Missing Operation: {0}").format(operation_name))
			rows.append(
				{
					"sequence": route_operation.sequence,
					"route_operation_reference": route_operation.get("name"),
					"operation": operation_name,
					"planning_category": planning_category or "Other",
					"mandatory": route_operation.mandatory,
					"stock_movement_type": stock_movement_type,
					"physical_processing_mode": physical_processing_mode,
					"wip_warehouse": wip_warehouse,
					**operation_barcode_receiving_snapshot(operation_name),
				}
			)
			continue

		if not workstation:
			warnings.append(_("No Workstation configured for Operation: {0}").format(operation_name))
		elif not frappe.db.exists("Workstation", workstation):
			warnings.append(_("Configured Workstation does not exist for Operation {0}: {1}").format(operation_name, workstation))

		operation = frappe.db.get_value("Operation", operation_name, ["total_operation_time"], as_dict=True)
		standard_time = flt(operation.total_operation_time if operation else 0)
		if not standard_time:
			warnings.append(_("Standard Time Not Configured for Operation: {0}").format(operation_name))

		rates = get_workstation_rates(workstation)
		total_time_mins = standard_time * production_quantity
		machine_cost = flt(rates.machine_rate) * total_time_mins / 60
		labour_cost = flt(rates.labour_rate) * total_time_mins / 60

		rows.append(
			{
				"sequence": route_operation.sequence,
				"route_operation_reference": route_operation.get("name"),
				"operation": operation_name,
				"workstation": workstation,
				"planning_category": planning_category,
				"standard_time": standard_time,
				"time_uom": "Minutes",
				"planned_rate": flt(rates.machine_rate) + flt(rates.labour_rate),
				"machine_cost": machine_cost,
				"labour_cost": labour_cost,
				"mandatory": route_operation.mandatory,
				"stock_movement_type": stock_movement_type,
				"physical_processing_mode": physical_processing_mode,
				"wip_warehouse": wip_warehouse,
				**operation_barcode_receiving_snapshot(operation_name),
				"is_qc": 1 if planning_category == "QC" else 0,
				"is_printing": 1 if planning_category == "Printing" else 0,
				"is_slitting": 1 if planning_category == "Slitting" else 0,
				"is_extrusion": 1 if planning_category == "Extrusion" else 0,
			}
		)

	return rows, warnings


def normalize_operation_preview_rows(doc, route_doc, production_quantity):
	"""Recalculate editable operation rows without rebuilding the route.

	The Process Route supplies defaults for matching rows only.  Deleted rows
	remain deleted and newly-added rows are retained as independent operation
	selections; no Process Route document is modified.
	"""
	route_rows = {
		(row.get("operation"), row.get("workstation")): row
		for row in (route_doc.get("operations") or [])
	}
	rows = []
	warnings = []
	for sequence, source_row in enumerate(doc.get("operation_preview") or [], start=1):
		row = source_row.as_dict() if callable(getattr(source_row, "as_dict", None)) else dict(source_row)
		operation_name = row.get("operation")
		workstation = row.get("workstation")
		route_row = route_rows.get((operation_name, workstation)) or next(
			(candidate for candidate in (route_doc.get("operations") or []) if candidate.get("operation") == operation_name),
			None,
		)
		planning_category = row.get("planning_category") or (route_row or {}).get("planning_category") or get_operation_planning_category(operation_name)
		operation_text = str(operation_name or "")
		if planning_category != "QC" and ("qc" in operation_text.lower() or "quality" in operation_text.lower()):
			planning_category = "QC"
		stock_movement_type = row.get("stock_movement_type") or (route_row or {}).get("stock_movement_type") or "Non-Stock Operation"
		physical_processing_mode = row.get("physical_processing_mode") or (route_row or {}).get("physical_processing_mode") or "New Operation Batch Transformation"
		wip_warehouse = row.get("wip_warehouse") or (_route_wip_warehouse(doc, route_row, stock_movement_type) if route_row else None)
		operation = frappe.db.get_value("Operation", operation_name, ["total_operation_time"], as_dict=True) if operation_name else None
		standard_time = flt(operation.total_operation_time if operation else 0)
		if not operation_name or not frappe.db.exists("Operation", operation_name):
			warnings.append(_("Missing Operation: {0}").format(operation_name or ""))
		if not workstation or not frappe.db.exists("Workstation", workstation):
			warnings.append(_("No valid Workstation configured for Operation: {0}").format(operation_name or ""))
		if not standard_time:
			warnings.append(_("Standard Time Not Configured for Operation: {0}").format(operation_name or ""))
		rates = get_workstation_rates(workstation)
		total_time_mins = standard_time * production_quantity
		rows.append({
			**operation_preview_row_payload(row, sequence),
			"sequence": sequence,
			"operation": operation_name,
			"workstation": workstation,
			"planning_category": planning_category or "Other",
			"standard_time": standard_time,
			"time_uom": row.get("time_uom") or "Minutes",
			"planned_rate": flt(rates.machine_rate) + flt(rates.labour_rate),
			"machine_cost": flt(rates.machine_rate) * total_time_mins / 60,
			"labour_cost": flt(rates.labour_rate) * total_time_mins / 60,
			"mandatory": 1 if row.get("mandatory", 1) else 0,
			"stock_movement_type": stock_movement_type,
			"physical_processing_mode": physical_processing_mode,
			"wip_warehouse": wip_warehouse,
			**operation_barcode_receiving_snapshot(operation_name),
			"is_qc": 1 if planning_category == "QC" else 0,
			"is_printing": 1 if planning_category == "Printing" else 0,
			"is_slitting": 1 if planning_category == "Slitting" else 0,
			"is_extrusion": 1 if planning_category == "Extrusion" else 0,
		})
	return rows, warnings


def get_workstation_rates(workstation):
	if not workstation or not frappe.db.exists("Workstation", workstation):
		return frappe._dict({"machine_rate": 0, "labour_rate": 0})

	meta = frappe.get_meta("Workstation", cached=True)
	fields = ["hour_rate"]
	if meta.has_field("custom_machine_cost_per_hour"):
		fields.append("custom_machine_cost_per_hour")
	if meta.has_field("custom_labour_cost_per_hour"):
		fields.append("custom_labour_cost_per_hour")

	values = frappe.db.get_value("Workstation", workstation, fields, as_dict=True) or {}
	machine_rate = flt(values.get("custom_machine_cost_per_hour")) if "custom_machine_cost_per_hour" in values else 0
	labour_rate = flt(values.get("custom_labour_cost_per_hour")) if "custom_labour_cost_per_hour" in values else 0
	if not machine_rate and not labour_rate:
		machine_rate = flt(values.get("hour_rate"))

	return frappe._dict({"machine_rate": machine_rate, "labour_rate": labour_rate})


def get_operation_warning(operation_name, workstation, standard_time):
	if not workstation:
		return _("No Workstation configured for Operation: {0}").format(operation_name)
	if not frappe.db.exists("Workstation", workstation):
		return _("Configured Workstation does not exist: {0}").format(workstation)
	if not standard_time:
		return _("Standard Time Not Configured")
	return ""


def get_operation_planning_category(operation_name):
	if frappe.get_meta("Operation", cached=True).has_field("custom_planning_category"):
		return frappe.db.get_value("Operation", operation_name, "custom_planning_category") or "Other"

	operation_text = (operation_name or "").lower()
	if "extrusion" in operation_text:
		return "Extrusion"
	if "printing" in operation_text:
		return "Printing"
	if "slitting" in operation_text:
		return "Slitting"
	if "qc" in operation_text:
		return "QC"
	if "packing" in operation_text:
		return "Packing"
	return "Other"


def calculate_bom_preview(source):
	doc = frappe._dict(source)
	apply_item_configuration_defaults(doc)
	apply_process_defaults(doc)

	materials = calculate_component_requirements(doc)
	batch_allocations = calculate_batch_allocations(doc, materials)
	component_weight = get_component_weight_kg(materials)
	if uses_existing_base_roll_stock(doc):
		# Existing rolls already contain the prepared materials.  Keep the
		# finished-weight calculation meaningful without reconstructing raw
		# compound/shade consumption or creating material requirements.
		selected_meters = get_selected_base_roll_meters(doc)
		# Existing stock is the actual production input. Keep the required
		# quantity from the Sales Order untouched and derive only the planned
		# production quantity from selected physical roll meters.
		set_doc_value(doc, "production_quantity", selected_meters)
		component_weight = selected_meters * (
			flt(doc.get("thickness_mm")) * flt(doc.get("width_mm")) * flt(doc.get("weight_factor")) / 1000
		)
	weight = calculate_weight(
		doc.get("thickness_mm"),
		doc.get("width_mm"),
		doc.get("weight_factor"),
		component_weight,
	)
	if uses_batch_consumption(doc):
		set_doc_value(
			doc,
			"production_quantity",
			calculate_production_quantity(component_weight, weight["weight_per_meter_kg"]),
		)
		apply_component_consumption_per_meter(doc, materials, doc.get("production_quantity"))
	doc.update(weight)
	route_doc, route_warning = resolve_process_route(doc)
	doc["selected_route"] = route_doc.name if route_doc else None
	additional_costs, missing_consumables = calculate_consumable_costs(doc, route_doc)
	operations, route_warnings = get_route_operations(doc, route_doc)
	if route_warning:
		route_warnings.append(route_warning)
	material_total = sum(flt(row.get("amount")) for row in materials)
	additional_cost_total = sum(flt(row.get("total_cost")) for row in additional_costs)
	machine_total = sum(flt(row.get("machine_cost")) for row in operations)
	labour_total = sum(flt(row.get("labour_cost")) for row in operations)
	total_operation_cost = machine_total + labour_total
	total_production_cost = material_total + additional_cost_total + total_operation_cost

	compound_required = next((row for row in materials if row["component_type"] == "Compound"), {})
	shade_required = next((row for row in materials if row["component_type"] == "Base Colour / Shade"), {})
	component_weight_per_meter = (
		get_component_weight_kg((compound_required, shade_required)) / flt(doc.get("production_quantity"))
		if flt(doc.get("production_quantity"))
		else 0
	)
	difference = 0 if uses_existing_base_roll_stock(doc) else flt(weight["weight_per_meter_kg"]) - component_weight_per_meter

	warnings = []
	if abs(difference) > MATERIAL_TOLERANCE:
		warnings.append(
			_(
				"Calculated EB weight is {0} Kg/m. Compound + Shade consumption is {1} Kg/m. Difference: {2} Kg/m."
			).format(
				flt(weight["weight_per_meter_kg"], 6),
				flt(component_weight_per_meter, 6),
				flt(difference, 6),
			)
		)
	for row in materials:
		if flt(row.get("shortage_qty")) < 0:
			warnings.append(
				_("{0} stock shortage: {1} {2}.").format(
					row.get("component_type"),
					flt(abs(row.get("shortage_qty")), 6),
					row.get("uom") or "",
				)
			)
	if missing_consumables:
		warnings.append(_("Missing or disabled SmartEdge Cost Head(s): {0}.").format(", ".join(missing_consumables)))
	warnings.extend(route_warnings)

	status = get_status(doc, difference, materials, missing_consumables, route_warnings)

	return {
		**weight,
		"production_quantity": flt(doc.get("production_quantity")),
		"compound_item": compound_required.get("item_code"),
		"base_colour_item": shade_required.get("item_code"),
		"compound_consumption_per_meter": compound_required.get("consumption_per_meter", 0),
		"compound_total_required": compound_required.get("total_quantity", 0),
		"compound_available_qty": compound_required.get("available_stock", 0),
		"compound_shortage_qty": compound_required.get("shortage_qty", 0),
		"shade_consumption_per_meter": shade_required.get("consumption_per_meter", 0),
		"shade_total_required": shade_required.get("total_quantity", 0),
		"shade_available_qty": shade_required.get("available_stock", 0),
		"shade_shortage_qty": shade_required.get("shortage_qty", 0),
		"material_weight_status": "Material Weight Matched"
		if abs(difference) <= MATERIAL_TOLERANCE
		else "Material Weight Mismatch",
		"material_weight_difference_kg_per_meter": difference,
		"materials": materials,
		**batch_allocations,
		"additional_costs": additional_costs,
		"operations": operations,
		"compound_cost": compound_required.get("amount", 0),
		"shade_cost": shade_required.get("amount", 0),
		"material_cost": material_total,
		"additional_consumable_cost": additional_cost_total,
		"operation_cost": machine_total,
		"labour_cost": labour_total,
		"total_production_cost": total_production_cost,
		"cost_per_meter": total_production_cost / flt(doc.get("production_quantity"))
		if flt(doc.get("production_quantity"))
		else 0,
		"warnings": "\n".join(warnings),
		"status": status,
		"missing_consumables": missing_consumables,
		"selected_route": route_doc.name if route_doc else None,
		"finished_bom": doc.get("finished_bom"),
		"route_summary": get_route_summary(doc, route_doc),
	}


def apply_item_configuration_defaults(doc):
	if not doc.get("finished_item"):
		return

	config = get_finished_item_configuration(doc.get("finished_item"))
	locked_weight_factor = get_locked_weight_factor(doc)
	for fieldname, value in config.items():
		if value in (None, ""):
			continue
		if fieldname == "weight_factor":
			set_doc_value(doc, fieldname, locked_weight_factor if locked_weight_factor is not None else value)
			continue
		if fieldname in {"printing_route", "extrusion_type", "slitting_requirement"} and doc.get(
			fieldname
		):
			continue
		if fieldname == "source_warehouse" and doc.get(fieldname):
			continue
		if fieldname in {"thickness_mm", "width_mm"} and flt(doc.get(fieldname)):
			continue
		set_doc_value(doc, fieldname, value)


def get_locked_weight_factor(doc):
	"""Keep the stored factor once planning or production has started."""
	persisted = get_persisted_generator_state(doc)
	if not persisted:
		return None

	status = get_generator_lifecycle_status(persisted)
	if status not in WEIGHT_FACTOR_LOCKED_STATUSES and persisted.get("status") not in WEIGHT_FACTOR_LOCKED_STATUSES:
		return None

	if flt(persisted.get("weight_factor")) <= 0:
		frappe.throw(
			_("The stored Weight Factor is missing for this production record; an authorized recalculation is required.")
		)

	return flt(persisted.get("weight_factor"))


def get_persisted_generator_state(doc):
	name = doc.get("name")
	if not name:
		return None

	return frappe.db.get_value(
		"Final EB BOM Generator",
		name,
		["status", "production_status", "weight_factor"],
		as_dict=True,
	)


def apply_process_defaults(doc):
	if doc.get("extrusion_type") == "Wide Sheet Extrusion" and doc.get("slitting_requirement") in (
		None,
		"",
		"None",
	):
		set_doc_value(doc, "slitting_requirement", "400 mm Wide Sheet Slitting")
	elif doc.get("extrusion_type") == "Single Mould Extrusion" and not doc.get("slitting_requirement"):
		set_doc_value(doc, "slitting_requirement", "None")


def set_doc_value(doc, fieldname, value):
	setter = getattr(doc, "set", None)
	if callable(setter):
		setter(fieldname, value)
	else:
		doc[fieldname] = value


def get_status(doc, difference, materials, missing_consumables, route_warnings):
	lifecycle_status = get_generator_lifecycle_status(doc)
	if lifecycle_status in {"Partially Planned", "Planned", "In Production", "Completed", "On Hold", "Cancelled"}:
		return lifecycle_status
	if any(flt(row.get("shortage_qty")) < 0 for row in materials):
		return "Draft"
	if route_warnings:
		return "Draft"
	if abs(difference) > MATERIAL_TOLERANCE:
		return "Draft"
	if missing_consumables:
		return "Draft"
	if uses_existing_base_roll_stock(doc) and doc.get("finished_item") and doc.get("base_colour_item") and doc.get("selected_route"):
		return "Ready for Planning"
	if doc.get("finished_item") and doc.get("compound_item") and doc.get("base_colour_item") and doc.get("selected_route"):
		return "Ready for Planning"
	return "Draft"


def get_generator_lifecycle_status(doc):
	"""Return the preserved production lifecycle status.

	The visible ``status`` field is the persisted Material Workflow status. Older
	records may not be reconciled yet, so fall back to its legacy value.
	"""
	production_status = doc.get("production_status")
	if production_status in GENERATOR_LIFECYCLE_STATUSES:
		return production_status
	status = doc.get("status")
	if status in GENERATOR_LIFECYCLE_STATUSES:
		return status
	if status in {"Material Pending", "Material In Progress"}:
		return "Draft"
	if status in {"Ready for Planning", "Planned"}:
		return status
	return "Draft"


def get_bom_generator_status(production):
	"""Calculate the one overall production status from authoritative records.

	``production_status`` and the material-specific status fields remain internal
	state.  This resolver is the only source for the user-facing ``status``
	field, and intentionally derives planning/execution state from the saved
	route, plan entries and jobs rather than operation names.
	"""
	doc = frappe.get_doc("Final EB BOM Generator", production) if isinstance(production, str) else production
	if doc.get("docstatus") == 2 or doc.get("status") == "Cancelled" or get_generator_lifecycle_status(doc) == "Cancelled":
		return "Cancelled"

	children = frappe.get_all(
		"Final EB BOM Generator",
		filters={"multi_product_parent": doc.name},
		pluck="name",
		order_by="creation asc, name asc",
		limit_page_length=500,
	) if doc.name else []
	if children:
		return _resolve_multi_product_status(children)

	configured = bool(
		doc.get("finished_item")
		and (uses_existing_base_roll_stock(doc) or (doc.get("compound_item") and doc.get("base_colour_item")))
	)
	if not configured:
		return "Draft"

	try:
		from smart_edge_custom.manufacturing.planning import get_completed_parent_status, get_mandatory_route_operation_rows, get_route_plan_entries
		rows = get_mandatory_route_operation_rows(doc.name)
	except Exception:
		rows = []
	if not rows:
		try:
			from smart_edge_custom.manufacturing.material_production import build_material_planning_context
			context = build_material_planning_context(doc, include_planning_details=False)
		except Exception:
			context = None
		if context and context.get("workflow_status") in {
			"Ready to Send to Planning", "Materials Produced", "Sent to Planning"
		}:
			return "Ready for Planning"
		if context and context.get("workflow_status") in {"Material Production In Progress", "Material Production Planned"}:
			return "Material In Progress"
		return "Material Pending" if context and context.get("overall_status") == "Waiting for Raw Material" else "Draft"
	route_completed = get_completed_parent_status(doc.name) == "Completed"
	if route_completed and has_required_final_stock_posting(doc):
		return "Completed"
	entries = []
	for row in rows:
		entries.extend(get_route_plan_entries(doc.name, row.name) or [])
	try:
		from smart_edge_custom.manufacturing.material_production import build_material_planning_context
		context = build_material_planning_context(doc, include_planning_details=False)
	except Exception:
		context = None
	if not entries:
		if context and context.get("workflow_status") in {"Material Production In Progress", "Material Production Planned"}:
			return "Material In Progress"
		if context and (context.get("overall_status") == "Waiting for Raw Material" or context.get("workflow_status") == "Material Configuration Pending"):
			return "Material Pending"
		return "Ready for Planning"
	statuses = {entry.get("status") for entry in entries}
	jobs = frappe.get_all(
		"SmartEdge Production Job",
		filters={"plan_entry": ["in", [entry.name for entry in entries]], "status": ["!=", "Cancelled"]},
		fields=["status"],
		limit_page_length=500,
	)
	job_statuses = {job.status for job in jobs}
	if statuses.intersection({"In Progress", "Completed", "Paused"}) or job_statuses.intersection({"In Progress", "Completed", "Paused"}):
		return "In Production"
	if context:
		if context.get("workflow_status") in {"Material Production In Progress", "Material Production Planned"}:
			return "Material In Progress"
		if context.get("overall_status") == "Waiting for Raw Material" or context.get("workflow_status") == "Material Configuration Pending":
			return "Material Pending"
	if statuses and statuses.issubset({"Planned"}):
		return "Planned"
	if "Planned" in statuses:
		return "Partially Planned"
	return "Ready for Planning"


def has_required_final_stock_posting(doc):
	"""Return whether the configured posting mode has a valid final posting."""
	if doc.get("stock_posting_mode") == LEGACY_NON_STOCK:
		return True
	stock_entry = doc.get("final_manufacturing_stock_entry")
	posted_qty = flt(doc.get("final_stock_posted_qty"))
	if not doc.get("finished_item"):
		return False
	if not stock_entry or posted_qty <= 0:
		# Physical-WIP routes post one submitted receipt per packed roll and
		# therefore legitimately have no single generator-level Stock Entry link.
		# Validate that authoritative terminal-job/roll receipts cover the full
		# accepted quantity before treating the production as complete.
		return bool(get_verified_final_stock_posted_qty(doc) > 0)
	entry = frappe.db.get_value(
		"Stock Entry",
		stock_entry,
		["docstatus", "purpose", "company"],
		as_dict=True,
	)
	if (
		not entry
		or cint(entry.docstatus) != 1
		or entry.purpose != "Manufacture"
		or (doc.get("company") and entry.company != doc.company)
	):
		return False
	finished_qty = sum(
		flt(row.qty)
		for row in frappe.get_all(
			"Stock Entry Detail",
			filters={
				"parent": stock_entry,
				"parenttype": "Stock Entry",
				"item_code": doc.finished_item,
				"is_finished_item": 1,
			},
			fields=["qty"],
			limit_page_length=100,
		)
	)
	return abs(finished_qty - posted_qty) <= PRODUCTION_QUANTITY_TOLERANCE


def get_verified_final_stock_posted_qty(doc):
	"""Return verified terminal-operation stock quantity without creating stock.

	This is deliberately evidence-based: a completed job quantity is accepted
	only when its submitted manufacturing entry or its submitted physical-roll
	receipts can be tied to that terminal job and finished item.
	"""
	if isinstance(doc, str):
		doc = frappe.get_doc("Final EB BOM Generator", doc)
	if doc.get("stock_posting_mode") == LEGACY_NON_STOCK or not doc.get("finished_item"):
		return 0.0
	try:
		from smart_edge_custom.manufacturing.planning import get_final_finished_jobs
		jobs = get_final_finished_jobs(doc.name)
	except Exception:
		return 0.0
	if not jobs:
		return 0.0
	total = 0.0
	for job in jobs:
		posted_qty = flt(job.get("stock_posted_qty"))
		if posted_qty <= 0:
			return 0.0
		if job.get("manufacturing_stock_entry"):
			entry = frappe.db.get_value(
				"Stock Entry",
				job.manufacturing_stock_entry,
				["docstatus", "purpose"],
				as_dict=True,
			)
			if not entry or cint(entry.docstatus) != 1:
				return 0.0
			finished_qty = sum(
				flt(row.qty)
				for row in frappe.get_all(
					"Stock Entry Detail",
					filters={
						"parent": job.manufacturing_stock_entry,
						"parenttype": "Stock Entry",
						"item_code": doc.finished_item,
						"is_finished_item": 1,
					},
					fields=["qty"],
				)
			)
			if abs(finished_qty - posted_qty) > PRODUCTION_QUANTITY_TOLERANCE:
				return 0.0
		else:
			# Physical packing receipts are tied to the terminal job by packing_job
			# and to the stock transaction by its existing immutable remark.
			rolls = frappe.get_all(
				"SmartEdge Roll",
				filters={
					"packing_job": job.name,
					"qc_status": "Passed",
					"process_status": "Packed",
					"packing_status": "Packed",
				},
				fields=["name", "current_meter_quantity"],
				limit_page_length=1000,
			)
			if not rolls:
				return 0.0
			roll_qty = 0.0
			for roll in rolls:
				entry = frappe.db.get_value(
					"Stock Entry",
					{"remarks": f"SmartEdge physical Packing roll {roll.name}", "docstatus": 1},
					["name"],
				)
				if not entry:
					return 0.0
				roll_qty += flt(roll.current_meter_quantity)
			if abs(roll_qty - posted_qty) > PRODUCTION_QUANTITY_TOLERANCE:
				return 0.0
		total += posted_qty
	return total


def _resolve_multi_product_status(children):
	"""Aggregate child production states without creating parent transactions."""
	statuses = [get_bom_generator_status(name) for name in children]
	if statuses and all(status == "Completed" for status in statuses):
		return "Completed"
	if any(status == "Cancelled" for status in statuses) and all(status == "Cancelled" for status in statuses):
		return "Cancelled"
	if any(status == "In Production" for status in statuses):
		return "In Production"
	if any(status == "Completed" for status in statuses):
		return "In Production"
	if any(status == "Material In Progress" for status in statuses):
		return "Material In Progress"
	if any(status == "Material Pending" for status in statuses):
		return "Material Pending"
	if all(status == "Planned" for status in statuses):
		return "Planned"
	if any(status in {"Planned", "Partially Planned"} for status in statuses):
		return "Partially Planned"
	if all(status == "Ready for Planning" for status in statuses):
		return "Ready for Planning"
	return "Draft"


def get_route_summary(doc, route_doc):
	if not route_doc:
		return {}

	return {
		"route": route_doc.name,
		"route_name": route_doc.route_name,
		"product_type": route_doc.product_type or doc.get("custom_product_type_design_category"),
		"printing_type": doc.get("printing_type"),
		"printing_route": doc.get("printing_route"),
		"extrusion_type": doc.get("extrusion_type"),
		"slitting_requirement": doc.get("slitting_requirement"),
	}


def apply_preview_to_doc(doc, preview):
	for fieldname in (
		"finished_bom",
		"production_quantity",
		"weight_per_meter_gm",
		"weight_per_meter_kg",
		"total_eb_weight_kg",
		"compound_consumption_per_meter",
		"compound_total_required",
		"compound_available_qty",
		"compound_shortage_qty",
		"shade_consumption_per_meter",
		"shade_total_required",
		"shade_available_qty",
		"shade_shortage_qty",
		"material_weight_status",
		"material_weight_difference_kg_per_meter",
		"compound_cost",
		"shade_cost",
		"material_cost",
		"additional_consumable_cost",
		"operation_cost",
		"labour_cost",
		"total_production_cost",
		"cost_per_meter",
		"warnings",
		"selected_route",
	):
		if doc.meta.has_field(fieldname):
			doc.set(fieldname, preview.get(fieldname))
	if doc.meta.has_field("production_status"):
		doc.set("production_status", preview.get("status"))

	doc.set("material_preview", [])
	for row in preview.get("materials") or []:
		doc.append("material_preview", row)

	doc.set("additional_costs", [])
	for row in preview.get("additional_costs") or []:
		doc.append("additional_costs", row)

	doc.set("operation_preview", [])
	for sequence, row in enumerate(preview.get("operations") or [], start=1):
		doc.append("operation_preview", operation_preview_row_payload(row, sequence))

	for table_field in ("compound_batch_allocations", "shade_batch_allocations"):
		if not doc.meta.has_field(table_field):
			continue
		doc.set(table_field, [])
		for row in preview.get(table_field) or []:
			doc.append(table_field, row)


def validate_ready_for_planning(doc):
	doc.check_permission("write")
	preview = calculate_bom_preview(doc.as_dict())
	apply_preview_to_doc(doc, preview)
	validate_production_quantity_requirement(doc, show_warning=False)

	required = {
		"finished_item": _("Finished Product Item"),
		"company": _("Company"),
		"base_colour_item": _("Base Colour Item"),
		"extrusion_type": _("Extrusion Type"),
	}
	if not uses_existing_base_roll_stock(doc):
		required["compound_item"] = _("Compound Item")
	for fieldname, label in required.items():
		if not doc.get(fieldname):
			frappe.throw(_("{0} is required.").format(label))

	for fieldname, label in (
		("production_quantity", _("Production Quantity")),
	):
		if flt(doc.get(fieldname)) < 0:
			frappe.throw(_("{0} cannot be negative.").format(label))
	if not uses_existing_base_roll_stock(doc):
		for fieldname, label in (
			("compound_consumption_batches", _("Compound Consumption in Batches")),
			("shade_consumption_batches", _("Shade Consumption in Batches")),
		):
			validate_batch_count(doc.get(fieldname), label)

	if doc.get("printing_type") != "Solid" and not doc.get("printing_route"):
		frappe.throw(_("Printing Route must be selected for printed products."))

	if not preview.get("selected_route"):
		frappe.throw(preview.get("warnings") or _("No manufacturing route configured for this combination."))
	if not (doc.get("operation_preview") or []):
		frappe.throw(_("Add at least one operation before sending to planning."))

	if not uses_existing_base_roll_stock(doc) and abs(flt(doc.material_weight_difference_kg_per_meter)) > MATERIAL_TOLERANCE and not doc.allow_weight_mismatch:
		frappe.throw(_("Material weight mismatch must be corrected or acknowledged before sending to planning."))

	for row in doc.get("operation_preview") or []:
		if not row.operation or not frappe.db.exists("Operation", row.operation):
			frappe.throw(_("Missing Operation master: {0}").format(row.operation or ""))
		if not row.workstation or not frappe.db.exists("Workstation", row.workstation):
			frappe.throw(_("Missing Workstation for Operation: {0}").format(row.operation))

	if preview.get("missing_consumables"):
		frappe.throw(
			_("Missing or disabled SmartEdge Cost Head(s): {0}.").format(
				", ".join(preview.get("missing_consumables"))
			)
		)

	if not doc.get("additional_costs"):
		frappe.throw(_("No SmartEdge Cost Heads are configured for the selected route."))

	if not uses_existing_base_roll_stock(doc):
		validate_material_availability_for_release(doc, preview.get("materials"))
	validate_stock_posting_mode(doc, for_planning=True)

	return preview


def get_stock_posting_mode(production):
	"""Return the effective mode; an absent value is always legacy."""
	mode = get_stored_stock_posting_mode(production)
	return mode if mode in (LEGACY_NON_STOCK, PHYSICAL_WIP) else LEGACY_NON_STOCK


def get_stored_stock_posting_mode(production):
	"""Return the persisted value without applying the legacy-safe fallback."""
	if not production:
		return None
	if isinstance(production, str):
		try:
			mode = frappe.db.get_value("Final EB BOM Generator", production, "stock_posting_mode")
		except Exception:
			mode = None
	else:
		mode = production.get("stock_posting_mode")
	return mode


def stock_posting_mode_schema_available():
	try:
		return bool(frappe.db.has_column("Final EB BOM Generator", "stock_posting_mode"))
	except Exception:
		return False


def _posting_activity_exists(production):
	"""Conservative lock check for all records that make mode changes unsafe."""
	checks = (
		("SmartEdge Production Plan Entry", {"final_eb_bom_generator": production}),
		("SmartEdge Production Job", {"final_eb_bom_generator": production}),
		("SmartEdge Production Lot", {"final_eb_bom_generator": production}),
		("Quality Inspection", {"custom_final_eb_bom_generator": production}),
	)
	for doctype, filters in checks:
		try:
			if frappe.db.exists(doctype, filters):
				return True
		except Exception:
			# Optional historical fields differ across deployments; status and stock
			# references below remain the hard lock in those deployments.
			continue
	return False


def _validate_physical_route(doc):
	rows = [row for row in (doc.get("operation_preview") or []) if row.get("mandatory")]
	physical_rows = [row for row in rows if row.get("stock_movement_type") in PHYSICAL_MOVEMENT_TYPES]
	if not physical_rows:
		frappe.throw(_("Physical WIP requires at least one mandatory stock movement operation."))

	for row in physical_rows:
		warehouse = row.get("wip_warehouse")
		if not warehouse:
			frappe.throw(_("Physical WIP operation {0} requires a WIP Warehouse.").format(row.get("operation") or ""))
		warehouse_fields = ["name", "company", "is_group"]
		try:
			warehouse_doc = frappe.db.get_value("Warehouse", warehouse, warehouse_fields, as_dict=True)
		except Exception:
			warehouse_doc = None
		if not warehouse_doc or warehouse_doc.company != doc.company or warehouse_doc.is_group:
			frappe.throw(_("WIP Warehouse {0} is invalid for company {1}.").format(warehouse, doc.company))

	item = frappe.db.get_value(
		"Item", doc.get("finished_item"), ["name", "is_stock_item", "disabled", "has_batch_no", "stock_uom"], as_dict=True
	)
	if not item or not item.is_stock_item or item.disabled:
		frappe.throw(_("Physical WIP requires an enabled stock Finished Goods Item."))
	if not item.has_batch_no:
		frappe.throw(_("Physical WIP requires a batch-controlled Finished Goods Item."))
	if not item.stock_uom:
		frappe.throw(_("Physical WIP requires a stock UOM on the Finished Goods Item."))
	if item.stock_uom != "Meter" and flt(frappe.db.get_value(
		"UOM Conversion Detail", {"parent": item.name, "uom": "Meter"}, "conversion_factor"
	)) <= 0:
		frappe.throw(_("Physical WIP requires a valid Meter conversion for Finished Goods Item {0}.").format(item.name))

	# Non-QC non-stock stages between physical stages would break the WIP chain.
	first = min(rows.index(row) for row in physical_rows)
	last = max(rows.index(row) for row in physical_rows)
	for row in rows[first:last + 1]:
		if row in physical_rows or (row.get("planning_category") or "").upper() == "QC":
			continue
		if row.get("stock_movement_type") not in PHYSICAL_MOVEMENT_TYPES:
			frappe.throw(_("Physical WIP route has a non-stock operation between physical stages: {0}.").format(row.get("operation") or ""))


def validate_stock_posting_mode(doc, for_planning=False):
	"""Validate selection and enforce immutable parent-level posting mode."""
	mode = doc.get("stock_posting_mode") or LEGACY_NON_STOCK
	if mode not in (LEGACY_NON_STOCK, PHYSICAL_WIP):
		frappe.throw(_("Invalid Stock Posting Mode: {0}").format(mode))

	if doc.get("name"):
		try:
			stored = frappe.db.get_value("Final EB BOM Generator", doc.name, "stock_posting_mode")
			stored_effective = stored if stored in (LEGACY_NON_STOCK, PHYSICAL_WIP) else LEGACY_NON_STOCK
			has_activity = _posting_activity_exists(doc.name)
			if stored and stored != mode and has_activity:
				frappe.throw(_("Stock Posting Mode cannot change after production activity has started."))
			if stored and stored != mode and (doc.get("production_status") not in (None, "", "Draft")):
				frappe.throw(_("Stock Posting Mode cannot change after planning release."))
			if not stored and mode == PHYSICAL_WIP and (
				has_activity or doc.get("production_status") not in (None, "", "Draft")
			):
				frappe.throw(_("A historical or started production without a locked mode must remain Legacy Non-Stock."))
			doc.stock_posting_mode = mode
			if stored_effective == PHYSICAL_WIP and mode != PHYSICAL_WIP:
				frappe.throw(_("A Physical WIP production cannot be changed to Legacy Non-Stock."))
		except frappe.ValidationError:
			raise
		except Exception:
			# The field is unavailable until the approved schema migration runs.
			# The explicit default and posting fallback remain legacy-safe meanwhile.
			pass

	if for_planning and mode == PHYSICAL_WIP:
		if not stock_posting_mode_schema_available():
			frappe.throw(_("Stock Posting Mode schema is not migrated; Physical WIP planning is unavailable."))
		from smart_edge_custom.manufacturing.physical_operation_stock import enabled
		if not enabled():
			frappe.throw(_("Physical WIP is not enabled for new production planning."))
		_validate_physical_route(doc)


@frappe.whitelist()
def classify_stock_posting_modes():
	"""Read-only dry-run classification; never writes production documents."""
	if not stock_posting_mode_schema_available():
		return {
			"status": "Schema migration required",
			"message": _("Final EB BOM Generator.stock_posting_mode is not present; no classification was performed."),
			"records": [],
		}
	results = []
	for row in frappe.get_all(
		"Final EB BOM Generator",
		fields=["name", "status", "production_status", "stock_posting_mode", "final_manufacturing_stock_entry"],
		limit_page_length=0,
	):
		physical_evidence = False
		stock_entries = []
		if row.final_manufacturing_stock_entry:
			stock_entries.append(row.final_manufacturing_stock_entry)
		for job in frappe.get_all(
			"SmartEdge Production Job",
			filters={"final_eb_bom_generator": row.name},
			fields=["manufacturing_stock_entry"],
			limit_page_length=0,
		):
			if job.manufacturing_stock_entry:
				stock_entries.append(job.manufacturing_stock_entry)
		for stock_entry in set(stock_entries):
			remarks = frappe.db.get_value("Stock Entry", stock_entry, "remarks") or ""
			purpose = frappe.db.get_value("Stock Entry", stock_entry, "purpose")
			physical_evidence = physical_evidence or (
				frappe.db.get_value("Stock Entry", stock_entry, "docstatus") == 1
				and (
					remarks.startswith("SmartEdge physical operation ")
					or remarks.startswith("SmartEdge incremental Packing physical Repack ")
					or remarks.startswith("SmartEdge physical Packing roll ")
					or (stock_entry == row.final_manufacturing_stock_entry and purpose == "Repack")
				)
			)
		mode = row.stock_posting_mode if row.stock_posting_mode in (LEGACY_NON_STOCK, PHYSICAL_WIP) else None
		classification = mode or (PHYSICAL_WIP if physical_evidence else LEGACY_NON_STOCK)
		if not mode and physical_evidence and not row.final_manufacturing_stock_entry:
			classification = "Manual Review"
		results.append({"production": row.name, "classification": classification, "stored_mode": mode, "physical_evidence": physical_evidence})
	return results


def validate_material_availability_for_release(doc, materials):
	"""Allow planning release when physical shortage is covered by valid linked production."""
	shortages = get_material_shortages(materials, doc.get("source_warehouse"))
	if not shortages:
		return

	from smart_edge_custom.manufacturing.material_production import build_material_planning_context

	context = build_material_planning_context(doc, include_planning_details=False)
	requirements = {
		row.get("item_code"): row
		for row in context.get("requirements") or []
		if row.get("item_code")
	}
	uncovered = []
	for shortage in shortages:
		requirement = requirements.get(shortage.get("item_code")) or {}
		planned_stock_qty = flt(requirement.get("already_planned_batches")) * flt(
			requirement.get("weight_per_batch")
		)
		planned_kg = (
			convert_stock_qty_to_kg(
				requirement.get("item_code"),
				requirement.get("stock_uom"),
				planned_stock_qty,
			)
			if requirement
			else 0
		)
		remaining = max(flt(shortage.get("shortage")) - planned_kg, 0)
		if remaining > MATERIAL_TOLERANCE:
			uncovered.append(
				{
					**shortage,
					"planned": min(planned_kg, flt(shortage.get("shortage"))),
					"uncovered": remaining,
				}
			)

	if uncovered:
		throw_material_shortages(uncovered)


def _multi_product_release_children(parent_name):
	return frappe.get_all(
		"Final EB BOM Generator",
		filters={"multi_product_parent": parent_name},
		fields=["name", "multi_product_product_row", "production_status", "status"],
		order_by="creation asc, name asc",
		limit_page_length=500,
	)


def _multi_product_roll_requests(selection):
	requests = []
	for row in selection.get("product_allocations") or []:
		count = cint(row.get("selected_roll_count"))
		if count > 0:
			requests.append({
				"product_row": str(row.get("product_row") or row.get("finished_item")),
				"finished_item": row.get("finished_item"),
				"roll_length": flt(row.get("roll_length")),
				"count": count,
			})
	return sorted(requests, key=lambda row: (row["count"], row["product_row"], row["roll_length"]))


def _assign_multi_product_rolls(selection, availability):
	"""Assign distinct physical Rolls deterministically from shared length pools."""
	pools = {
		flt(group.get("roll_size_meter")): sorted(
			group.get("eligible_rolls") or [],
			key=lambda roll: (flt(roll.get("meter")), roll.get("name") or ""),
		)
		for group in availability.get("groups") or []
	}
	assignments = {}
	for request in _multi_product_roll_requests(selection):
		candidates = pools.get(request["roll_length"], [])
		if len(candidates) < request["count"]:
			frappe.throw(
				_("Only {0} physical Roll(s) remain available at {1} meters for Finished Product {2}.").format(
					len(candidates), cint(request["roll_length"]), request["finished_item"]
				)
			)
		chosen = candidates[:request["count"]]
		pools[request["roll_length"]] = candidates[request["count"]:]
		assignments.setdefault(request["product_row"], []).extend(chosen)
	return assignments


def _lock_multi_product_rolls(assignments, doc, availability):
	"""Revalidate the exact physical assignment after acquiring row locks."""
	roll_names = sorted({roll.get("name") for rolls in assignments.values() for roll in rolls if roll.get("name")})
	if not roll_names:
		frappe.throw(_("No physical Base Rolls were assigned to the selected Finished Products."))
	locked = frappe.db.sql(
		"""
		select name, finished_item, current_meter_quantity, qc_status, process_status,
		       packing_status, current_roll_group, reserved_for_plan_entry,
		       current_warehouse, source_warehouse, source_production_job,
		       source_plan_entry, current_route_operation_reference, current_operation,
		       source_batch, operation_output_identity, roll_sequence, creation
		from `tabSmartEdge Roll`
		where name in %(names)s
		order by name asc
		for update
		""",
		{"names": tuple(roll_names)},
		as_dict=True,
	)
	by_name = {row.name: row for row in locked}
	eligible_names = {
		roll.get("name")
		for group in availability.get("groups") or []
		for roll in group.get("eligible_rolls") or []
	}
	job_names = {row.get("source_production_job") for row in locked if row.get("source_production_job")}
	job_companies = {
		row.name: row.company
		for row in frappe.get_all(
			"SmartEdge Production Job",
			filters={"name": ["in", list(job_names)]} if job_names else {"name": ""},
			fields=["name", "company"],
		)
	}
	for product_row, rolls in assignments.items():
		for roll in rolls:
			name = roll.get("name")
			current = by_name.get(name)
			if (
				not current
				or name not in eligible_names
				or current.reserved_for_plan_entry
				or current.qc_status != "Passed"
				or current.process_status != "Available for Packing"
				or current.packing_status != "Available"
				or not current.current_roll_group
				or flt(current.current_meter_quantity) != flt(roll.get("meter"))
				or (doc.get("source_warehouse") and (current.current_warehouse or current.source_warehouse) != doc.source_warehouse)
				or (doc.get("company") and job_companies.get(current.source_production_job) != doc.company)
			):
				frappe.throw(
					_("Base Roll {0} is no longer eligible for this multi-product release. Refresh availability and try again.").format(name or _("unknown"))
				)
	return by_name


def _build_multi_product_child(parent, product, product_preview, rolls):
	child = frappe.new_doc("Final EB BOM Generator")
	for fieldname in (
		"company", "base_colour_item", "source_warehouse", "stock_posting_mode",
		"priority", "printing_type", "printing_route", "extrusion_type",
		"slitting_requirement", "custom_product_type_design_category",
	):
		if child.meta.has_field(fieldname):
			child.set(fieldname, parent.get(fieldname))
	config = get_finished_item_configuration(product["finished_item"])
	for fieldname in ("finished_item", "finished_item_name", "custom_size", "thickness_mm", "width_mm", "weight_factor", "stock_uom"):
		if child.meta.has_field(fieldname):
			child.set(fieldname, config.get(fieldname) if fieldname != "finished_item" else product["finished_item"])
	child.base_roll_production_method = EXISTING_BASE_ROLL_METHOD
	child.production_quantity = flt(product.get("selected_meters"))
	child.required_production_quantity = flt(product.get("selected_meters"))
	child.total_eb_weight_kg = flt(product.get("input_weight_kg"))
	child.operation_preview_customized = 1
	child.multi_product_parent = parent.name
	child.multi_product_product_row = product.get("product_row")
	child.status = "Ready for Planning"
	# Physical WIP mode is immutable after activity begins. Insert the child in
	# Draft so the new-document guard does not mistake its target planning state
	# for historical activity, then persist the planning state after it has a
	# database identity.
	child.production_status = "Draft"
	child.base_roll_selection = frappe.as_json({
		"version": 2,
		"method": EXISTING_BASE_ROLL_METHOD,
		"groups": [
			{
				"roll_length": length,
				"selected_roll_count": sum(1 for roll in rolls if flt(roll.get("meter")) == length),
				"selected_meters": sum(flt(roll.get("meter")) for roll in rolls if flt(roll.get("meter")) == length) * 1,
			}
			for length in sorted({flt(roll.get("meter")) for roll in rolls})
		],
		"total_selected_rolls": len(rolls),
		"total_selected_meters": sum(flt(roll.get("meter")) for roll in rolls),
		"assigned_rolls": [{**roll, "product_row": product.get("product_row")} for roll in rolls],
	})
	for operation in product_preview.get("operations") or []:
		child.append("operation_preview", operation_preview_row_payload(operation, len(child.operation_preview) + 1))
	child.insert(ignore_permissions=True)
	child.production_status = "Ready for Planning"
	child.save(ignore_permissions=True)
	return child


def _reserve_multi_product_rolls(assignments, entry_by_product):
	for product_row, rolls in assignments.items():
		entry_name = entry_by_product[product_row]
		for roll in rolls:
			frappe.db.set_value("SmartEdge Roll", roll["name"], "reserved_for_plan_entry", entry_name, update_modified=False)


def _send_multi_product_to_planning(doc):
	if not frappe.conf.get("smartedge_enable_multi_product_release"):
		frappe.throw(
			_("Multi-product Base Roll release is implemented but remains disabled until isolated transactional verification is approved."),
			title=_("Multi-Product Release Safeguard"),
		)
	lock_generator_for_planning(doc.name)
	doc.reload()
	children = _multi_product_release_children(doc.name)
	if children:
		if all(row.get("release_status") == "Released" for row in doc.get("multi_product_items") or []) and all(row.production_status != "Cancelled" for row in children):
			return {"status": doc.status, "already_sent": True, "generated_productions": [row.name for row in children]}
		frappe.throw(_("A partial multi-product release already exists. Reconcile it before retrying."))
	preview = calculate_multi_product_preview(doc.as_dict())
	if not preview.get("readiness", {}).get("ready"):
		frappe.throw(_("Multi-product release is not ready: {0}").format("; ".join(str(row.get("message")) for row in preview.get("readiness", {}).get("issues") or [])))
	validate_multi_product_configuration(doc)
	validate_multi_product_base_roll_selection(doc)
	from smart_edge_custom.manufacturing.grouped_roll import get_base_roll_stock_availability
	availability = get_base_roll_stock_availability(
		base_colour_item=doc.get("base_colour_item"),
		selected_finished_items=[row.get("finished_item") for row in doc.get("multi_product_items") or []],
		company=doc.get("company"), source_warehouse=doc.get("source_warehouse"),
	)
	selection = _parse_base_roll_selection(doc)
	assignments = _assign_multi_product_rolls(selection, availability)
	_lock_multi_product_rolls(assignments, doc, availability)
	preview_by_row = {str(row.get("product_row")): row for row in preview.get("product_previews") or []}
	products_by_row = {str(row.get("product_row")): row for row in selection.get("products") or []}
	generated = []
	generated_by_row = {}
	entries_by_product = {}
	for product_row in sorted(assignments):
		product = products_by_row[product_row]
		child = _build_multi_product_child(doc, product, preview_by_row[product_row], assignments[product_row])
		entries = create_planning_entries(child)
		if not entries:
			frappe.throw(_("No planning operations were generated for Finished Product {0}.").format(product["finished_item"]))
		entries_by_product[product_row] = entries[0]
		generated.append(child.name)
		generated_by_row[product_row] = child.name
	for row in doc.get("multi_product_items") or []:
		row_key = str(row.get("name") or row.get("finished_item"))
		if row_key in entries_by_product:
			row.linked_production = generated_by_row[row_key]
			row.release_status = "Released"
			row.release_plan_entries = frappe.as_json([entries_by_product[row_key]])
	doc.production_status = "Planned"
	doc.status = "Planned"
	doc.save(ignore_permissions=True)
	# Persist the parent release map before setting roll reservations.  The
	# parent validation intentionally checks the still-unreserved availability;
	# the entire request remains one transaction so a reservation failure rolls
	# this parent and all generated children back together.
	_reserve_multi_product_rolls(assignments, entries_by_product)
	return {"status": doc.status, "already_sent": False, "generated_productions": generated}


def send_generator_to_planning(doc):
	if uses_multiple_base_roll_stock(doc):
		return _send_multi_product_to_planning(doc)
	lock_generator_for_planning(doc.name)
	doc.reload()
	if uses_existing_base_roll_stock(doc):
		# The browser normally persists this during preview, but enforce the
		# invariant server-side as well so a stale form cannot send zero quantity.
		validate_existing_base_roll_selection(doc)
		set_doc_value(doc, "production_quantity", get_selected_base_roll_meters(doc))
	validate_production_quantity_requirement(doc)
	existing_entries = get_existing_final_planning_entries(doc.name)
	if existing_entries:
		frappe.msgprint(ALREADY_SENT_TO_PLANNING_MESSAGE, alert=True, indicator="blue")
		return {
			"status": doc.status,
			"entries": [row.name for row in existing_entries],
			"already_sent": True,
			"message": ALREADY_SENT_TO_PLANNING_MESSAGE,
		}

	validate_existing_base_roll_selection(doc)
	validate_existing_base_roll_release_scope(doc)
	preview = validate_ready_for_planning(doc)
	doc.production_status = "Ready for Planning"
	doc.save()
	entries = create_planning_entries(doc)
	if uses_existing_base_roll_stock(doc):
		from smart_edge_custom.manufacturing.grouped_roll import reserve_existing_base_rolls
		first_entry = entries[0] if entries else None
		if not first_entry:
			frappe.throw(_("The selected existing Base Rolls require at least one operation to be planned."))
		selection = frappe.parse_json(doc.get("base_roll_selection") or "{}")
		reserve_existing_base_rolls(first_entry, selection)
	from smart_edge_custom.manufacturing.planning import update_generator_planning_status
	update_generator_planning_status(doc.name)
	return {"status": doc.status, "entries": entries, "already_sent": False, **preview}


def lock_generator_for_planning(production):
	"""Serialize planning release attempts for one production definition."""
	frappe.db.sql("select name from `tabFinal EB BOM Generator` where name=%s for update", (production,))


def get_existing_final_planning_entries(production):
	"""Use a current locking read so a waiter sees the preceding request's inserts."""
	return frappe.db.sql(
		"""
		select name, status
		from `tabSmartEdge Production Plan Entry`
		where final_eb_bom_generator=%s and plan_type='Final EB'
		order by creation asc, name asc
		for update
		""",
		(production,),
		as_dict=True,
	)


def create_planning_entries(doc):
	if not frappe.has_permission("SmartEdge Production Plan Entry", "create"):
		frappe.throw(_("Not permitted to create SmartEdge Production Plan Entry."), frappe.PermissionError)

	entries = []
	for operation in doc.get("operation_preview") or []:
		existing = frappe.db.get_value(
			"SmartEdge Production Plan Entry",
			{
				"final_eb_bom_generator": doc.name,
				"operation_row": operation.name,
				"status": ["!=", "Cancelled"],
			},
			"name",
		)
		if not existing:
			existing = frappe.db.get_value(
				"SmartEdge Production Plan Entry",
				{
					"final_eb_bom_generator": doc.name,
					"plan_type": "Final EB",
					"operation": operation.operation,
					"sequence": operation.sequence,
					"status": ["!=", "Cancelled"],
				},
				"name",
			)
		if existing:
			frappe.db.set_value(
				"SmartEdge Production Plan Entry",
				existing,
				"operation_row",
				operation.name,
				update_modified=False,
			)
			entries.append(existing)
			continue

		entry = frappe.new_doc("SmartEdge Production Plan Entry")
		entry.final_eb_bom_generator = doc.name
		if entry.meta.has_field("base_roll_selection"):
			entry.base_roll_selection = doc.get("base_roll_selection")
		entry.plan_type = "Final EB"
		entry.bom_no = doc.get("finished_bom")
		entry.operation_row = operation.name
		entry.operation = operation.operation
		from smart_edge_custom.manufacturing.barcode import get_operation_barcode_receiving_snapshot
		# New releases always snapshot the Operation Master value. There is
		# intentionally no Generator-level or site-level fallback here.
		barcode_snapshot = get_operation_barcode_receiving_snapshot(operation.operation)
		entry.barcode_receiving_enabled = barcode_snapshot["barcode_receiving_enabled"]
		entry.barcode_receiving_config_source = barcode_snapshot["barcode_receiving_config_source"]
		entry.barcode_receiving_config_version = barcode_snapshot["barcode_receiving_config_version"]
		entry.workstation = operation.workstation
		entry.planning_category = operation.planning_category or "Other"
		entry.stock_movement_type = operation.get("stock_movement_type") or "Non-Stock Operation"
		entry.physical_processing_mode = operation.get("physical_processing_mode") or "New Operation Batch Transformation"
		entry.wip_warehouse = operation.get("wip_warehouse")
		entry.sequence = operation.sequence
		entry.production_quantity = doc.production_quantity
		entry.planned_meter = doc.production_quantity
		entry.planned_kg = doc.total_eb_weight_kg
		entry.status = "Pending"
		entry.priority = doc.get("priority") or "Normal"
		entry.insert(ignore_permissions=True)
		entries.append(entry.name)

	return entries


def validate_existing_base_roll_selection(doc):
	"""Validate the saved, informational Base Roll choice before release.

	The browser validates the same values for immediate feedback, but planning
	release must also validate the persisted selection because a client request
	can be replayed or edited outside the form.  This check is deliberately
	read-only: it does not reserve, allocate, consume, or otherwise mutate rolls.
	"""
	if not uses_existing_base_roll_stock(doc):
		return

	try:
		selection = frappe.parse_json(doc.get("base_roll_selection") or "{}")
	except (TypeError, ValueError):
		frappe.throw(_("Base Roll selection is invalid. Refresh the stock availability and try again."))

	rows = selection.get("groups") or []
	if not rows:
		frappe.throw(_("Select at least one compatible Base Roll before using existing stock."))
	assigned_rolls = selection.get("assigned_rolls") or []
	if assigned_rolls:
		# Multi-product children carry the authoritative physical assignment.
		# Re-running the single-product size lookup here would reject valid shared
		# pools when the child Finished Product has a different Size. Validate the
		# locked physical rolls directly instead of re-filtering by that size.
		names = [str(row.get("name")) for row in assigned_rolls if row.get("name")]
		if len(names) != len(set(names)):
			frappe.throw(_("Base Roll selection contains duplicate physical Rolls."))
		locked_rolls = frappe.get_all(
			"SmartEdge Roll",
			filters={"name": ["in", names]},
			fields=["name", "current_meter_quantity", "qc_status", "process_status", "packing_status", "current_roll_group", "reserved_for_plan_entry", "current_warehouse", "source_warehouse"],
		)
		by_name = {row.name: row for row in locked_rolls}
		if len(by_name) != len(names):
			frappe.throw(_("One or more selected Base Rolls no longer exist."))
		for selected in assigned_rolls:
			roll = by_name[selected["name"]]
			if (
				roll.reserved_for_plan_entry
				or roll.qc_status != "Passed"
				or roll.process_status != "Available for Packing"
				or roll.packing_status != "Available"
				or not roll.current_roll_group
				or flt(roll.current_meter_quantity) != flt(selected.get("meter"))
				or (doc.get("source_warehouse") and (roll.current_warehouse or roll.source_warehouse) != doc.source_warehouse)
			):
				frappe.throw(_("Base Roll {0} is no longer available for this release.").format(selected["name"]))
		selection["groups"] = [
			{
				"roll_length": flt(row.get("roll_length")),
				"selected_roll_count": sum(1 for selected in assigned_rolls if flt(selected.get("meter")) == flt(row.get("roll_length"))),
				"selected_meters": sum(flt(selected.get("meter")) for selected in assigned_rolls if flt(selected.get("meter")) == flt(row.get("roll_length"))),
			}
			for row in rows
		]
		selection["total_selected_rolls"] = len(assigned_rolls)
		selection["total_selected_meters"] = sum(flt(row.get("meter")) for row in assigned_rolls)
		doc.set("base_roll_selection", frappe.as_json(selection))
		return selection["total_selected_meters"]

	from smart_edge_custom.manufacturing.grouped_roll import get_base_roll_stock_availability

	availability = get_base_roll_stock_availability(
		custom_size=doc.get("custom_size"),
		base_colour_item=doc.get("base_colour_item"),
	)
	available_groups = {flt(row.get("roll_size_meter")): row for row in availability.get("groups") or []}
	legacy_group_lengths = {
		source["name"]: flt(group.get("roll_size_meter"))
		for group in availability.get("groups") or []
		for source in group.get("source_groups") or []
	}
	normalized_rows = []
	seen_lengths = set()
	for row in rows:
		roll_length = flt(row.get("roll_length")) or legacy_group_lengths.get(row.get("roll_group"), 0)
		count = row.get("selected_roll_count")
		try:
			count = int(count)
		except (TypeError, ValueError):
			count = -1
		group = available_groups.get(roll_length)
		selected_meters = flt(row.get("selected_meters"))
		if (
			roll_length in seen_lengths
			or not group
			or count < 0
			or count > cint(group.get("available_roll_count"))
			or abs(selected_meters - (count * flt(group.get("roll_size_meter")))) > 0.000001
			or abs(roll_length - flt(group.get("roll_size_meter"))) > 0.000001
		):
			frappe.throw(
				_("Base Roll selection for length {0} is no longer available. Refresh the stock check and try again.").format(
					roll_length or _("an unknown length")
				)
			)
		seen_lengths.add(roll_length)
		normalized_rows.append({
			"roll_length": roll_length,
			"selected_roll_count": count,
			"selected_meters": count * roll_length,
		})

	selection["groups"] = normalized_rows
	selection["total_selected_rolls"] = sum(row["selected_roll_count"] for row in normalized_rows)
	selection["total_selected_meters"] = sum(row["selected_meters"] for row in normalized_rows)
	doc.set("base_roll_selection", frappe.as_json(selection))

	selected_meters = get_selected_base_roll_meters(doc)
	if selected_meters <= 0:
		frappe.throw(_("Selected Base Roll production meters must be greater than zero."))


def validate_existing_base_roll_release_scope(doc):
	"""Do not release an under-covered Sales Order as fully existing stock."""
	if not uses_existing_base_roll_stock(doc):
		return
	required = flt(doc.get("required_production_quantity"))
	if not required:
		return
	selected = get_selected_base_roll_meters(doc)
	if selected + PRODUCTION_QUANTITY_TOLERANCE < required:
		frappe.throw(
			_(
				"Selected Base Roll quantity ({0}) is below the required production quantity ({1}). "
				"Plan the remaining quantity as fresh production before sending this record to planning."
			).format(flt(selected, 3), flt(required, 3))
		)


@frappe.whitelist()
def get_finished_item_details(finished_item):
	return get_finished_item_configuration(finished_item)


@frappe.whitelist()
def preview_generator(doc):
	if isinstance(doc, str):
		doc = frappe.parse_json(doc)
	return calculate_bom_preview(doc or {})


@frappe.whitelist()
def send_to_planning(name):
	doc = frappe.get_doc("Final EB BOM Generator", name)
	return send_generator_to_planning(doc)
