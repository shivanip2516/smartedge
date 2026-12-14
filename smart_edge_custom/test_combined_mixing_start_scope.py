"""Static regression coverage for the consolidated Mixing start boundary.

These checks intentionally do not import the controller or call a whitelisted
method, so they cannot create jobs, reservations, stock entries, or mutate a
site during lightweight validation.
"""

import ast
from pathlib import Path
from unittest import TestCase


PLANNING_PATH = Path(__file__).with_name("manufacturing") / "planning.py"


def _function(tree, name):
	return next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)


class TestCombinedMixingStartScope(TestCase):
	@classmethod
	def setUpClass(cls):
		cls.tree = ast.parse(PLANNING_PATH.read_text())

	def test_start_resolves_shared_entries_before_using_them(self):
		function = _function(self.tree, "start_combined_mixing")
		assigned = {
			target.id
			for node in ast.walk(function)
			if isinstance(node, ast.Assign)
			for target in node.targets
			if isinstance(target, ast.Name)
		}
		self.assertIn("shared_plan_entries", assigned)
		resolver_calls = [
			node
			for node in ast.walk(function)
			if isinstance(node, ast.Call)
			and isinstance(node.func, ast.Name)
			and node.func.id == "_get_combined_material_entries"
		]
		self.assertTrue(resolver_calls)

		start_calls = [
			node
			for node in ast.walk(function)
			if isinstance(node, ast.Call)
			and isinstance(node.func, ast.Name)
			and node.func.id == "_start_production_job"
		]
		self.assertEqual(len(start_calls), 1)
		keywords = {keyword.arg: keyword.value for keyword in start_calls[0].keywords}
		self.assertIsInstance(keywords["exclude_entries"], ast.Name)
		self.assertEqual(keywords["exclude_entries"].id, "shared_plan_entries")

	def test_public_single_start_does_not_accept_internal_exclusions(self):
		function = _function(self.tree, "start_production_job")
		arguments = {argument.arg for argument in function.args.args}
		self.assertNotIn("exclude_entries", arguments)
		self.assertNotIn("ignore_material_predecessors", arguments)

