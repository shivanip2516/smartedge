"""Tests for Task assignment sharing integration.

The integration test deliberately uses users without a Task role.  That makes
an unexpected role or global permission change visible: access must come only
from the individual Task share.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smart_edge_custom.task_assignment import grant_task_assignment_access


class TestTaskAssignmentSharing(IntegrationTestCase):

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.original_user = frappe.session.user
		cls.suffix = frappe.generate_hash(length=8)
		cls.actor = cls._ensure_user(f"task-share-actor-{cls.suffix}@example.com", ["Projects User"])
		cls.assignee_one = cls._ensure_user(f"task-share-one-{cls.suffix}@example.com")
		cls.assignee_two = cls._ensure_user(f"task-share-two-{cls.suffix}@example.com")
		cls.unrelated_task_user = cls._ensure_user(f"task-share-other-{cls.suffix}@example.com")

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

	def _new_task(self, subject):
		frappe.set_user("Administrator")
		return frappe.get_doc({"doctype": "Task", "subject": subject}).insert(ignore_permissions=True)

	def _share(self, task, user):
		return frappe.db.get_value(
			"DocShare",
			{"share_doctype": "Task", "share_name": task.name, "user": user},
			["read", "write", "submit", "share"],
			as_dict=True,
		)

	def test_multiple_assignment_grants_only_task_read_write(self):
		from frappe.desk.form import assign_to

		task = self._new_task(f"Task share test {self.suffix}")
		other_task = self._new_task(f"Unrelated task share test {self.suffix}")
		frappe.set_user(self.actor)

		assign_to._add(
			{
				"doctype": "Task",
				"name": task.name,
				"assign_to": [self.assignee_one, self.assignee_two],
			},
			ignore_permissions=False,
		)

		for user in (self.assignee_one, self.assignee_two):
			share = self._share(task, user)
			self.assertEqual((share.read, share.write, share.submit, share.share), (1, 1, 0, 0))
			frappe.set_user(user)
			self.assertTrue(frappe.has_permission("Task", "read", doc=task))
			self.assertTrue(frappe.has_permission("Task", "write", doc=task))
			self.assertFalse(frappe.has_permission("Task", "read", doc=other_task))
			frappe.set_user(self.actor)

	def test_self_assignment_uses_current_user_as_assigned_by(self):
		from frappe.desk.form import assign_to

		task = self._new_task(f"Task self-assignment test {self.suffix}")
		frappe.set_user(self.actor)

		assign_to._add(
			{
				"doctype": "Task",
				"name": task.name,
				"assign_to": [self.actor],
			},
			ignore_permissions=False,
		)

		todos = frappe.get_all(
			"ToDo",
			filters={
				"reference_type": "Task",
				"reference_name": task.name,
				"allocated_to": self.actor,
				"status": "Open",
			},
			fields=["name", "assigned_by"],
		)
		self.assertEqual(len(todos), 1)
		self.assertEqual(todos[0].assigned_by, self.actor)
		self.assertEqual(
			(self._share(task, self.actor).read, self._share(task, self.actor).write),
			(1, 1),
		)

	def test_v16_public_has_permission_signature_is_used(self):
		from smart_edge_custom import task_assignment

		task = frappe._dict(doctype="Task", name=f"TASK-{self.suffix}")
		original_user = frappe.session.user
		frappe.set_user(self.actor)
		with patch.object(frappe, "has_permission", side_effect=[True, True]) as has_permission:
			self.assertTrue(task_assignment._can_grant_task_share(task))
		frappe.set_user(original_user)

		self.assertEqual(has_permission.call_count, 2)
		for call in has_permission.call_args_list:
			self.assertNotIn("print_logs", call.kwargs)

	def test_unassignment_retains_existing_share_and_reassignment_grants_new_user(self):
		from frappe.desk.form import assign_to

		task = self._new_task(f"Task reassignment test {self.suffix}")
		frappe.set_user(self.actor)
		assign_to._add({"doctype": "Task", "name": task.name, "assign_to": [self.assignee_one]})

		assignment = frappe.get_all(
			"ToDo",
			filters={"reference_type": "Task", "reference_name": task.name, "allocated_to": self.assignee_one},
			pluck="name",
			limit=1,
		)[0]
		assign_to.set_status("Task", task.name, todo=assignment, assign_to=self.assignee_one, status="Closed")
		self.assertEqual(self._share(task, self.assignee_one).write, 1)

		assign_to._add({"doctype": "Task", "name": task.name, "assign_to": [self.assignee_two]})
		self.assertEqual(self._share(task, self.assignee_two).write, 1)

	def test_assignment_preserves_stronger_manual_share_permissions(self):
		from frappe.desk.form import assign_to

		task = self._new_task(f"Task manual share test {self.suffix}")
		frappe.share.add("Task", task.name, self.assignee_one, write=1, share=1)
		frappe.set_user(self.actor)
		assign_to._add({"doctype": "Task", "name": task.name, "assign_to": [self.assignee_one]})

		share = self._share(task, self.assignee_one)
		self.assertEqual((share.read, share.write, share.submit, share.share), (1, 1, 0, 1))

	def test_unauthorized_actor_cannot_escalate_task_share(self):
		task = self._new_task(f"Unauthorized task share test {self.suffix}")
		todo = frappe._dict(
			reference_type="Task",
			reference_name=task.name,
			allocated_to=self.assignee_one,
			status="Open",
			name=f"TEST-TODO-{self.suffix}",
		)

		with patch("smart_edge_custom.task_assignment._can_grant_task_share", return_value=False):
			grant_task_assignment_access(todo)
		self.assertIsNone(self._share(task, self.assignee_one))
