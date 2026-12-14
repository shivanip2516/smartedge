from frappe import _


def get_data():
	return {
		# Frappe v16 uses this as the dashboard count/navigation gate. The
		# individual mappings below still determine the authoritative fields.
		"fieldname": "name",
		"transactions": [
			{
				"label": _("Production"),
				"items": [
					"Final EB BOM Generator",
					"SmartEdge Production Job",
				],
			},
			{
				"label": _("Roll & Material Tracking"),
				"items": ["SmartEdge Roll"],
			},
			{
				"label": _("Stock & Traceability"),
				"items": ["Batch"],
			},
		],
		"internal_links": {
			"Final EB BOM Generator": "final_eb_bom_generator",
			"SmartEdge Production Job": "source_production_job",
			"Batch": "source_batch",
		},
		"non_standard_fieldnames": {
			"SmartEdge Roll": "current_roll_group",
		},
	}
