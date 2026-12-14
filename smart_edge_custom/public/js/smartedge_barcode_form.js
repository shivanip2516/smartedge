function smartedge_barcode_actions(frm) {
	if (frm.is_new()) return;
	const method = "smart_edge_custom.manufacturing.barcode";
	const open_barcode = async () => {
		const result = await frappe.call({ method: `${method}.get_barcode_display_context`, args: { doctype: frm.doctype, name: frm.doc.name } });
		const value = result.message || {};
		const esc = frappe.utils.escape_html;
		const detail = (label, text, align = "left") => `<div style="text-align:${align};min-width:0"><div style="font-size:10px;color:#666">${esc(label)}</div><div style="font-weight:600;overflow-wrap:anywhere">${esc(text || "")}</div></div>`;
		const dialog = new frappe.ui.Dialog({ title: __("Business Barcode"), fields: [{ fieldtype: "HTML", fieldname: "preview" }] });
		dialog.fields_dict.preview.$wrapper.html(`
			<div style="width:100%;max-width:76mm;margin:0 auto;padding:4mm;background:#fff;color:#000;font:9pt Arial;text-align:center">
				<div style="font-size:14px;font-weight:700;margin-bottom:2mm">${esc(value.company_name || "")}</div>
				<img src="${value.business_svg || ""}" alt="${esc(__("Business Barcode"))}" style="display:block;width:68mm;height:18mm;margin:2mm auto">
				<div style="font-weight:700;overflow-wrap:anywhere;margin-bottom:3mm">${esc(value.business_barcode || "")}</div>
				<div style="display:grid;grid-template-columns:1fr 1fr;gap:3mm;text-align:left;border-top:1px solid #ddd;border-bottom:1px solid #ddd;padding:2mm 0;margin-bottom:3mm">
					${detail(__("Size"), value.size)}${detail(__("Length"), `${value.roll_length ?? ""} ${value.uom || ""}`)}
					${detail(__("Type"), value.type)}${detail(__("Colour"), value.color)}
				</div>
				<div style="font-weight:700;overflow-wrap:anywhere">${esc(value.item_name || value.item_code || "")}</div>
			</div>`);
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
