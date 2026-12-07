"""Integration tests for Task timeline values copied to assigned ToDos."""

import frappe
from frappe.tests import IntegrationTestCase

from smart_edge_custom.task_timeline import (
	TODO_TASK_TIMELINE_FIELDS,
	TASK_ASSIGNED_BY_FIELD,
	TASK_CUSTOMER_FIELD,
	backfill_task_assigned_by_name,
	populate_todo_task_timeline,
)


class TestTaskTimelineOnTodo(IntegrationTestCase):

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.original_user = frappe.session.user
		cls.suffix = frappe.generate_hash(length=8)
		cls.actor = cls._ensure_user(f"task-timeline-actor-{cls.suffix}@example.com", ["Projects User"])
		cls.assignee_one = cls._ensure_user(f"task-timeline-one-{cls.suffix}@example.com")
		cls.assignee_two = cls._ensure_user(f"task-timeline-two-{cls.suffix}@example.com")
		cls.task_type = cls._ensure_task_type(f"Timeline Test Type {cls.suffix}")

	@classmethod
	def tearDownClass(cls):
		frappe.set_user(cls.original_user)
		super().tearDownClass()

	@staticmethod
	def _ensure_user(email, roles=None):
		if frappe.db.exists("User", email):
			return email
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"enabled": 1,
				"send_welcome_email": 0,
			}
		)
		for role in roles or []:
			user.append("roles", {"role": role})
		user.insert(ignore_permissions=True)
		return email

	@staticmethod
	def _ensure_task_type(name):
		if not frappe.db.exists("Task Type", name):
			frappe.get_doc({"doctype": "Task Type", "name": name}).insert(ignore_permissions=True)
		return name

	def _new_task(self, **values):
		frappe.set_user("Administrator")
		return frappe.get_doc(
			{
				"doctype": "Task",
				"subject": f"Task timeline {self.suffix}",
				**values,
			}
		).insert(ignore_permissions=True)

	def _todo_values(self, task, user):
		return frappe.db.get_value(
			"ToDo",
			{"reference_type": "Task", "reference_name": task.name, "allocated_to": user, "status": "Open"},
			["custom_task_type", "custom_expected_start_date", "custom_expected_end_date"],
			as_dict=True,
		)

	def _assign(self, task, users):
		from frappe.desk.form import assign_to

		frappe.set_user(self.actor)
		assign_to._add({"doctype": "Task", "name": task.name, "assign_to": users})

	def test_assignment_populates_each_assignee_and_list_fields_are_configured(self):
		task = self._new_task(
			type=self.task_type,
			exp_start_date="2026-12-07 09:15:00",
			exp_end_date="2026-12-07 17:45:00",
		)
		self._assign(task, [self.assignee_one, self.assignee_two])

		for user in (self.assignee_one, self.assignee_two):
			values = self._todo_values(task, user)
			self.assertEqual(values.custom_task_type, self.task_type)
			self.assertEqual(str(values.custom_expected_start_date), "2026-12-07 09:15:00")
			self.assertEqual(str(values.custom_expected_end_date), "2026-12-07 17:45:00")

		meta = frappe.get_meta("ToDo")
		for definition in TODO_TASK_TIMELINE_FIELDS:
			field = meta.get_field(definition["fieldname"])
			self.assertTrue(field.read_only)
			self.assertTrue(field.in_list_view)
			self.assertTrue(field.in_standard_filter)
			self.assertEqual(field.depends_on, 'eval:doc.reference_type == "Task"')

	def test_task_timeline_changes_sync_to_active_todos(self):
		task = self._new_task(
			type=self.task_type,
			exp_start_date="2026-12-08 08:00:00",
			exp_end_date="2026-12-08 16:00:00",
		)
		self._assign(task, [self.assignee_one])

		frappe.set_user("Administrator")
		task.type = None
		task.exp_start_date = None
		task.exp_end_date = "2026-12-08 18:30:00"
		task.save(ignore_permissions=True)

		values = self._todo_values(task, self.assignee_one)
		self.assertIsNone(values.custom_task_type)
		self.assertIsNone(values.custom_expected_start_date)
		self.assertEqual(str(values.custom_expected_end_date), "2026-12-08 18:30:00")

	def test_non_task_todo_is_not_populated(self):
		todo = frappe._dict(reference_type="Lead", reference_name="LEAD-NON-TASK", set=lambda *_: None)
		populate_todo_task_timeline(todo)
		self.assertFalse(hasattr(todo, "custom_task_type"))

	def test_assigned_by_uses_active_assigners_and_clears_after_removal(self):
		from frappe.desk.form import assign_to

		task = self._new_task()
		self._assign(task, [self.assignee_one])
		actor_name = frappe.db.get_value("User", self.actor, "full_name")
		self.assertEqual(frappe.db.get_value("Task", task.name, "custom_assigned_by_name"), actor_name)

		frappe.set_user("Administrator")
		assign_to._add({"doctype": "Task", "name": task.name, "assign_to": [self.assignee_two]})
		admin_name = frappe.db.get_value("User", "Administrator", "full_name")
		self.assertEqual(
			frappe.db.get_value("Task", task.name, "custom_assigned_by_name"),
			f"{actor_name}, {admin_name}",
		)

		first_todo = frappe.get_all(
			"ToDo",
			filters={
				"reference_type": "Task",
				"reference_name": task.name,
				"allocated_to": self.assignee_one,
				"status": "Open",
			},
			pluck="name",
			limit=1,
		)[0]
		assign_to.set_status("Task", task.name, todo=first_todo, assign_to=self.assignee_one, status="Closed")
		self.assertEqual(frappe.db.get_value("Task", task.name, "custom_assigned_by_name"), admin_name)

	def test_assigned_by_field_metadata_and_report_only_backfill(self):
		meta = frappe.get_meta("Task")
		field = meta.get_field(TASK_ASSIGNED_BY_FIELD["fieldname"])
		self.assertTrue(field.read_only)
		self.assertTrue(field.in_list_view)
		self.assertTrue(field.in_standard_filter)
		self.assertTrue(field.no_copy)
		self.assertEqual(field.insert_after, "type")

		report = backfill_task_assigned_by_name(task_names=[f"NO-SUCH-TASK-{self.suffix}"])
		self.assertTrue(report["dry_run"])
		self.assertEqual(report["count"], 0)

	def test_customer_field_metadata_is_optional_and_not_in_task_list(self):
		meta = frappe.get_meta("Task")
		field = meta.get_field(TASK_CUSTOMER_FIELD["fieldname"])
		self.assertEqual(field.fieldtype, "Link")
		self.assertEqual(field.options, "Customer")
		self.assertEqual(field.insert_after, "type")
		self.assertFalse(field.reqd)
		self.assertFalse(field.read_only)
		self.assertFalse(field.in_list_view)
		self.assertFalse(field.in_standard_filter)
		self.assertFalse(field.hidden)
