const smartedge_roll_group_status_rows = [
	["Available", "available_roll_count", "available_meter"],
	["Reserved / Allocated", "allocated_roll_count", "allocated_meter"],
	["In Process", "in_process_roll_count", "in_process_meter"],
	["QC Hold", "qc_held_roll_count", "qc_held_meter"],
	["Rework", "rework_roll_count", "rework_meter"],
	["Total Physical Stock", "physical_roll_count", "total_meter"],
];

function smartedge_roll_group_number(value) {
	return Number(value || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function configure_smartedge_roll_group_labels(frm) {
	const labels = {
		finished_item: __("Item"),
		roll_size_meter: __("Roll Length (Meter)"),
		total_meter: __("Total Stock Meters"),
		available_meter: __("Available Stock Meters"),
		current_operation: __("Last Completed Operation"),
		group_status: __("Current Status"),
	};
	Object.entries(labels).forEach(([fieldname, label]) => {
		if (frm.fields_dict[fieldname]) frm.set_df_property(fieldname, "label", label);
	});
}

function hide_smartedge_roll_group_connection_create_buttons(frm) {
	const links_body = frm.dashboard?.links_area?.body;
	if (!links_body) return;

	// Roll Group Connections are traceability-only. Keep Frappe's native
	// dashboard links and counts, but do not expose create actions here.
	links_body.find(".document-link .btn-new").addClass("hidden");
}

function smartedge_roll_group_destroy_tables(wrapper) {
	const tables = wrapper.data("smartedge-roll-group-tables") || [];
	tables.forEach((table) => table?.destroy?.());
	wrapper.removeData("smartedge-roll-group-tables");
}

function smartedge_roll_group_section(wrapper, title, table_class) {
	const section = document.createElement("div");
	section.className = "se-roll-group-data-section";

	const heading = document.createElement("div");
	heading.className = "se-roll-group-data-section__title";
	heading.textContent = title;

	const table = document.createElement("div");
	table.className = `se-roll-group-datatable ${table_class || ""}`;

	if (title) section.appendChild(heading);
	section.appendChild(table);
	wrapper[0].appendChild(section);
	return table;
}

function smartedge_roll_group_datatable(wrapper, title, columns, data, options = {}) {
	const table_wrapper = smartedge_roll_group_section(wrapper, title, options.table_class);
	const table = new frappe.DataTable(table_wrapper, {
		columns,
		data,
		layout: options.layout || "fluid",
		serialNoColumn: false,
		checkboxColumn: false,
		inlineFilters: false,
		editable: false,
		dynamicRowHeight: true,
		cellHeight: 36,
		clusterize: true,
		minimumColumnWidth: 96,
		noDataMessage: __("No records available"),
		language: frappe.boot.lang,
		translations: frappe.utils.datatable.get_translations(),
	});
	if (title === __("Historical Quantities")) {
		table_wrapper.parentElement.classList.add("se-roll-group-last-summary-section");
	}

	const tables = wrapper.data("smartedge-roll-group-tables") || [];
	tables.push(table);
	wrapper.data("smartedge-roll-group-tables", tables);
}

function smartedge_roll_group_link(doctype, value) {
	if (!value) return "";
	return frappe.utils.get_form_link(
		doctype,
		value,
		true,
		frappe.utils.escape_html(String(value))
	);
}

function render_smartedge_roll_group_summary(frm) {
	const wrapper = frm.fields_dict.roll_status_summary?.$wrapper;
	if (!wrapper) return;
	smartedge_roll_group_destroy_tables(wrapper);
	wrapper.empty();
	wrapper.addClass("se-roll-group-summary");

	const rows = smartedge_roll_group_status_rows.map(([label, count_field, meter_field]) => {
		const count = Number(frm.doc[count_field] || 0);
		const meter = Number(frm.doc[meter_field] || 0);
		return [__(label), smartedge_roll_group_number(count), smartedge_roll_group_number(meter)];
	});
	const receiptRows = [
		[__("Awaiting Receipt"), smartedge_roll_group_number(frm.doc.awaiting_receipt_roll_count), smartedge_roll_group_number(frm.doc.awaiting_receipt_meter)],
		[__("Received"), smartedge_roll_group_number(frm.doc.received_roll_count), smartedge_roll_group_number(frm.doc.received_meter)],
	];
	const historical = [
		[__("Original Produced Quantity"), smartedge_roll_group_number(frm.doc.original_meter)],
		[__("Consumed Quantity"), smartedge_roll_group_number(frm.doc.consumed_meter)],
		[__("Rejected Quantity"), smartedge_roll_group_number(frm.doc.rejected_meter)],
		[__("Production Loss"), smartedge_roll_group_number(Math.max(Number(frm.doc.original_meter || 0) - Number(frm.doc.current_meter || 0), 0))],
	];

	smartedge_roll_group_datatable(wrapper, __("Current Stock"), [
		{
			name: __("Status"),
			id: "status",
			width: 260,
			minWidth: 220,
			format: (value) => value === __("Total Physical Stock")
				? `<strong>${frappe.utils.escape_html(String(value))}</strong>`
				: frappe.utils.escape_html(String(value || "")),
		},
		{ name: __("No. of Rolls"), id: "rolls", width: 150, minWidth: 120, align: "right" },
		{ name: __("Total Meters"), id: "meters", width: 170, minWidth: 140, align: "right" },
	], rows.map(([status, rolls, meters]) => ({ status, rolls, meters })), {
		layout: "fluid",
		table_class: "se-roll-group-summary-table",
	});

	smartedge_roll_group_datatable(wrapper, __("Receipt Tracking"), [
		{ name: __("Status"), id: "status", width: 260, minWidth: 220 },
		{ name: __("No. of Rolls"), id: "rolls", width: 150, minWidth: 120, align: "right" },
		{ name: __("Total Meters"), id: "meters", width: 170, minWidth: 140, align: "right" },
	], receiptRows.map(([status, rolls, meters]) => ({ status, rolls, meters })), {
		layout: "fluid",
		table_class: "se-roll-group-summary-table",
	});

	smartedge_roll_group_datatable(wrapper, __("Historical Quantities"), [
		{ name: __("Quantity"), id: "quantity", width: 320, minWidth: 260 },
		{ name: __("Meters"), id: "meters", width: 170, minWidth: 140, align: "right" },
	], historical.map(([quantity, meters]) => ({ quantity, meters })), {
		layout: "fluid",
		table_class: "se-roll-group-summary-table",
	});

	const note = document.createElement("div");
	note.className = "text-muted small se-roll-group-summary__note";
	note.textContent = __("Current stock buckets are mutually exclusive. Receipt tracking and historical quantities are reported separately.");
	wrapper[0].appendChild(note);
}

function render_smartedge_roll_group_identity(frm) {
	const wrapper = frm.fields_dict.identity_context?.$wrapper;
	if (!wrapper) return;
	if (!frm.doc.final_eb_bom_generator) {
		wrapper.empty();
		return;
	}
	wrapper.empty();
	frappe.db.get_value("Final EB BOM Generator", frm.doc.final_eb_bom_generator, "base_colour_item").then(({ message }) => {
		const value = message?.base_colour_item || __("Not specified");
		const control = frappe.ui.form.make_control({
			df: {
				fieldname: "display_base_colour",
				fieldtype: "Link",
				options: "Item",
				label: __("Base Colour"),
				read_only: 1,
			},
			parent: wrapper,
			render_input: true,
		});
		control.toggle_description(false);
		control.set_value(value);
	});
}

function render_smartedge_roll_group_batch_context(frm) {
	const wrapper = frm.fields_dict.batch_context_display?.$wrapper;
	if (!wrapper) return;
	smartedge_roll_group_destroy_tables(wrapper);
	wrapper.empty();

	let batches = [];
	try {
		batches = JSON.parse(frm.doc.batch_context || "[]");
	} catch (error) {
		batches = [];
	}
	batches = [...new Set((Array.isArray(batches) ? batches : []).filter(Boolean))];
	if (!batches.length) {
		wrapper.text(__("No applicable batch references."));
		return;
	}

	smartedge_roll_group_datatable(wrapper, "", [
		{ name: __("Batch"), id: "batch", width: 320, minWidth: 240, format: (value) => smartedge_roll_group_link("Batch", value) },
	], batches.map((batch) => ({ batch })), {
		layout: "fluid",
		table_class: "se-roll-group-batch-table",
	});
}

function render_smartedge_roll_group_rolls(frm) {
	const wrapper = frm.fields_dict.linked_rolls?.$wrapper;
	if (!wrapper || frm.is_new()) return;
	const render_token = (wrapper.data("smartedge-roll-group-render-token") || 0) + 1;
	wrapper.data("smartedge-roll-group-render-token", render_token);
	frm.layout?.sections_dict?.status_summary_section?.wrapper?.addClass("se-roll-group-summary-section");
	frm.layout?.sections_dict?.rolls_section?.wrapper?.addClass("se-roll-group-membership-section");
	wrapper.addClass("se-roll-group-membership-field");
	smartedge_roll_group_destroy_tables(wrapper);
	wrapper.empty().append($(`<div class="text-muted">${__("Loading linked physical rolls...")}</div>`));
	frappe.call({ method: "smart_edge_custom.manufacturing.grouped_roll.get_group_rolls", args: { group_name: frm.doc.name } }).then(({ message }) => {
		if (wrapper.data("smartedge-roll-group-render-token") !== render_token) return;
		smartedge_roll_group_destroy_tables(wrapper);
		wrapper.empty();
		const rows = Array.isArray(message) ? message : [];
		if (!rows.length) {
			wrapper.append($(`<div class="text-muted">${__("No physical rolls are currently linked.")}</div>`));
			return;
		}
		smartedge_roll_group_datatable(wrapper, __("Physical Roll Membership"), [
			{ name: __("Physical Roll ID"), id: "name", width: 190, minWidth: 170, format: (value) => smartedge_roll_group_link("SmartEdge Roll", value) },
			{ name: __("Physical Output ID"), id: "physical_output_id", width: 220, minWidth: 190 },
			{ name: __("Current Roll Length"), id: "current_meter_quantity", width: 170, minWidth: 150, align: "right", format: (value) => smartedge_roll_group_number(value) },
			{ name: __("Available Meters"), id: "available_meter", width: 170, minWidth: 150, align: "right", format: (value) => smartedge_roll_group_number(value) },
			{ name: __("Last Completed Operation"), id: "current_operation", width: 230, minWidth: 210, format: (value) => smartedge_roll_group_link("Operation", value) },
			{ name: __("Current Production Job"), id: "source_production_job", width: 240, minWidth: 210, format: (value) => smartedge_roll_group_link("SmartEdge Production Job", value) },
			{ name: __("Source Batch"), id: "source_batch", width: 220, minWidth: 190, format: (value) => smartedge_roll_group_link("Batch", value) },
			{ name: __("Current Status"), id: "current_status", width: 190, minWidth: 160 },
		], rows.map((row) => ({
			...row,
			current_status: row.process_status || row.qc_status || row.packing_status || "",
		})), {
			layout: "fixed",
			table_class: "se-roll-group-membership-table",
		});
	}).catch((error) => {
		if (wrapper.data("smartedge-roll-group-render-token") !== render_token) return;
		console.error("SmartEdge Roll Group membership table failed to load", error);
		wrapper.html(`<div class="text-danger">${__("Physical roll membership could not be loaded.")}</div>`);
	});
}

frappe.ui.form.on("SmartEdge Roll Group", {
	refresh(frm) {
		configure_smartedge_roll_group_labels(frm);
		render_smartedge_roll_group_summary(frm);
		render_smartedge_roll_group_identity(frm);
		render_smartedge_roll_group_batch_context(frm);
		render_smartedge_roll_group_rolls(frm);
		frappe.after_ajax(() => hide_smartedge_roll_group_connection_create_buttons(frm));
	},
	dashboard_update(frm) {
		hide_smartedge_roll_group_connection_create_buttons(frm);
	},
	after_save(frm) {
		configure_smartedge_roll_group_labels(frm);
		render_smartedge_roll_group_summary(frm);
		render_smartedge_roll_group_identity(frm);
		render_smartedge_roll_group_batch_context(frm);
		render_smartedge_roll_group_rolls(frm);
	},
});
