frappe.listview_settings["SmartEdge Roll"] = {
	onload(listview) {
		if (frappe.route_options?.smartedge_physical_roll_list) {
			delete frappe.route_options.smartedge_physical_roll_list;
		}
	}
};
