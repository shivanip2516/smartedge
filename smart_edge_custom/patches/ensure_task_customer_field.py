from smart_edge_custom.task_timeline import ensure_custom_fields


def execute():
	"""Ensure the optional Task Customer Link exists on upgraded sites."""
	ensure_custom_fields()
