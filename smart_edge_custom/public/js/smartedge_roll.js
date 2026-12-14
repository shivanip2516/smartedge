function hide_smartedge_roll_connection_create_buttons(frm) {
	frm.dashboard?.links_area?.body?.find(".document-link .btn-new").addClass("hidden");
}

frappe.ui.form.on("SmartEdge Roll", {
	refresh(frm) {
		hide_smartedge_roll_connection_create_buttons(frm);
		frappe.after_ajax(() => hide_smartedge_roll_connection_create_buttons(frm));
	},
	dashboard_update(frm) {
		hide_smartedge_roll_connection_create_buttons(frm);
	},
});
