import re

import frappe
from frappe import _
from frappe.utils import flt

from erpnext.stock.doctype.item.item import get_uom_conv_factor

BASE_COLOUR_DOCTYPE = "Base Colour"
COLOUR_NAME_FIELD = "colour_name"
BASE_COLOUR_ITEM_GROUP = "Base Colour"


def validate_base_colour(doc, method=None):
	doc.weightage = validate_weightage(doc.get("weightage"))
	validate_base_colour_item(doc.get(COLOUR_NAME_FIELD))


def validate_weightage(weightage):
	if weightage in (None, ""):
		frappe.throw(_("Weightage must be an integer between 1 and 10."))

	if isinstance(weightage, bool):
		frappe.throw(_("Weightage must be an integer between 1 and 10."))

	if isinstance(weightage, str):
		weightage = weightage.strip()
		if not re.fullmatch(r"\d+", weightage):
			frappe.throw(_("Weightage must be an integer between 1 and 10."))

	if isinstance(weightage, float) and not weightage.is_integer():
		frappe.throw(_("Weightage must be an integer between 1 and 10."))

	try:
		weightage = int(weightage)
	except (TypeError, ValueError):
		frappe.throw(_("Weightage must be an integer between 1 and 10."))

	if weightage < 1 or weightage > 10:
		frappe.throw(_("Weightage must be an integer between 1 and 10."))

	return weightage


def validate_colour_name(colour_name):
	if not (colour_name or "").strip():
		frappe.throw(_("Base Colour Name is required."))

	colour_name = colour_name.strip()
	validate_base_colour_item(colour_name)
	return colour_name


def validate_base_colour_item(item_code):
	if not item_code:
		return

	item_group = frappe.db.get_value("Item", item_code, "item_group")
	if item_group != BASE_COLOUR_ITEM_GROUP:
		frappe.throw(_('Selected Base Colour Item must belong to Item Group "Base Colour".'))


def get_base_colour_item_details(item_code):
	if not item_code:
		frappe.throw(_("Base Colour Item is required."))

	item = frappe.db.get_value("Item", item_code, ["item_group", "stock_uom"], as_dict=True)
	if not item:
		frappe.throw(_("Base Colour Item {0} does not exist.").format(frappe.bold(item_code)))
	if item.item_group != BASE_COLOUR_ITEM_GROUP:
		frappe.throw(_('Selected Base Colour Item must belong to Item Group "Base Colour".'))
	if not item.stock_uom:
		frappe.throw(_("Base Colour Item {0} must have a Stock UOM.").format(frappe.bold(item_code)))
	return item


def get_conversion_factor(from_uom, to_uom):
	if not from_uom or not to_uom:
		frappe.throw(_("Both source and target UOM are required for Base Colour conversion."))

	factor = get_uom_conv_factor(from_uom, to_uom)
	if flt(factor) <= 0:
		frappe.throw(
			_("No UOM conversion is configured from {0} to {1}.").format(
				frappe.bold(from_uom), frappe.bold(to_uom)
			)
		)
	return factor


def get_active_base_colour_bom(item_code):
	get_base_colour_item_details(item_code)
	return frappe.db.get_value(
		"BOM",
		{"item": item_code, "docstatus": 1, "is_active": 1},
		"name",
		order_by="is_default desc, modified desc",
	)


@frappe.whitelist()
def get_base_colour_recipe(item_code):
	if not frappe.has_permission(BASE_COLOUR_DOCTYPE, "read"):
		frappe.throw(_("Not permitted to read Base Colour"), frappe.PermissionError)

	item = get_base_colour_item_details(item_code)
	bom_name = get_active_base_colour_bom(item_code)
	if not bom_name:
		return {"item_code": item_code, "stock_uom": item.stock_uom, "bom_no": None, "items": [], "total": 0}

	bom = frappe.get_doc("BOM", bom_name)
	return {
		"item_code": item_code,
		"stock_uom": item.stock_uom,
		"bom_no": bom.name,
		"output_qty": flt(bom.quantity),
		"total": flt(bom.quantity),
		"items": [
			{
				"item_code": row.item_code,
				"qty": flt(row.qty),
				"stock_qty": flt(row.stock_qty),
				"uom": row.uom,
				"conversion_factor": flt(row.conversion_factor),
			}
			for row in bom.items
		],
	}


@frappe.whitelist()
def get_base_colours(search=None, start=0, page_length=50):
	if not frappe.has_permission(BASE_COLOUR_DOCTYPE, "read"):
		frappe.throw(_("Not permitted to read Base Colour"), frappe.PermissionError)

	filters = {}
	if search:
		filters[COLOUR_NAME_FIELD] = ["like", f"%{search}%"]

	rows = frappe.get_list(
		BASE_COLOUR_DOCTYPE,
		filters=filters,
		fields=["name", COLOUR_NAME_FIELD, "weightage", "enabled"],
		order_by=f"weightage asc, {COLOUR_NAME_FIELD} asc",
		start=int(start or 0),
		page_length=int(page_length or 50),
	)

	for row in rows:
		recipe = get_base_colour_recipe(row.get(COLOUR_NAME_FIELD))
		row.update({"stock_uom": recipe["stock_uom"], "bom_no": recipe["bom_no"], "recipe_total": recipe["total"]})

	return rows


@frappe.whitelist()
def create_base_colour(colour_name, weightage):
	colour_name = validate_colour_name(colour_name)
	weightage = validate_weightage(weightage)

	doc = frappe.new_doc(BASE_COLOUR_DOCTYPE)
	doc.set(COLOUR_NAME_FIELD, colour_name)
	doc.weightage = weightage
	doc.insert()

	return doc.name


@frappe.whitelist()
def update_base_colour(name, colour_name, weightage):
	colour_name = validate_colour_name(colour_name)
	weightage = validate_weightage(weightage)

	doc = frappe.get_doc(BASE_COLOUR_DOCTYPE, name)
	doc.check_permission("write")

	if doc.meta.autoname == f"field:{COLOUR_NAME_FIELD}" and doc.name != colour_name:
		name = frappe.rename_doc(BASE_COLOUR_DOCTYPE, doc.name, colour_name)
		doc = frappe.get_doc(BASE_COLOUR_DOCTYPE, name)
		doc.check_permission("write")

	doc.set(COLOUR_NAME_FIELD, colour_name)
	doc.weightage = weightage
	doc.save()

	return doc.name


@frappe.whitelist()
def delete_base_colour(name):
	doc = frappe.get_doc(BASE_COLOUR_DOCTYPE, name)
	doc.check_permission("delete")
	frappe.delete_doc(BASE_COLOUR_DOCTYPE, name)
