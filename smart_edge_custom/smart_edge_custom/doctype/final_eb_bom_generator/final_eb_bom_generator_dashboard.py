from frappe import _


def get_data():
	"""Native Connections configuration for Final EB BOM Generator.

	Only direct, authoritative relationships are included.  Batch and Stock
	Entry records currently have no Final EB BOM Generator link field, so they
	are intentionally omitted rather than exposing unrelated records.
	"""
	return {
		# Frappe v16 uses this as the dashboard count/navigation gate. The
		# per-DocType mappings below remain the authoritative relationships.
		"fieldname": "name",
		"transactions": [
			{
				"label": _("Production"),
				"items": [
					"BOM",
					"SmartEdge Production Plan Entry",
					"SmartEdge Production Job",
					"SmartEdge Production Lot",
					"Work Order",
				],
			},
			{
				"label": _("Material & Roll Tracking"),
				"items": [
					"SmartEdge Roll Group",
					"SmartEdge Material Receipt",
					"SmartEdge Material Allocation",
				],
			},
			{
				"label": _("Quality Control"),
				"items": ["Quality Inspection"],
			},
			{
				"label": _("Stock & Traceability"),
				"items": [
					"SmartEdge WIP Ledger Entry",
					"SmartEdge Batch Genealogy Movement",
				],
			},
		],
		"internal_links": {
			"BOM": "finished_bom",
		},
		"non_standard_fieldnames": {
			"SmartEdge Production Plan Entry": "final_eb_bom_generator",
			"SmartEdge Production Job": "final_eb_bom_generator",
			"SmartEdge Production Lot": "final_eb_bom_generator",
			"Work Order": "custom_final_eb_bom_generator",
			"SmartEdge Roll Group": "final_eb_bom_generator",
			"SmartEdge Material Receipt": "production",
			"SmartEdge Material Allocation": "production",
			"Quality Inspection": "custom_final_eb_bom_generator",
			"SmartEdge WIP Ledger Entry": "final_eb_bom_generator",
			"SmartEdge Batch Genealogy Movement": "final_eb_bom_generator",
		},
	}
