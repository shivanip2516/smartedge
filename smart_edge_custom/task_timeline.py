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
	"fieldtype": "Data",
	"label": "Assigned By",
	"insert_after": "type",
	"read_only": 1,
	"in_list_view": 1,
	"in_standard_filter": 1,
	"no_copy": 1,
	"width": "180px",
}

TASK_CUSTOMER_FIELD = {
	"fieldname": "custom_customer_name",
	"fieldtype": "Link",
	"label": "Customer Name",
	"options": "Customer",
	"insert_after": "type",
}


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


def _assigned_by_name(task_name):
	"""Return unique active ToDo assigner names in stable assignment order."""
	names = []
	for row in frappe.get_all(
		TODO_DOCTYPE,
		fields=["assigned_by_full_name"],
		filters={
			"reference_type": TASK_DOCTYPE,
			"reference_name": task_name,
			"status": ACTIVE_TODO_STATUS,
		},
		order_by="creation asc",
	):
		name = row.get("assigned_by_full_name")
		if name and name not in names:
			names.append(name)
	return ", ".join(names)


def sync_task_assigned_by_name(task_name):
	"""Update one Task without running Task document hooks recursively."""
	if not task_name or not frappe.get_meta(TASK_DOCTYPE).has_field("custom_assigned_by_name"):
		return ""

	value = _assigned_by_name(task_name)
	frappe.db.set_value(TASK_DOCTYPE, task_name, "custom_assigned_by_name", value, update_modified=False)
	return value


def sync_task_assigned_by_from_todo(todo, method=None):
	"""Refresh the linked Task after a ToDo assignment is inserted or changed."""
	if getattr(todo, "reference_type", None) == TASK_DOCTYPE and getattr(todo, "reference_name", None):
		sync_task_assigned_by_name(todo.reference_name)


def backfill_task_assigned_by_name(task_names=None, execute=False):
	"""Report, or explicitly apply, an idempotent Assigned By backfill.

	The default is report-only.  Callers must explicitly pass ``execute=True``
	after approval before any Task records are changed.
	"""
	filters = {"name": ["in", task_names]} if task_names else None
	changes = []
	for task in frappe.get_all(TASK_DOCTYPE, filters=filters, fields=["name", "custom_assigned_by_name"]):
		value = _assigned_by_name(task.name)
		if value != (task.custom_assigned_by_name or ""):
			changes.append({"task": task.name, "old": task.custom_assigned_by_name or "", "new": value})
			if execute:
				frappe.db.set_value(TASK_DOCTYPE, task.name, "custom_assigned_by_name", value, update_modified=False)

	return {"dry_run": not execute, "affected": changes, "count": len(changes)}
