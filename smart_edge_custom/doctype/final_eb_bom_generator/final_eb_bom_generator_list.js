// The visible list status is the manufacturing lifecycle, not material readiness.
frappe.listview_settings["Final EB BOM Generator"] = {
	add_fields: ["production_status", "status"],
	formatters: {
		status(value, field, doc) {
			return frappe.utils.escape_html(doc.status || value || "Draft");
		},
	},
	get_indicator(doc) {
		const status = doc.status || "Draft";
		const colors = {
			Completed: "green",
			Draft: "grey",
			"Material Pending": "orange",
			"Material In Progress": "orange",
			"Ready for Planning": "blue",
			"Partially Planned": "orange",
			Planned: "blue",
			"In Production": "orange",
			Cancelled: "red",
		};
		return [__(status), colors[status] || "grey", `status,=,${status}`];
	},
};
