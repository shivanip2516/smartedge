"""Task assignment access grants.

Frappe represents manual, multi-user and Assignment Rule assignments as ToDo
documents.  Keeping the integration at that boundary avoids changes to core
assignment code and does not affect any other DocType.
"""

import frappe


TASK_DOCTYPE = "Task"
ACTIVE_ASSIGNMENT_STATUS = "Open"


def _is_task_assignment(todo):
	return (
		getattr(todo, "reference_type", None) == TASK_DOCTYPE
		and bool(getattr(todo, "reference_name", None))
		and bool(getattr(todo, "allocated_to", None))
		and getattr(todo, "status", ACTIVE_ASSIGNMENT_STATUS) == ACTIVE_ASSIGNMENT_STATUS
	)


def _can_grant_task_share(task):
	"""Require the assigning actor to have both Share and Write on the Task."""
	if getattr(getattr(frappe, "session", None), "user", None) == "Administrator":
		return True
	return frappe.has_permission(TASK_DOCTYPE, "share", doc=task) and frappe.has_permission(
		TASK_DOCTYPE, "write", doc=task
	)


def set_default_task_assigned_by(task, method=None):
	"""Set Assigned By only for a new Task when the field is empty."""
	if not getattr(task, "custom_assigned_by_name", None):
		user = getattr(getattr(frappe, "session", None), "user", None)
		if user and user != "Guest":
			task.custom_assigned_by_name = user


def notify_task_assigned_by_on_update(task, method=None):
	"""Notify the selected Assigned By user when an active assignee saves a Task."""
	assigned_by = getattr(task, "custom_assigned_by_name", None)
	actor = getattr(getattr(frappe, "session", None), "user", None)
	if not assigned_by or not actor or actor in ("Guest", assigned_by):
		return

	if not frappe.db.exists(
		"ToDo",
		{
			"reference_type": TASK_DOCTYPE,
			"reference_name": task.name,
			"allocated_to": actor,
			"status": ACTIVE_ASSIGNMENT_STATUS,
		},
	):
		return

	from frappe.desk.doctype.notification_log.notification_log import (
		enqueue_create_notification,
		get_title,
		get_title_html,
	)

	title = get_title(TASK_DOCTYPE, task.name)
	enqueue_create_notification(
		assigned_by,
		{
			"type": "Alert",
			"document_type": TASK_DOCTYPE,
			"document_name": task.name,
			"subject": frappe._("{0} updated Task {1}").format(
				frappe.bold(frappe.get_cached_value("User", actor, "full_name") or actor),
				get_title_html(title),
			),
			"from_user": actor,
		},
	)


def _audit(todo, outcome, detail=None):
	frappe.logger("smart_edge_custom").info(
		"Task assignment permission audit: %s Task=%s user=%s assignment=%s%s",
		outcome,
		getattr(todo, "reference_name", None),
		getattr(todo, "allocated_to", None),
		getattr(todo, "name", None),
		f" detail={detail}" if detail else "",
	)


def grant_task_assignment_access(todo, method=None):
	"""Grant an assignee read/write access to one assigned Task.

	This intentionally does not use ``frappe.share.add`` because that helper
	overwrites existing DocShare submit/share flags with zero.  Setting the two
	permissions independently preserves all existing manual shares and higher
	permissions while adding only the requested access.
	"""
	if not _is_task_assignment(todo):
		return

	try:
		task = frappe.get_doc(TASK_DOCTYPE, todo.reference_name)
	except frappe.DoesNotExistError:
		_audit(todo, "skipped", "Task no longer exists")
		return

	if not _can_grant_task_share(task):
		# Do not bypass Frappe's share checks.  In particular, a user who can
		# assign but cannot share/write the Task must not escalate permissions.
		_audit(todo, "skipped", "assigning actor lacks Task Share and Write")
		return

	from frappe.share import set_docshare_permission

	set_docshare_permission(TASK_DOCTYPE, task.name, todo.allocated_to, "read", 1)
	set_docshare_permission(TASK_DOCTYPE, task.name, todo.allocated_to, "write", 1)
	_audit(todo, "granted", "read=1 write=1 submit=unchanged share=unchanged")


def audit_task_assignment_update(todo, method=None):
	"""Audit unassignment/reassignment without revoking manual permissions.

	Frappe closes/cancels the old ToDo and creates a new ToDo for a reassignment;
	the after-insert hook grants the new assignee access.  Existing DocShare rows
	are deliberately retained because they may be manual shares or stronger
	permissions granted independently of the assignment.
	"""
	if getattr(todo, "reference_type", None) != TASK_DOCTYPE:
		return
	if getattr(todo, "status", None) in ("Cancelled", "Closed"):
		_audit(todo, "retained", "unassigned; existing shares preserved")
	else:
		has_value_changed = getattr(todo, "has_value_changed", lambda fieldname: False)
		if _is_task_assignment(todo) and getattr(todo, "allocated_to", None) and (
			has_value_changed("allocated_to") or has_value_changed("status")
		):
			grant_task_assignment_access(todo, method)
