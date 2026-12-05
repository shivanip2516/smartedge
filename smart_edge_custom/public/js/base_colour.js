frappe.ui.form.on("Base Colour", {
	setup(frm) {
		frm.set_query("colour_name", () => ({ filters: { item_group: "Base Colour" } }));
	},
	refresh(frm) {
		frm.set_intro(__("Maintain the Base Colour item, weightage and enabled status. Recipe quantities are maintained in the active submitted BOM."));
		frm.set_query("colour_name", () => ({ filters: { item_group: "Base Colour" } }));
		frm.page.set_title(frm.is_new() ? __("Add Base Colour") : __("Edit Base Colour"));
	},
	validate(frm) {
		if (!Number.isInteger(Number(frm.doc.weightage)) || Number(frm.doc.weightage) < 1 || Number(frm.doc.weightage) > 10) {
			frappe.throw(__("Weightage must be an integer between 1 and 10."));
		}
	},
});
