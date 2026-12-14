"""Deterministic SmartEdge business barcodes and printable Code 128 labels."""

import base64
import hashlib
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils import cint

UOM_ALIASES = {"meter": "M", "meters": "M", "metre": "M", "metres": "M", "m": "M", "kilogram": "KG", "kilograms": "KG", "kg": "KG", "gram": "G", "grams": "G", "g": "G"}
OPERATION_BARCODE_RECEIVING_CONFIG_VERSION = 2
OPERATION_BARCODE_RECEIVING_CONFIG_SOURCE = "Operation Master Snapshot"
LEGACY_BARCODE_RECEIVING_CONFIG_SOURCE = "Legacy Production"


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


def _barcode_token(value, *, allow_hyphen=False):
	if not str(value or "").strip():
		frappe.throw(_("Barcode identity component is required."))
	safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~"
	if allow_hyphen:
		safe += "-"
	token = quote(str(value).strip(), safe=safe)
	return token if allow_hyphen else token.replace("-", "%2D")


def make_production_business_barcode(item_code, quantity, uom, production_reference, precision=None):
	"""Build the canonical production-output barcode.

	Production output identities deliberately use the ERPNext Item Code rather
	than the human Item Name.  Meter quantities use the compact ``2000M`` token
	required by the printed labels; other UOMs retain the generic canonical
	quantity/UOM semantics.
	"""
	if not str(production_reference or "").strip():
		frappe.throw(_("Production reference is required for barcode generation."))
	item = str(item_code or "").strip()
	if not item:
		frappe.throw(_("Item Code is required for barcode generation."))
	quantity_text = canonical_quantity(quantity, precision=0 if canonical_uom(uom) == "M" else precision)
	return "-".join((item, f"{quantity_text}{canonical_uom(uom)}", str(production_reference).strip()))


def make_legacy_grouped_roll_business_barcode(item_name, roll_size_meter, final_eb_bom_generator, item_code=None):
	"""Reproduce the prior grouped Roll value for compatibility lookup only."""
	size = canonical_quantity(roll_size_meter, precision=0)
	item = _barcode_token(item_name)
	if item_code and str(item_code).strip() != str(item_name).strip():
		item = f"{item}~I{_barcode_token(item_code)}"
	return "-".join((item, f"{size}M", _barcode_token(final_eb_bom_generator, allow_hyphen=True)))


def make_grouped_roll_business_barcode(item_code, roll_size_meter, final_eb_bom_generator, item_name=None):
	"""Build the canonical barcode for a physical Roll and its Roll Group."""
	return make_production_business_barcode(item_code, roll_size_meter, "Meter", final_eb_bom_generator, precision=0)


def make_production_lot_business_barcode(
	item_code, quantity, uom, production_reference, operation=None, operation_output_identity=None
):
	"""Build a meter Lot barcode with a compact, operation-specific identity.

	Lots from different operations can share item, quantity and production
	context.  The operation token is human-readable and the digest is derived
	from the immutable output identity, so repeated operation names remain
	distinguishable without changing Roll or Roll Group barcodes.
	"""
	base = make_production_business_barcode(item_code, quantity, uom, production_reference, precision=0)
	operation_token = re.sub(r"[^A-Za-z0-9]", "", str(operation or "OUTPUT").upper())[:10] or "OUTPUT"
	identity = str(operation_output_identity or operation or "OUTPUT")
	digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:8].upper()
	return f"{base}-{operation_token}-{digest}"


def legacy_business_barcodes_for_document(doc):
	"""Return prior stored values that remain valid aliases for lookup.

	The aliases are derived from immutable source fields at lookup time.  They
	are not stored or used to authorize a receipt, and therefore preserve old
	labels without adding a history table or changing receipt evidence.
	"""
	aliases = set()
	doctype = doc.get("doctype") if hasattr(doc, "get") else getattr(doc, "doctype", None)
	if doctype == "SmartEdge Roll":
		job_name = doc.get("source_production_job")
		generator = frappe.db.get_value("SmartEdge Production Job", job_name, "final_eb_bom_generator") if job_name else None
		item_name = None
		if generator:
			item_name = frappe.db.get_value("Final EB BOM Generator", generator, "finished_item_name")
		item_name = item_name or frappe.db.get_value("Item", doc.get("finished_item"), "item_name") or doc.get("finished_item")
		if generator and item_name and doc.get("current_meter_quantity"):
			aliases.add(make_legacy_grouped_roll_business_barcode(
				item_name, doc.current_meter_quantity, generator, item_code=doc.get("finished_item")
			))
	elif doctype == "SmartEdge Production Lot":
		if doc.get("finished_item") and doc.get("produced_quantity") and doc.get("quantity_uom"):
			aliases.add(make_business_barcode(
				doc.finished_item, doc.produced_quantity, doc.quantity_uom, precision=6
			))
	return aliases


