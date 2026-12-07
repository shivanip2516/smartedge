"""Task timeline fields on Frappe's standard ToDo document."""

import frappe


TASK_DOCTYPE = "Task"
TODO_DOCTYPE = "ToDo"
ACTIVE_TODO_STATUS = "Open"

TODO_TASK_TIMELINE_FIELDS = (
	{
		"fieldname": "custom_task_type",
		"fieldtype": "Link",
		"label": "Task Type",
		"options": "Task Type",
		"insert_after": "reference_name",
	},
	{
		"fieldname": "custom_expected_start_date",
		"fieldtype": "Datetime",
		"label": "Expected Start Date & Time",
		"insert_after": "custom_task_type",
	},
	{
		"fieldname": "custom_expected_end_date",
		"fieldtype": "Datetime",
		"label": "Expected End Date & Time",
		"insert_after": "custom_expected_start_date",
	},
)

TASK_ASSIGNED_BY_FIELD = {
	"fieldname": "custom_assigned_by_name",
	"fieldtype": "Link",
	"label": "Assigned By",
	"options": "User",
	"default": "__user",
	"insert_after": "type",
	"read_only": 0,
	"reqd": 1,
	"in_list_view": 1,
	"in_standard_filter": 1,
	"width": "180px",
	"link_filters": '[["User", "enabled", "=", 1]]',
}

TASK_CUSTOMER_FIELD = {
	"fieldname": "custom_customer_name",
	"fieldtype": "Link",
	"label": "Customer Name",
	"options": "Customer",
	"insert_after": "type",
}


def _assigned_by_user_candidates(value):
	"""Return User IDs matching one historical Assigned By value."""
	value = (value or "").strip()
	if not value:
		return []

	if frappe.db.exists("User", value):
		return [value]

	candidates = set(
		frappe.get_all("User", filters={"email": value}, pluck="name")
		+ frappe.get_all("User", filters={"full_name": value}, pluck="name")
	)
	return sorted(candidates)


def migrate_task_assigned_by_field():
	"""Safely migrate the legacy Data field to a User Link field.

	Values are mapped only when the User match is unambiguous. Unmatched and
	ambiguous values are deliberately retained and returned for review.
	"""
	field_name = TASK_ASSIGNED_BY_FIELD["fieldname"]
	custom_field_name = frappe.db.get_value(
		"Custom Field", {"dt": TASK_DOCTYPE, "fieldname": field_name}, "name"
	)
	if not custom_field_name:
		return {"status": "missing", "mapped": [], "unmatched": [], "ambiguous": []}

	rows = frappe.get_all(
		TASK_DOCTYPE,
		filters=[[field_name, "is", "set"]],
		fields=["name", field_name],
	)
	mapped = []
	unmatched = []
	ambiguous = []
	for row in rows:
		value = row.get(field_name)
		candidates = _assigned_by_user_candidates(value)
		if len(candidates) == 1:
			if candidates[0] != value:
				frappe.db.set_value(TASK_DOCTYPE, row.name, field_name, candidates[0], update_modified=False)
				mapped.append({"task": row.name, "from": value, "to": candidates[0]})
		elif not candidates:
			unmatched.append({"task": row.name, "value": value})
		else:
			ambiguous.append({"task": row.name, "value": value, "candidates": candidates})

	# Frappe intentionally rejects Data -> Link through Custom Field.save().
	# Change the physical column using the supported database API first, then
	# update the Custom Field metadata once the data-bearing column is ready.
	column_type = frappe.db.get_column_type(TASK_DOCTYPE, field_name)
	if column_type and column_type.lower() not in ("varchar(140)", "varchar(140) unsigned"):
		frappe.db.change_column_type(TASK_DOCTYPE, field_name, "varchar(140)", nullable=True)

	metadata = {
		"fieldtype": TASK_ASSIGNED_BY_FIELD["fieldtype"],
		"options": TASK_ASSIGNED_BY_FIELD["options"],
		"label": TASK_ASSIGNED_BY_FIELD["label"],
		"default": TASK_ASSIGNED_BY_FIELD["default"],
		"insert_after": TASK_ASSIGNED_BY_FIELD["insert_after"],
		"read_only": TASK_ASSIGNED_BY_FIELD["read_only"],
		"reqd": TASK_ASSIGNED_BY_FIELD["reqd"],
		"in_list_view": TASK_ASSIGNED_BY_FIELD["in_list_view"],
		"in_standard_filter": TASK_ASSIGNED_BY_FIELD["in_standard_filter"],
		"width": TASK_ASSIGNED_BY_FIELD["width"],
		"link_filters": TASK_ASSIGNED_BY_FIELD["link_filters"],
	}
	frappe.db.set_value("Custom Field", custom_field_name, metadata, update_modified=False)
	frappe.clear_cache(doctype=TASK_DOCTYPE)

	report = {
		"status": "converted",
		"mapped": mapped,
		"unmatched": unmatched,
		"ambiguous": ambiguous,
		"mapped_count": len(mapped),
		"unmatched_count": len(unmatched),
		"ambiguous_count": len(ambiguous),
	}
	if unmatched or ambiguous:
		frappe.logger("smart_edge_custom").warning(
			"Task Assigned By migration retained unresolved historical values: %s", report
		)
	return report


