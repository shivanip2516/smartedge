frappe.listview_settings["SmartEdge Roll Group"] = {
	onload(listview) {
		listview.page.add_inner_button(__("Physical Roll Records"), () => {
			frappe.route_options = { smartedge_physical_roll_list: 1 };
			frappe.set_route("List", "SmartEdge Roll");
		});
	}
};
