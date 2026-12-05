import json

import frappe
from frappe import _
from frappe.utils import cint, flt

from smart_edge_custom.manufacturing.batch_manufacturing import get_active_batch_bom
from smart_edge_custom.manufacturing.fifo_batch_selection import (
	InsufficientBatchStockError,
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
	"Material Planning Pending",
	"Material Planning Completed",
	"Material Production Pending",
	"Material Ready",
	"Production Planning Pending",
	"Partially Planned",
	"Fully Planned",
	"In Production",
	"Completed",
)
LEGACY_TO_VISIBLE_STATUS = {
	"Draft": "Material Planning Pending",
	"Material Configuration Pending": "Material Planning Pending",
	"Material Production In Progress": "Material Production Pending",
	"Material Production Planned": "Material Production Pending",
	"Ready to Send to Planning": "Material Planning Completed",
	"Sent to Planning": "Production Planning Pending",
	"Materials Produced": "Material Ready",
	"Production Completed": "Completed",
	"Ready for Planning": "Production Planning Pending",
	"Partially Planned": "Partially Planned",
	"Planned": "Fully Planned",
	"In Production": "In Production",
	"Completed": "Completed",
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
		"custom_size": size_value,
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
		try:
			allocations[table_field] = get_fifo_batch_allocations(
				material.get("item_code"),
				doc.get("source_warehouse"),
				batch_count,
				batch_weight,
				label,
			)
		except InsufficientBatchStockError:
			allocations[table_field] = []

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

	# Existing releases retain their saved operation snapshot and row identities.
	if doc.get("name") and doc.get("operation_preview") and frappe.db.exists(
		"SmartEdge Production Plan Entry",
		{"final_eb_bom_generator": doc.get("name"), "plan_type": "Final EB", "status": ["!=", "Cancelled"]},
	):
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
					"operation": operation_name,
					"planning_category": planning_category or "Other",
					"mandatory": route_operation.mandatory,
					"stock_movement_type": stock_movement_type,
					"physical_processing_mode": physical_processing_mode,
					"wip_warehouse": wip_warehouse,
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
				"is_qc": 1 if planning_category == "QC" else 0,
				"is_printing": 1 if planning_category == "Printing" else 0,
				"is_slitting": 1 if planning_category == "Slitting" else 0,
				"is_extrusion": 1 if planning_category == "Extrusion" else 0,
			}
		)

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
	difference = flt(weight["weight_per_meter_kg"]) - component_weight_per_meter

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
	if doc.get("status") in GENERATOR_LIFECYCLE_STATUSES:
		return doc.get("status")
	return "Draft"


def get_bom_generator_status(production):
	"""Calculate the visible nine-state status from persisted planning records."""
	doc = frappe.get_doc("Final EB BOM Generator", production) if isinstance(production, str) else production
	if doc.get("docstatus") == 2 or get_generator_lifecycle_status(doc) == "Cancelled":
		return doc.get("status") if doc.get("status") in GENERATOR_VISIBLE_STATUSES else "Material Planning Pending"
	configured = bool(doc.get("compound_item") and doc.get("base_colour_item")
		and cint(doc.get("compound_consumption_batches")) > 0
		and cint(doc.get("shade_consumption_batches")) > 0)
	if not configured:
		return "Material Planning Pending"
	try:
		from smart_edge_custom.manufacturing.material_production import build_material_planning_context
		context = build_material_planning_context(doc, include_planning_details=False)
	except Exception:
		context = None
	if context:
		if context.get("overall_status") == "Waiting for Raw Material":
			return "Material Production Pending"
		if context.get("workflow_status") in {"Material Configuration Pending", "Material Production In Progress", "Material Production Planned"}:
			return "Material Production Pending"
	try:
		from smart_edge_custom.manufacturing.planning import get_completed_parent_status, get_mandatory_route_operation_rows, get_route_plan_entries
		rows = get_mandatory_route_operation_rows(doc.name)
	except Exception:
		rows = []
	if not rows:
		if context and context.get("workflow_status") in {"Materials Produced", "Stock Available"}:
			return "Material Ready"
		return "Material Planning Completed" if context and context.get("overall_status") == "Ready to Plan" else "Material Ready"
	if get_completed_parent_status(doc.name) == "Completed":
		return "Completed"
	entries = []
	for row in rows:
		entries.extend(get_route_plan_entries(doc.name, row.name) or [])
	if not entries:
		return "Production Planning Pending"
	statuses = {entry.get("status") for entry in entries}
	jobs = frappe.get_all("SmartEdge Production Job", filters={"plan_entry": ["in", [entry.name for entry in entries]], "status": ["!=", "Cancelled"]}, fields=["status"], limit_page_length=500)
	job_statuses = {job.status for job in jobs}
	if "In Progress" in statuses or "In Progress" in job_statuses or "Paused" in job_statuses:
		return "In Production"
	if "Completed" in job_statuses or "Completed" in statuses:
		return "In Production"
	if statuses == {"Planned"}:
		return "Fully Planned"
	return "Partially Planned"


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
	for row in preview.get("operations") or []:
		doc.append("operation_preview", row)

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
		"compound_item": _("Compound Item"),
		"base_colour_item": _("Base Colour Item"),
		"extrusion_type": _("Extrusion Type"),
	}
	for fieldname, label in required.items():
		if not doc.get(fieldname):
			frappe.throw(_("{0} is required.").format(label))

	for fieldname, label in (
		("production_quantity", _("Production Quantity")),
	):
		if flt(doc.get(fieldname)) < 0:
			frappe.throw(_("{0} cannot be negative.").format(label))
	for fieldname, label in (
		("compound_consumption_batches", _("Compound Consumption in Batches")),
		("shade_consumption_batches", _("Shade Consumption in Batches")),
	):
		validate_batch_count(doc.get(fieldname), label)

	if doc.get("printing_type") != "Solid" and not doc.get("printing_route"):
		frappe.throw(_("Printing Route must be selected for printed products."))

	if not preview.get("selected_route"):
		frappe.throw(preview.get("warnings") or _("No manufacturing route configured for this combination."))

	if abs(flt(doc.material_weight_difference_kg_per_meter)) > MATERIAL_TOLERANCE and not doc.allow_weight_mismatch:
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


def send_generator_to_planning(doc):
	lock_generator_for_planning(doc.name)
	doc.reload()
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

	preview = validate_ready_for_planning(doc)
	doc.production_status = "Ready for Planning"
	doc.save()
	entries = create_planning_entries(doc)
	from smart_edge_custom.manufacturing.material_production import refresh_material_readiness
	refresh_material_readiness(doc.name)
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
		entry.plan_type = "Final EB"
		entry.bom_no = doc.get("finished_bom")
		entry.operation_row = operation.name
		entry.operation = operation.operation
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
