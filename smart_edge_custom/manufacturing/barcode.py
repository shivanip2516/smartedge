"""Deterministic SmartEdge business barcodes and printable Code 128 labels."""

import base64
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import frappe
from frappe import _

UOM_ALIASES = {"meter": "M", "meters": "M", "metre": "M", "metres": "M", "m": "M", "kilogram": "KG", "kilograms": "KG", "kg": "KG", "gram": "G", "grams": "G", "g": "G"}


def canonical_uom(uom):
	value = str(uom or "").strip()
	if not value:
		frappe.throw(_("UOM is required for barcode generation."))
	return UOM_ALIASES.get(value.lower(), value.upper())


def canonical_quantity(quantity, precision=None):
	try:
		value = Decimal(str(quantity).replace(",", "").strip())
	except (InvalidOperation, TypeError, ValueError):
		frappe.throw(_("Barcode quantity must be a valid number."))
	if not value.is_finite() or value <= 0:
		frappe.throw(_("Barcode quantity must be greater than zero."))
	if precision is not None:
		quantum = Decimal(1).scaleb(-int(precision))
		normalized = value.quantize(quantum)
		if normalized != value:
			frappe.throw(_("Barcode quantity exceeds the configured precision."))
		value = normalized
	text = format(value, "f")
	if "." in text:
		text = text.rstrip("0").rstrip(".")
	return text or "0"


def make_business_barcode(item_code, quantity, uom, precision=None):
	if not str(item_code or "").strip():
		frappe.throw(_("Item Code is required for barcode generation."))
	def token(value):
		return quote(str(value), safe="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~").replace("-", "%2D")
	return "-".join((token(str(item_code).strip()), token(canonical_quantity(quantity, precision)), token(canonical_uom(uom))))


def assign_output_identity(doc, *, item_code, quantity, uom, operation_output_identity=None, precision=None):
	doc.business_barcode = make_business_barcode(item_code, quantity, uom, precision=precision)
	meta = getattr(doc, "meta", None)
	if operation_output_identity and (not meta or meta.has_field("operation_output_identity")):
		doc.operation_output_identity = operation_output_identity
	return doc.business_barcode


def get_barcode_svg_data_uri(value):
	value = str(value or "").strip()
	if not value:
		return ""
	try:
		from barcode import get
		from barcode.writer import SVGWriter
		svg = get("code128", value, writer=SVGWriter()).render({"write_text": False}).decode("utf-8")
	except ImportError:
		frappe.throw(_("Code 128 barcode support is not installed. Install the python-barcode package."))
	return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


@frappe.whitelist()
def get_barcode_display_context(doctype, name):
	"""Return the immutable barcode identities for the standard output forms."""
	if doctype not in {"SmartEdge Roll", "SmartEdge Production Lot"}:
		frappe.throw(_("Barcode display is supported only for SmartEdge output records."))
	frappe.has_permission(doctype, "read", throw=True)
	doc = frappe.get_doc(doctype, name)
	physical = doc.get("physical_output_id") or doc.name
	operation_identity = doc.get("operation_output_identity")
	if not doc.get("business_barcode") or not operation_identity:
		frappe.throw(_("{0} has no complete barcode identity yet.").format(name))
	quantity = doc.get("current_meter_quantity") if doctype == "SmartEdge Roll" else doc.get("produced_quantity")
	uom = "Meter" if doctype == "SmartEdge Roll" else doc.get("quantity_uom")
	item_name = doc.get("finished_item_name") or frappe.db.get_value("Item", doc.get("finished_item"), "item_name") or doc.get("finished_item")
	return {
		"doctype": doctype,
		"name": doc.name,
		"item_code": doc.get("finished_item"),
		"item_name": item_name,
		"quantity": quantity,
		"uom": uom,
		"business_barcode": doc.business_barcode,
		"physical_output_id": physical,
		"operation_output_identity": operation_identity,
		"business_svg": get_barcode_svg_data_uri(doc.business_barcode),
		"physical_svg": get_barcode_svg_data_uri(physical),
		"operation_svg": get_barcode_svg_data_uri(operation_identity),
	}


@frappe.whitelist()
def get_barcode_print_url(doctype, name):
	"""Return the operation/output label URL without changing barcode identity."""
	from urllib.parse import urlencode
	formats = {
		"SmartEdge Roll": "SmartEdge Barcode Roll Label",
		"SmartEdge Production Lot": "SmartEdge Barcode Production Lot Label",
	}
	if doctype not in formats:
		frappe.throw(_("Unsupported barcode label type."))
	context = get_barcode_display_context(doctype, name)
	query = urlencode({"doctype": doctype, "name": name, "format": formats[doctype], "no_letterhead": 1, "trigger_print": 1})
	return {"url": f"{frappe.utils.get_url()}/printview?{query}", "context": context, "print_format": formats[doctype]}


def production_barcode_receiving_enabled(production):
	value = frappe.db.get_value("Final EB BOM Generator", production, "barcode_receiving_mode")
	return str(value or "Disabled").strip() == "Enabled"