def assign_output_identity(doc, *, item_code, quantity, uom, operation_output_identity=None, precision=None,
	grouped_item_name=None, grouped_final_eb_bom_generator=None, grouped_roll_size_meter=None,
	production_reference=None):
	production_reference = production_reference or grouped_final_eb_bom_generator
	if production_reference and canonical_uom(uom) == "M":
		doc.business_barcode = make_production_business_barcode(
			item_code, grouped_roll_size_meter if grouped_roll_size_meter is not None else quantity,
			uom, production_reference, precision=precision,
		)
	else:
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
	"""Return the current Business Barcode label context.

	Physical and operation-output identities remain stored and used internally;
	they are deliberately not part of the presentation context.
	"""
	if doctype not in {"SmartEdge Roll", "SmartEdge Production Lot"}:
		frappe.throw(_("Barcode display is supported only for SmartEdge output records."))
	frappe.has_permission(doctype, "read", throw=True)
	doc = frappe.get_doc(doctype, name)
	if not doc.get("business_barcode"):
		frappe.throw(_("{0} has no Business Barcode yet.").format(name))
	item = frappe.db.get_value(
		"Item",
		doc.get("finished_item"),
		["item_name", "custom_size", "custom_type_short_code", "custom_color", "stock_uom"],
		as_dict=True,
	) or frappe._dict()
	quantity = doc.get("current_meter_quantity") if doctype == "SmartEdge Roll" else doc.get("produced_quantity")
	uom = "Meter" if doctype == "SmartEdge Roll" else doc.get("quantity_uom") or item.get("stock_uom")
	job_name = doc.get("source_production_job") if doctype == "SmartEdge Roll" else doc.get("production_job")
	company = frappe.db.get_value("SmartEdge Production Job", job_name, "company") if job_name else None
	company_name = frappe.db.get_value("Company", company, "company_name") if company else None
	return {
		"doctype": doctype,
		"name": doc.name,
		"item_code": doc.get("finished_item"),
		"item_name": item.get("item_name") or doc.get("finished_item_name") or doc.get("finished_item"),
		"company_name": company_name or company or "",
		"size": item.get("custom_size") or "",
		"type": item.get("custom_type_short_code") or "",
		"color": item.get("custom_color") or "",
		"roll_length": quantity,
		"uom": uom,
		"business_barcode": doc.business_barcode,
		"business_svg": get_barcode_svg_data_uri(doc.business_barcode),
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


def operation_master_barcode_receiving_enabled(operation):
	"""Read the explicit Operation Master default without affecting legacy paths."""
	if not operation or not frappe.get_meta("Operation", cached=True).has_field("custom_enable_barcode_receiving"):
		return False
	return bool(cint(frappe.db.get_value("Operation", operation, "custom_enable_barcode_receiving")))


def get_operation_barcode_receiving_snapshot(operation):
	"""Return the release-time snapshot for one Operation Master record."""
	return {
		"barcode_receiving_enabled": operation_master_barcode_receiving_enabled(operation),
		"barcode_receiving_config_source": OPERATION_BARCODE_RECEIVING_CONFIG_SOURCE,
		"barcode_receiving_config_version": OPERATION_BARCODE_RECEIVING_CONFIG_VERSION,
	}


def get_operation_barcode_receiving_config(entry):
	"""Resolve an execution entry without changing historical production behavior.

	Newly released entries carry an explicit version/source marker, so a stored
	unchecked value remains disabled. Older entries have version zero and fall back
	to their immutable production-level setting. Invalid v2 snapshots fail closed
	and are reported explicitly; they never fall back to the legacy setting.
	"""
	if not entry:
		return {
			"barcode_receiving_enabled": False,
			"barcode_receiving_config_source": LEGACY_BARCODE_RECEIVING_CONFIG_SOURCE,
			"barcode_receiving_config_version": 0,
		}

	version = cint(entry.get("barcode_receiving_config_version"))
	if version >= OPERATION_BARCODE_RECEIVING_CONFIG_VERSION:
		source = entry.get("barcode_receiving_config_source")
		value = entry.get("barcode_receiving_enabled")
		if source != OPERATION_BARCODE_RECEIVING_CONFIG_SOURCE:
			return {
				"barcode_receiving_enabled": False,
				"barcode_receiving_config_source": source or "Invalid Snapshot",
				"barcode_receiving_config_version": version,
				"configuration_invalid": True,
				"configuration_error": _(
					"Invalid barcode receiving configuration snapshot for {0}."
				).format(entry.get("name") or _("this operation")),
			}
		if value in (None, ""):
			return {
				"barcode_receiving_enabled": False,
				"barcode_receiving_config_source": OPERATION_BARCODE_RECEIVING_CONFIG_SOURCE,
				"barcode_receiving_config_version": version,
				"configuration_invalid": True,
				"configuration_error": _(
					"Incomplete barcode receiving configuration snapshot for {0}."
				).format(entry.get("name") or _("this operation")),
			}
		if isinstance(value, str):
			value = value.strip().lower()
			if value in {"1", "true", "yes", "on"}:
				enabled = True
			elif value in {"0", "false", "no", "off"}:
				enabled = False
			else:
				return {
					"barcode_receiving_enabled": False,
					"barcode_receiving_config_source": OPERATION_BARCODE_RECEIVING_CONFIG_SOURCE,
					"barcode_receiving_config_version": version,
					"configuration_invalid": True,
					"configuration_error": _(
						"Invalid barcode receiving value in the configuration snapshot for {0}."
					).format(entry.get("name") or _("this operation")),
				}
		else:
			enabled = bool(value)
		return {
			"barcode_receiving_enabled": enabled,
			"barcode_receiving_config_source": OPERATION_BARCODE_RECEIVING_CONFIG_SOURCE,
			"barcode_receiving_config_version": version,
		}

	return {
		"barcode_receiving_enabled": production_barcode_receiving_enabled(entry.get("final_eb_bom_generator")),
		"barcode_receiving_config_source": LEGACY_BARCODE_RECEIVING_CONFIG_SOURCE,
		"barcode_receiving_config_version": 0,
	}


def barcode_receiving_enabled_for_entry(entry):
	"""Resolve the immutable release snapshot or the historical legacy setting."""
	config = get_operation_barcode_receiving_config(entry)
	if config.get("configuration_invalid"):
		frappe.throw(config["configuration_error"])
	return bool(config["barcode_receiving_enabled"])
