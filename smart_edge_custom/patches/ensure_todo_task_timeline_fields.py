import frappe

from smart_edge_custom.task_timeline import ensure_custom_fields


def execute():
	ensure_custom_fields()
