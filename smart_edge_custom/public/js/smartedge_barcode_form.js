function smartedge_barcode_actions(frm) {
	if (frm.is_new()) return;
	const method = "smart_edge_custom.manufacturing.barcode";
	const open_barcode = async () => {
		const result = await frappe.call({ method: `${method}.get_barcode_display_context`, args: { doctype: frm.doctype, name: frm.doc.name } });
		const value = result.message || {};
		const esc = frappe.utils.escape_html;
		const image = (label, uri, text) => `<div style="margin:12px 0"><div><b>${esc(label)}</b>: ${esc(text || "")}</div><img src="${uri || ""}" alt="${esc(label)}" style="max-width:100%;height:70px"></div>`;
		const dialog = new frappe.ui.Dialog({ title: __("Barcode identities"), fields: [{ fieldtype: "HTML", fieldname: "preview" }] });
		dialog.fields_dict.preview.$wrapper.html(`<div><b>${esc(value.item_name || value.item_code || "")}</b><br>${esc(String(value.quantity ?? ""))} ${esc(value.uom || "")}</div>${image(__("Business Barcode"), value.business_svg, value.business_barcode)}${image(__("Physical Output ID"), value.physical_svg, value.physical_output_id)}${image(__("Operation-output Identity"), value.operation_svg, value.operation_output_identity)}`);
		dialog.show();
	};
	const print_barcode = async () => {
		const result = await frappe.call({ method: `${method}.get_barcode_print_url`, args: { doctype: frm.doctype, name: frm.doc.name } });
		if (result.message?.url) window.open(result.message.url, "_blank");
	};
	frm.add_custom_button(__("View Barcode"), open_barcode, __("Barcode"));
	frm.add_custom_button(__("Print Barcode"), print_barcode, __("Barcode"));
	frm.add_custom_button(__("Reprint Barcode"), print_barcode, __("Barcode"));
}

frappe.ui.form.on("SmartEdge Roll", { refresh: smartedge_barcode_actions });
frappe.ui.form.on("SmartEdge Production Lot", { refresh: smartedge_barcode_actions });
