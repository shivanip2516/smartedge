from frappe import _


def get_data():
	"""Native Roll Connections based only on authoritative stored links."""
	return {
		# Frappe v16 uses this as the count-fetch gate. The mappings below
		# provide the actual field used for each linked DocType.
		"fieldname": "name",
		"transactions": [
			{
				"label": _("Production"),
				"items": [
					"SmartEdge Production Job",
					"SmartEdge Production Plan Entry",
				],
			},
			{
				"label": _("Roll & Material Tracking"),
				"items": [
					"SmartEdge Roll Group",
					"SmartEdge Production Lot",
					"SmartEdge Material Receipt",
					"SmartEdge Material Allocation",
				],
			},
			{
				"label": _("Stock & Traceability"),
				"items": ["Item", "Batch"],
			},
		],
		"internal_links": {
			"SmartEdge Production Job": "source_production_job",
			"SmartEdge Production Plan Entry": "source_plan_entry",
			"SmartEdge Roll Group": "current_roll_group",
			"SmartEdge Production Lot": "source_production_lot",
			"Item": "finished_item",
			"Batch": "source_batch",
		},
		"non_standard_fieldnames": {
			"SmartEdge Material Receipt": "smart_edge_roll",
			"SmartEdge Material Allocation": "smart_edge_roll",
		},
	}
