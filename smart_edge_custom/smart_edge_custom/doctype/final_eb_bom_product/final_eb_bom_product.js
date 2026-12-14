frappe.ui.form.on("Final EB BOM Product", {
	async finished_item(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row?.finished_item) return;
		if ((frm.doc.multi_product_items || []).filter((item) => item.finished_item === row.finished_item).length > 1) {
			frappe.model.clear_doc(cdt, cdn);
			frappe.msgprint({ title: __("Duplicate Finished Product"), indicator: "orange", message: __("That Finished Product is already selected.") });
			return;
		}
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.final_bom_generator.get_finished_item_details",
			args: { finished_item: row.finished_item },
		});
		const details = response.message || {};
		for (const fieldname of ["finished_item_name", "custom_size", "thickness_mm", "width_mm", "weight_factor", "stock_uom"]) {
			await frappe.model.set_value(cdt, cdn, fieldname, details[fieldname] || null);
		}
		refresh_base_roll_stock(frm);
	},
});