def ensure_custom_fields():
	"""Create the fields when installing/upgrading without duplicating equivalents."""
	for doctype, field in [
		(TODO_DOCTYPE, field) for field in TODO_TASK_TIMELINE_FIELDS
	] + [(TASK_DOCTYPE, TASK_ASSIGNED_BY_FIELD), (TASK_DOCTYPE, TASK_CUSTOMER_FIELD)]:
		field_values = {
			"dt": doctype,
			"module": "smart_edge_custom",
			**field,
		}
		if doctype == TODO_DOCTYPE:
			field_values.update(
				{
					"read_only": 1,
					"in_list_view": 1,
					"in_standard_filter": 1,
					"depends_on": 'eval:doc.reference_type == "Task"',
				}
			)
		existing_name = frappe.db.get_value(
			"Custom Field", {"dt": doctype, "fieldname": field["fieldname"]}
		)
		if existing_name:
			if doctype == TASK_DOCTYPE and field["fieldname"] == TASK_ASSIGNED_BY_FIELD["fieldname"]:
				existing_type = frappe.db.get_value("Custom Field", existing_name, "fieldtype")
				if existing_type != field["fieldtype"]:
					migrate_task_assigned_by_field()
					existing_name = frappe.db.get_value(
						"Custom Field", {"dt": doctype, "fieldname": field["fieldname"]}
					)
			custom_field = frappe.get_doc("Custom Field", existing_name)
			custom_field.update(field_values)
			custom_field.save(ignore_permissions=True)
			continue

		custom_field = frappe.new_doc("Custom Field")
		custom_field.update(field_values)
		custom_field.insert(ignore_permissions=True)


def _task_timeline_values(task_name):
	if not task_name:
		return {}

	values = frappe.db.get_value(
		TASK_DOCTYPE,
		task_name,
		["type", "exp_start_date", "exp_end_date"],
		as_dict=True,
	)
	if not values:
		return {}

	return {
		"custom_task_type": values.get("type"),
		"custom_expected_start_date": values.get("exp_start_date"),
		"custom_expected_end_date": values.get("exp_end_date"),
	}


def populate_todo_task_timeline(todo, method=None):
	"""Copy Task timeline data during ToDo insertion, only for Task references."""
	if getattr(todo, "reference_type", None) != TASK_DOCTYPE:
		return
	if not frappe.get_meta(TODO_DOCTYPE).has_field("custom_task_type"):
		return

	for fieldname, value in _task_timeline_values(getattr(todo, "reference_name", None)).items():
		todo.set(fieldname, value)


def sync_task_todo_timeline(task, method=None):
	"""Synchronize active ToDos when a source Task timeline value changes."""
	if not getattr(task, "name", None) or not frappe.get_meta(TODO_DOCTYPE).has_field("custom_task_type"):
		return

	has_value_changed = getattr(task, "has_value_changed", lambda fieldname: True)
	if not any(has_value_changed(fieldname) for fieldname in ("type", "exp_start_date", "exp_end_date")):
		return

	values = _task_timeline_values(task.name)
	if not values:
		return

	for todo_name in frappe.get_all(
		TODO_DOCTYPE,
		filters={
			"reference_type": TASK_DOCTYPE,
			"reference_name": task.name,
			"status": ACTIVE_TODO_STATUS,
		},
		pluck="name",
	):
		frappe.db.set_value(TODO_DOCTYPE, todo_name, values, update_modified=False)
