from smart_edge_custom.task_timeline import ensure_custom_fields, migrate_task_assigned_by_field


def execute():
	"""Make the Task Assigned By field an editable User link on upgrades."""
	migrate_task_assigned_by_field()
	ensure_custom_fields()
