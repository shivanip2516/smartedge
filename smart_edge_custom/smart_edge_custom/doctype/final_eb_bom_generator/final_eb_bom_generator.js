function hide_final_eb_bom_generator_connection_create_buttons(frm) {
	frm.dashboard?.links_area?.body?.find(".document-link .btn-new").addClass("hidden");
}

function sync_final_eb_bom_generator_layout(frm) {
	const $wrapper = frm.$wrapper;
	if (!$wrapper?.length) return;

	$wrapper.addClass("smartedge-final-eb-bom-generator");
}

frappe.ui.form.on("Final EB BOM Generator", {
	setup(frm) {
		sync_final_eb_bom_generator_layout(frm);
		if (frm.is_new() && !frm.doc.stock_posting_mode) {
			frm.set_value("stock_posting_mode", "Physical WIP");
		}

		frm.set_query("finished_item", () => ({
			filters: {
				include_item_in_manufacturing: 1,
				is_fixed_asset: 0,
				disabled: 0,
			},
		}));

		frm.set_query("compound_item", () => ({ filters: { item_group: "Compounds" } }));
		frm.set_query("base_colour_item", () => ({ filters: { item_group: "Base Colour" } }));
		frm.set_query("finished_item", "multi_product_items", () => ({ filters: { include_item_in_manufacturing: 1, is_fixed_asset: 0, disabled: 0 } }));
		frm.set_query("workstation", "operation_preview", () => ({ filters: { disabled: 0 } }));

		frm.preview_debounced = frappe.utils.debounce(() => refresh_preview(frm), 450);
		frm.material_shortage_check_debounced = frappe.utils.debounce(
			() => check_material_shortage_after_user_change(frm),
			350
		);
	},

	async refresh(frm) {
		sync_final_eb_bom_generator_layout(frm);
		hide_final_eb_bom_generator_connection_create_buttons(frm);
		frappe.after_ajax(() => hide_final_eb_bom_generator_connection_create_buttons(frm));
		install_meter_display_formatters(frm);
		toggle_existing_base_roll_fields(frm);
		toggle_multi_product_fields(frm);
		toggle_product_classification_fields(frm);
		render_configurator_summary(frm);
		refresh_base_roll_stock(frm);
		frm.add_custom_button(__("Refresh Route"), () => refresh_route(frm));
		frm.add_custom_button(__("Refresh Batch Allocation"), () => refresh_preview(frm, true, true));
		await refresh_material_planning(frm);
		show_status(frm);
		update_send_to_planning_button(frm);
	},

	dashboard_update(frm) {
		hide_final_eb_bom_generator_connection_create_buttons(frm);
	},

	operation_preview_add(frm) {
		mark_operation_preview_customized(frm);
		normalize_operation_preview_sequences(frm);
	},

	operation_preview_remove(frm) {
		mark_operation_preview_customized(frm);
		normalize_operation_preview_sequences(frm);
	},

	async finished_item(frm) {
		const request_id = (frm.__finished_item_request_id || 0) + 1;
		frm.__finished_item_request_id = request_id;
		frm.__base_colour_item_user_override = false;
		toggle_product_classification_fields(frm);
		await frm.set_value("finished_bom", null);
		if (!frm.doc.finished_item) {
			await set_automatic_base_colour_item(frm, null, request_id);
			render_base_roll_stock_message(frm, __("Select a Finished Product to check Base Roll stock."));
			if (!is_weight_factor_locked(frm)) {
				await frm.set_value("weight_factor", null);
			}
			return;
		}
		await fetch_finished_item_details(frm, request_id);
		await refresh_base_roll_stock(frm);
		frm.preview_debounced();
	},

	custom_size(frm) {
		refresh_base_roll_stock(frm);
	},

	production_quantity(frm) {
		if (frm.__applying_preview) {
			return;
		}
		frm.preview_debounced();
	},

	thickness_mm(frm) {
		frm.preview_debounced();
	},

	width_mm(frm) {
		frm.preview_debounced();
	},

	weight_factor(frm) {
		frm.preview_debounced();
	},

	compound_item(frm) {
		if (!frm.__applying_preview) frm.preview_debounced();
		if (!frm.__applying_preview && !frm.__setting_automatic_material) frm.material_shortage_check_debounced?.();
	},

	compound_consumption_batches(frm) {
		frm.preview_debounced();
		if (!frm.__applying_preview) frm.material_shortage_check_debounced?.();
	},

	base_colour_item(frm) {
		if (!frm.__setting_automatic_base_colour && frm.__finished_item_fetch_pending) {
			frm.__base_colour_item_user_override = true;
		}
		if (!frm.__applying_preview) frm.preview_debounced();
		refresh_base_roll_stock(frm);
		refresh_multi_product_preview(frm);
		if (!frm.__applying_preview && !frm.__setting_automatic_base_colour) frm.material_shortage_check_debounced?.();
	},

	base_roll_production_method(frm) {
		toggle_existing_base_roll_fields(frm);
		toggle_multi_product_fields(frm);
		if (frm.__base_roll_stock_result) render_base_roll_stock(frm, frm.__base_roll_stock_result);
	},

	multi_product_items_add(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row?.finished_item && (frm.doc.multi_product_items || []).filter((item) => item.finished_item === row.finished_item).length > 1) {
			frappe.model.clear_doc(cdt, cdn);
			frappe.msgprint({ title: __("Duplicate Finished Product"), indicator: "orange", message: __("That Finished Product is already selected.") });
			return;
		}
		refresh_base_roll_stock(frm);
		refresh_multi_product_preview(frm);
	},

	multi_product_items_remove(frm) {
		frm.dirty();
		refresh_base_roll_stock(frm);
		refresh_multi_product_preview(frm);
	},

	shade_consumption_batches(frm) {
		frm.preview_debounced();
		if (!frm.__applying_preview) frm.material_shortage_check_debounced?.();
	},

	source_warehouse(frm) {
		frm.preview_debounced();
		refresh_base_roll_stock(frm);
		refresh_multi_product_preview(frm);
	},

	company(frm) {
		refresh_base_roll_stock(frm);
		refresh_multi_product_preview(frm);
	},

	printing_type(frm) {
		frm.preview_debounced();
		refresh_multi_product_preview(frm);
	},

	printing_route(frm) {
		frm.preview_debounced();
		refresh_multi_product_preview(frm);
	},

	extrusion_type(frm) {
		if (frm.doc.extrusion_type === "Wide Sheet Extrusion" && !frm.doc.slitting_requirement) {
			frm.set_value("slitting_requirement", "400 mm Wide Sheet Slitting");
		}
		frm.preview_debounced();
	},

	slitting_requirement(frm) {
		frm.preview_debounced();
		refresh_multi_product_preview(frm);
	},
});

frappe.ui.form.on("Final EB BOM Product", {
	async finished_item(frm, cdt, cdn) {
		await fetch_multi_product_row_details(frm, cdt, cdn);
	},
});

async function fetch_multi_product_row_details(frm, cdt, cdn) {
	const row = locals[cdt]?.[cdn];
	if (!row) return;

	const request_id = (row.__smartedge_finished_item_request_id || 0) + 1;
	row.__smartedge_finished_item_request_id = request_id;
	const finished_item = row.finished_item;
	const dependent_fields = [
		"finished_item_name",
		"custom_size",
		"thickness_mm",
		"width_mm",
		"weight_factor",
		"stock_uom",
	];

	if (!finished_item) {
		for (const fieldname of dependent_fields) {
			await frappe.model.set_value(cdt, cdn, fieldname, null);
		}
		frm.refresh_field("multi_product_items");
		await refresh_base_roll_stock(frm);
		await refresh_multi_product_preview(frm);
		return;
	}

	try {
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.final_bom_generator.get_finished_item_details",
			args: { finished_item },
		});
		if (
			row.__smartedge_finished_item_request_id !== request_id ||
			row.finished_item !== finished_item
		) {
			return;
		}

		const details = response.message || {};
		const values = {
			finished_item_name: details.finished_item_name || null,
			custom_size: details.custom_size || null,
			thickness_mm: details.thickness_mm ?? null,
			width_mm: details.width_mm ?? null,
			weight_factor: details.weight_factor ?? null,
			stock_uom: details.stock_uom || null,
		};
		for (const [fieldname, value] of Object.entries(values)) {
			await frappe.model.set_value(cdt, cdn, fieldname, value);
		}
		row.__smartedge_finished_item_configuration_loaded = finished_item;
		frm.refresh_field("multi_product_items");
		await refresh_base_roll_stock(frm);
		await refresh_multi_product_preview(frm);
	} catch (error) {
		if (row.__smartedge_finished_item_request_id !== request_id) return;
		row.__smartedge_finished_item_configuration_loaded = null;
		frappe.msgprint({
			title: __("Finished Product Details"),
			indicator: "red",
			message: error?.message || __("Finished Product details could not be fetched."),
		});
	}
}

frappe.ui.form.on("Final EB BOM Operation", {
	operation(frm) {
		mark_operation_preview_customized(frm);
		normalize_operation_preview_sequences(frm);
		frm.preview_debounced?.();
	},
	workstation(frm) {
		mark_operation_preview_customized(frm);
		normalize_operation_preview_sequences(frm);
		frm.preview_debounced?.();
	},
	sequence(frm) {
		mark_operation_preview_customized(frm);
		reorder_operation_preview(frm);
	},
	mandatory(frm) {
		mark_operation_preview_customized(frm);
	},
});

function install_meter_display_formatters(frm) {
	for (const fieldname of ["production_quantity", "required_production_quantity"]) {
		const field = frm.fields_dict[fieldname];
		if (!field?.df?.read_only) continue;
		field.df.precision = "0";
		field.df.formatter = (value) => format_meter(value);
		frm.refresh_field(fieldname);
	}
}

function render_base_roll_stock_message(frm, message, class_name = "text-muted") {
	const wrapper = frm.fields_dict.base_roll_stock_availability?.$wrapper;
	if (wrapper) {
		wrapper.html(`<div class="se-base-roll-stock__message ${class_name}">${frappe.utils.escape_html(message || "")}</div>`);
	}
}

function render_base_roll_stock(frm, result) {
	const wrapper = frm.fields_dict.base_roll_stock_availability?.$wrapper;
	if (!wrapper) return;
	frm.__base_roll_stock_result = result;
	const number = (value) => Number(value || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });
	const meter_unit = frappe.utils.escape_html(frm.doc.stock_uom || "Meter");
	const required = Number(frm.doc.required_production_quantity || 0);
	const available = Number(result.available_meter || 0);
	const potential = required > 0 ? Math.min(required, available) : null;
	const shortage = required > 0 ? Math.max(required - available, 0) : null;
	const existing_stock = frm.doc.base_roll_production_method === "Utilize Existing Base Roll Stock";
	const multi_stock = frm.doc.base_roll_production_method === "Utilize Multiple Base Rolls from Stock";
	const selections = read_base_roll_selection(frm, result);
	if (existing_stock) {
		const selected_meter_total = Object.values(selections).reduce((total, row) => total + Number(row.selected_meters || 0), 0);
		if (Number(frm.doc.production_quantity || 0) !== selected_meter_total) {
			frm.set_value("production_quantity", selected_meter_total);
		}
	}
	const stock_groups = Array.isArray(result.groups) ? result.groups : [];
	const has_stock = stock_groups.length > 0;
	const compatible_products = (result.compatible_finished_products || []).join(", ");
	const required_sizes = (result.required_sizes || []).join(", ");
	const show_selection_controls = existing_stock || multi_stock;
	const groups = stock_groups.map((group) => {
		const selected = selections[group.name]?.selected_roll_count || 0;
		const source_groups = (group.source_groups || []).map((source) => {
			const rolls = (source.rolls || []).map((roll) => `<li>${frappe.utils.get_form_link("SmartEdge Roll", roll.name, true, frappe.utils.escape_html(String(roll.name || "")))} — ${number(roll.meter)} ${__("Meter")}</li>`).join("");
			const source_link = frappe.utils.get_form_link("SmartEdge Roll Group", source.name, true, frappe.utils.escape_html(String(source.name || "")));
			const job_link = source.source_production_job ? ` — ${frappe.utils.get_form_link("SmartEdge Production Job", source.source_production_job, true, frappe.utils.escape_html(String(source.source_production_job)))}` : "";
			return `<li><strong>${source_link}</strong>${job_link}<ul>${rolls || `<li>${__("No eligible physical rolls")}</li>`}</ul></li>`;
		}).join("");
		const item_codes = [...new Set((group.source_groups || []).map((source) => source.finished_item).filter(Boolean))];
		const item_label = item_codes.map((item) => frappe.utils.get_form_link("Item", item, true, frappe.utils.escape_html(String(item)))).join(", ") || "—";
		return `<tr data-roll-length="${frappe.utils.escape_html(group.name)}"><td>${frappe.utils.escape_html(required_sizes || frm.doc.custom_size || "—")}</td><td>${item_label}</td><td class="text-right">${number(group.roll_size_meter)} ${__("Meter")}</td><td class="text-right">${number(group.available_roll_count)}</td><td class="text-right">${number(group.available_meter)} ${meter_unit}</td>${show_selection_controls ? `<td><input type="number" min="0" max="${Number(group.available_roll_count)}" step="1" inputmode="numeric" aria-label="${frappe.utils.escape_html(__("Rolls to Utilize"))}" class="form-control input-sm se-base-roll-selection-count" data-roll-length="${frappe.utils.escape_html(group.name)}" value="${selected}"></td><td class="text-right se-base-roll-selected-meters">${number(group.roll_size_meter * selected)} ${meter_unit}</td><td class="text-right se-base-roll-remaining-rolls">${number(Number(group.available_roll_count) - selected)}</td>` : ""}<td><details class="se-base-roll-stock__details"><summary>${__("View details")}</summary><ul>${source_groups || `<li>${__("No source details")}</li>`}</ul></details></td></tr>`;
	}).join("");
	const quantity_rows = required > 0 ? `<div class="se-base-roll-stock__secondary-metrics"><div><span>${__("Required Production Quantity")}</span><strong>${number(required)} ${meter_unit}</strong></div><div><span>${__("Potentially Usable Stock")}</span><strong>${number(potential)} ${meter_unit}</strong></div><div><span>${__("Shortage Quantity")}</span><strong>${number(shortage)} ${meter_unit}</strong></div></div>` : "";
	const message = result.message || "";
	update_base_roll_production_method(frm, available > 0);
	const selection_headers = show_selection_controls ? `<th>${__("Rolls to Utilize")} ✎</th><th class="text-right">${__("Calculated Input Meter")}</th><th class="text-right">${__("Remaining Rolls")}</th>` : "";
	const total_colspan = 3;
	const selected_roll_total = Object.values(selections).reduce((total, row) => total + Number(row.selected_roll_count || 0), 0);
	const selected_meter_total = Object.values(selections).reduce((total, row) => total + Number(row.selected_meters || 0), 0);
	const remaining_roll_total = Math.max(Number(result.available_roll_count || 0) - selected_roll_total, 0);
	const multi_instruction = multi_stock ? `<div class="se-base-roll-selection__instruction text-muted small">${__("Enter the number of Rolls to utilize in the highlighted column. Assign the selected Rolls to a Finished Product below.")}</div>` : "";
	wrapper.html(`<div class="se-base-roll-stock"><div class="se-base-roll-stock__header"><div><h4>${__("Base Roll Stock Availability")}</h4>${has_stock ? `<span class="se-base-roll-stock__availability"><span class="indicator-pill green">${__("Available")}</span></span>` : ""}</div></div>${compatible_products ? `<div class="text-muted small">${__("Compatible Finished Products")}: ${frappe.utils.escape_html(compatible_products)} · ${__("Sizes")}: ${frappe.utils.escape_html(required_sizes)}</div>` : ""}<div class="se-base-roll-stock__metrics"><div><span>${__("Total Available Rolls")}</span><strong>${number(result.available_roll_count)} <small>${__("Rolls")}</small></strong></div><div><span>${__("Total Available Meters")}</span><strong>${number(available)} <small>${meter_unit}</small></strong></div></div>${has_stock ? `${quantity_rows}${multi_instruction}<div class="table-responsive"><table class="table table-bordered table-hover se-base-roll-selection-table"><thead><tr><th>${__("Finished Product / Size")}</th><th>${__("Base Roll Item")}</th><th class="text-right">${__("Roll Length")}</th><th class="text-right">${__("Available Rolls")}</th><th class="text-right">${__("Available Meter")}</th>${selection_headers}<th>${__("Source Details")}</th></tr></thead><tbody>${groups}</tbody><tfoot><tr><th colspan="${total_colspan}" class="text-right">${__("Available Total")}</th><th class="text-right">${number(result.available_roll_count)}</th><th class="text-right">${number(available)} ${meter_unit}</th>${show_selection_controls ? "<th colspan=\"3\"></th>" : ""}<th></th></tr></tfoot></table></div>${multi_stock ? `${render_multi_product_allocations(frm, stock_groups)}<div class="se-multi-product-preview"></div>` : ""}<div class="se-base-roll-selection__totals"></div>${message ? `<div class="se-base-roll-stock__message text-muted">${frappe.utils.escape_html(message)}</div>` : ""}` : `<div class="se-base-roll-stock__empty-state"><span class="se-base-roll-stock__empty-icon">${frappe.utils.icon("search", "md")}</span><strong>${__("No compatible Base Roll stock available")}</strong><span>${__("No existing rolls match the selected Size and Base Colour.")}</span></div>`}<div class="se-base-roll-stock__info"><span>${frappe.utils.icon("info", "sm")}</span><span>${__("Informational only. Rolls are not reserved or consumed until production planning.")}</span></div></div>`);
	if (show_selection_controls) {
		const footer = wrapper.find(".se-base-roll-selection-table tfoot tr");
		footer.find("th").eq(3).replaceWith(`<th class="text-right">${number(selected_roll_total)}</th><th class="text-right">${number(selected_meter_total)} ${meter_unit}</th><th class="text-right">${number(remaining_roll_total)}</th>`);
	}
	wrapper.find(".se-base-roll-stock__header h4").text(__("Available Stock"));
	bind_base_roll_selection(frm);
}

function render_multi_product_allocations(frm, stock_groups) {
	let payload = {};
	try { payload = frm.doc.base_roll_selection ? JSON.parse(frm.doc.base_roll_selection || "{}") : {}; } catch (error) { payload = {}; }
	const allocations = payload.product_allocations || [];
	const lengths = stock_groups.map((group) => Number(group.roll_size_meter));
	const rows = (frm.doc.multi_product_items || []).map((product) => {
		const product_key = product.name || product.finished_item;
		const cells = lengths.map((length) => {
			const allocation = allocations.find((row) => row.product_row === product_key && Number(row.roll_length) === length);
			return `<td><input type="number" min="0" step="1" inputmode="numeric" class="form-control input-sm se-multi-product-allocation-count" data-product-row="${frappe.utils.escape_html(product_key)}" data-roll-length="${length}" value="${Number(allocation?.selected_roll_count || 0)}" aria-label="${frappe.utils.escape_html(__("Rolls for {0}", [product.finished_item]))}"></td>`;
		}).join("");
		const summary = allocations.filter((row) => row.product_row === product_key).reduce((total, row) => total + Number(row.selected_meters || 0), 0);
		return `<tr><td>${frappe.utils.get_form_link("Item", product.finished_item, true, frappe.utils.escape_html(String(product.finished_item || "—")))}</td><td>${frappe.utils.escape_html(product.custom_size || "—")}</td>${cells}<td class="text-right se-multi-product-selected-meters">${summary.toLocaleString()} ${__("Meter")}</td></tr>`;
	}).join("");
	return `<div class="se-multi-product-allocation"><div class="se-multi-product-allocation__heading"><strong>${__("Product-wise Roll Allocation")}</strong><span class="text-muted small">${__("Assign each selected Roll to a specific Finished Product.")}</span></div><div class="table-responsive"><table class="table table-bordered table-hover"><thead><tr><th>${__("Finished Product")}</th><th>${__("Size")}</th>${lengths.map((length) => `<th class="text-right">${length.toLocaleString()} ${__("Meter Rolls")}</th>`).join("")}<th class="text-right">${__("Selected Input Meter")}</th></tr></thead><tbody>${rows || `<tr><td colspan="${lengths.length + 3}" class="text-muted">${__("Select Finished Products first.")}</td></tr>`}</tbody></table></div></div>`;
}

function render_multi_product_preview(frm, preview = null, message = "") {
	const wrapper = frm.fields_dict.base_roll_stock_availability?.$wrapper?.find(".se-multi-product-preview");
	if (!wrapper?.length) return;
	if (message) {
		wrapper.html(`<div class="text-warning small">${frappe.utils.escape_html(message)}</div>`);
		return;
	}
	const rows = (preview?.products || []).map((row) => `<tr><td>${frappe.utils.get_form_link("Item", row.finished_item, true, frappe.utils.escape_html(String(row.finished_item || "—")))}</td><td class="text-right">${Number(row.selected_rolls || 0).toLocaleString()}</td><td class="text-right">${Number(row.selected_meters || 0).toLocaleString()} ${__("Meter")}</td><td class="text-right">${Number(row.input_weight_kg || 0).toLocaleString(undefined, { maximumFractionDigits: 3 })} Kg</td></tr>`).join("");
	if (!rows) {
		wrapper.empty();
		return;
	}
	const materials = (preview.consolidated_materials || []).map((row) => `<tr><td>${frappe.utils.escape_html(row.item_code || "—")}</td><td>${frappe.utils.escape_html(row.uom || "—")}</td><td class="text-right">${Number(row.total_quantity || 0).toLocaleString(undefined, { maximumFractionDigits: 6 })}</td><td>${frappe.utils.escape_html((row.products || []).map((item) => item.finished_item).join(", ") || "—")}</td></tr>`).join("");
	wrapper.html(`<div class="se-multi-product-preview__heading"><strong>${__("Product-wise Quantity and BOM Preview")}</strong><span class="text-muted small">${frappe.utils.escape_html(preview.note || __("Preview only; no stock is reserved."))}</span></div><div class="table-responsive"><table class="table table-bordered table-sm"><thead><tr><th>${__("Finished Product")}</th><th class="text-right">${__("Selected Rolls")}</th><th class="text-right">${__("Selected Input Meter")}</th><th class="text-right">${__("Input Weight")}</th></tr></thead><tbody>${rows}</tbody></table></div>${materials ? `<div class="se-multi-product-preview__materials"><strong>${__("Consolidated Downstream Material Requirements")}</strong><div class="table-responsive"><table class="table table-bordered table-sm"><thead><tr><th>${__("Material")}</th><th>${__("UOM")}</th><th class="text-right">${__("Required Quantity")}</th><th>${__("Product Attribution")}</th></tr></thead><tbody>${materials}</tbody></table></div></div>` : ""}`);
}

async function refresh_multi_product_preview(frm) {
	if (frm.doc.base_roll_production_method !== "Utilize Multiple Base Rolls from Stock") {
		render_multi_product_route_preview(frm, null);
		render_multi_product_production_summary(frm, null);
		return;
	}
	let payload = {};
	try { payload = frm.doc.base_roll_selection ? JSON.parse(frm.doc.base_roll_selection || "{}") : {}; } catch (error) { payload = {}; }
	if (!(payload.product_allocations || []).some((row) => Number(row.selected_roll_count || 0) > 0)) {
		render_multi_product_preview(frm);
		render_multi_product_route_preview(frm, null, __("Select Base Rolls to prepare product-wise routes."));
		render_multi_product_production_summary(frm, null, __("Select Base Rolls to prepare the consolidated production summary."));
		return;
	}
	const request_id = (frm.__multi_product_preview_request_id || 0) + 1;
	frm.__multi_product_preview_request_id = request_id;
	try {
		const response = await frappe.call({ method: "smart_edge_custom.manufacturing.final_bom_generator.calculate_multi_product_preview", args: { source: JSON.stringify(frm.doc) } });
		if (request_id === frm.__multi_product_preview_request_id) {
			const preview = response.message || {};
			render_multi_product_preview(frm, preview);
			render_multi_product_route_preview(frm, preview);
			render_multi_product_production_summary(frm, preview);
		}
	} catch (error) {
		if (request_id === frm.__multi_product_preview_request_id) {
			const message = error?.message || __("Product-wise selection could not be validated.");
			render_multi_product_preview(frm, null, message);
			render_multi_product_route_preview(frm, null, message);
			render_multi_product_production_summary(frm, null, message);
		}
	}
}

function make_multi_product_filter(parent, frm, products, on_change) {
	const option_keys = [__("All Finished Products")].concat((products || []).map((row) => row.finished_item));
	const control = frappe.ui.form.make_control({
		parent,
		df: { fieldtype: "Select", fieldname: "multi_product_route_filter", label: __("Finished Product") },
		render_input: true,
	});
	control.df.options = option_keys.join("\n");
	control.refresh();
	control.set_value(frm.__multi_product_route_filter || __("All Finished Products"));
	control.$input.on("change", () => {
		frm.__multi_product_route_filter = control.get_value() || __("All Finished Products");
		on_change(frm.__multi_product_route_filter);
	});
	return control;
}

function destroy_multi_product_datatable(wrapper) {
	if (wrapper?.__smartedge_datatable?.destroy) wrapper.__smartedge_datatable.destroy();
	if (wrapper) wrapper.__smartedge_datatable = null;
}

function render_multi_product_route_preview(frm, preview = null, message = "") {
	const wrapper = frm.fields_dict.multi_product_route_preview?.$wrapper;
	if (!wrapper) return;
	if (!preview) {
		wrapper.empty();
		return;
	}
	const mount = $("<div class='smartedge-multi-route-preview'></div>").appendTo(wrapper.empty());
	const filter_mount = $("<div class='smartedge-multi-route-filter mb-3'></div>").appendTo(mount);
	const table_mount = $("<div class='smartedge-multi-route-table'></div>").appendTo(mount);
	const products = preview.product_previews || [];
	const render_table = (filter) => {
	const selected = filter === __("All Finished Products") ? products : products.filter((row) => row.finished_item === filter);
		const data = [];
		selected.forEach((product) => (product.operations || []).forEach((operation) => data.push([
			product.finished_item || "—", product.custom_size || "—", product.selected_rolls || 0,
			product.selected_meters || 0, operation.sequence || "—", operation.operation || "—",
			operation.workstation || "—", product.route || "—", product.starting_operation || "—",
		])));
		destroy_multi_product_datatable(table_mount.get(0));
		if (!data.length) {
			table_mount.html(`<div class='text-muted'>${frappe.utils.escape_html(message || __("No downstream operations are available for the current selection."))}</div>`);
			return;
		}
		const datatable = new frappe.DataTable(table_mount.get(0), {
			columns: [
				{ name: __("Finished Product"), width: 180 }, { name: __("Size"), width: 100 },
				{ name: __("Selected Rolls"), width: 110 }, { name: __("Input Meters"), width: 120 },
				{ name: __("Seq"), width: 55 }, { name: __("Operation"), width: 190 },
				{ name: __("Workstation"), width: 150 }, { name: __("Route"), width: 180 },
				{ name: __("Starting Operation"), width: 180 },
			], data, layout: "fluid", serialNoColumn: false, checkboxColumn: false, cellHeight: 35,
		});
		table_mount.get(0).__smartedge_datatable = datatable;
	};
	make_multi_product_filter(filter_mount.get(0), frm, products, render_table);
	if (preview.readiness?.issues?.length) {
		$("<div class='text-warning small mb-3'></div>").text(preview.readiness.issues.map((row) => `${row.finished_item || ""}: ${row.message || row}`).join(" • ")).prependTo(mount);
	}
	render_table(frm.__multi_product_route_filter || __("All Finished Products"));
}

function render_multi_product_production_summary(frm, preview = null, message = "") {
	const wrapper = frm.fields_dict.multi_product_production_summary?.$wrapper;
	if (!wrapper) return;
	if (!preview) {
		wrapper.empty();
		return;
	}
	const totals = preview.stock_summary || {};
	const products = preview.product_previews || [];
	const html = $("<div class='smartedge-multi-production-summary'></div>").appendTo(wrapper.empty());
	const context = $("<div class='smartedge-multi-summary-context mb-3'></div>").appendTo(html);
	[
		[__("Production Method"), frm.doc.base_roll_production_method], [__("Base Colour"), frm.doc.base_colour_item],
		[__("Company"), frm.doc.company], [__("Source Warehouse"), frm.doc.source_warehouse],
		[__("Finished Products"), products.length], [__("Selected Rolls"), preview.total_selected_rolls || 0],
		[__("Selected Input Meters"), preview.total_selected_meters || 0], [__("Available Rolls Remaining"), totals.remaining_roll_count || 0],
		[__("Available Meters Remaining"), totals.remaining_meter || 0],
	].forEach(([label, value]) => $("<div class='smartedge-summary-card'></div>").append($(`<div class='smartedge-summary-label'></div>`).text(label), $(`<div class='smartedge-summary-value'></div>`).text(value || value === 0 ? value : "—")).appendTo(context));
	const product_mount = $("<div class='smartedge-multi-summary-products mb-3'></div>").appendTo(html);
	const release_rows = Object.fromEntries((frm.doc.multi_product_items || []).map((row) => [String(row.name || row.finished_item), row]));
	const product_data = products.map((row) => {
		const release = release_rows[String(row.product_row || row.finished_item)] || {};
		return [row.finished_item || "—", row.finished_item_name || "—", row.custom_size || "—", row.selected_rolls || 0, row.selected_meters || 0, (row.operations || []).map((operation) => operation.operation).join(", ") || "—", row.ready ? __("Ready") : __("Needs attention"), release.linked_production || __("Not released")];
	});
	const product_table = new frappe.DataTable(product_mount.get(0), { columns: [__("Finished Product"), __("Item Name"), __("Size"), __("Selected Rolls"), __("Input Meters"), __("Applicable Operations"), __("Readiness"), __("Generated Production")].map((name) => ({ name, width: 150 })), data: product_data, layout: "fluid", serialNoColumn: false, checkboxColumn: false, cellHeight: 35 });
	product_mount.get(0).__smartedge_datatable = product_table;
	if (preview.consolidated_operations?.length) {
		const operation_mount = $("<div class='smartedge-multi-summary-operations mb-3'></div>").appendTo(html);
		const operation_data = preview.consolidated_operations.map((row) => [row.sequence || "—", row.operation || "—", row.workstation || "—", (row.products || []).map((item) => `${item.finished_item} (${item.selected_rolls || 0} / ${item.selected_meters || 0} m)`).join(", "), row.route || "—"]);
		const operation_table = new frappe.DataTable(operation_mount.get(0), { columns: [__("Seq"), __("Operation"), __("Workstation"), __("Product-wise Rolls / Meters"), __("Route")].map((name) => ({ name, width: 170 })), data: operation_data, layout: "fluid", serialNoColumn: false, checkboxColumn: false, cellHeight: 35 });
		operation_mount.get(0).__smartedge_datatable = operation_table;
	}
	if (preview.consolidated_materials?.length) {
		const material_mount = $("<div class='smartedge-multi-summary-materials'></div>").appendTo(html);
		const material_data = preview.consolidated_materials.map((row) => [row.item_code || "—", row.uom || "—", row.total_quantity || 0, (row.products || []).map((item) => item.finished_item).join(", ") || "—"]);
		const material_table = new frappe.DataTable(material_mount.get(0), { columns: [__("Material"), __("UOM"), __("Required Quantity"), __("Product Attribution")].map((name) => ({ name, width: 170 })), data: material_data, layout: "fluid", serialNoColumn: false, checkboxColumn: false, cellHeight: 35 });
		material_mount.get(0).__smartedge_datatable = material_table;
	}
	if (preview.readiness?.issues?.length) $("<div class='text-warning small mt-3'></div>").text(preview.readiness.issues.map((row) => `${row.finished_item || ""}: ${row.message || row}`).join(" • ")).appendTo(html);
	else $("<div class='text-success small mt-3'></div>").text(__("All selected products passed the available preview checks. No reservations or manufacturing transactions were created.")).appendTo(html);
}

function read_base_roll_selection(frm, result = null) {
	try {
		const value = frm.doc.base_roll_selection ? JSON.parse(frm.doc.base_roll_selection) : {};
		const rows = value.groups || [];
		if (!result) return Object.fromEntries(rows.map((row) => [row.roll_length ? `ROLL-LENGTH-${row.roll_length}` : row.roll_group, row]));
		return Object.fromEntries((result.groups || []).map((group) => {
			const matching = rows.filter((row) => Number(row.roll_length) === Number(group.roll_size_meter) || (group.source_groups || []).some((source) => source.name === row.roll_group));
			const selected_roll_count = matching.reduce((total, row) => total + Number(row.selected_roll_count || 0), 0);
			return [group.name, { roll_length: Number(group.roll_size_meter), selected_roll_count, selected_meters: selected_roll_count * Number(group.roll_size_meter) }];
		}));
	} catch (error) {
		return {};
	}
}

function write_base_roll_selection(frm, selections, product_allocations = null) {
	const groups = Object.values(selections).filter((row) => Number(row.selected_roll_count) > 0).map((row) => ({
		roll_length: Number(row.roll_length || 0),
		selected_roll_count: Number(row.selected_roll_count || 0),
		selected_meters: Number(row.selected_meters || 0),
	}));
	const total_selected_meters = groups.reduce((total, row) => total + row.selected_meters, 0);
	let current = {};
	try { current = frm.doc.base_roll_selection ? JSON.parse(frm.doc.base_roll_selection || "{}") : {}; } catch (error) { current = {}; }
	frm.set_value("base_roll_selection", JSON.stringify({
		...current,
		custom_size: frm.doc.custom_size,
		base_colour_item: frm.doc.base_colour_item,
		groups,
		product_allocations: product_allocations ?? current.product_allocations ?? [],
		total_selected_rolls: groups.reduce((total, row) => total + row.selected_roll_count, 0),
		total_selected_meters,
	}));
	if (["Utilize Existing Base Roll Stock", "Utilize Multiple Base Rolls from Stock"].includes(frm.doc.base_roll_production_method) && Number(frm.doc.production_quantity || 0) !== total_selected_meters) {
		frm.set_value("production_quantity", total_selected_meters);
	}
}

function render_base_roll_selection_totals(frm, selections) {
	const wrapper = frm.fields_dict.base_roll_stock_availability?.$wrapper;
	const result = frm.__base_roll_stock_result || {};
	const total_selected_rolls = Object.values(selections).reduce((total, row) => total + Number(row.selected_roll_count || 0), 0);
	const total_selected_meters = Object.values(selections).reduce((total, row) => total + Number(row.selected_meters || 0), 0);
	const total_available_meters = Number(result.available_meter || 0);
	const total_available_rolls = Number(result.available_roll_count || 0);
	const required = Number(frm.doc.required_production_quantity || 0);
	const excess = required > 0 ? Math.max(total_selected_meters - required, 0) : 0;
	const totals = wrapper?.find(".se-base-roll-selection__totals");
	if (!totals?.length) return;
	totals.html(`<div class="se-base-roll-stock__metrics se-base-roll-selection__metrics"><div><span>${__("Total Available Rolls")}</span><strong>${total_available_rolls.toLocaleString()}</strong></div><div><span>${__("Total Available Meters")}</span><strong>${total_available_meters.toLocaleString()}</strong></div><div><span>${__("Total Selected Rolls")}</span><strong>${total_selected_rolls.toLocaleString()}</strong></div><div><span>${__("Total Selected Meters")}</span><strong>${total_selected_meters.toLocaleString()}</strong></div><div><span>${__("Unselected Available Meters")}</span><strong>${Math.max(total_available_meters - total_selected_meters, 0).toLocaleString()}</strong></div>${required > 0 ? `<div><span>${__("Remaining Requirement")}</span><strong>${Math.max(required - total_selected_meters, 0).toLocaleString()}</strong></div><div class="${excess > 0 ? "text-warning" : ""}"><span>${__("Excess Selected Quantity")}</span><strong>${excess.toLocaleString()}</strong></div>` : ""}</div>`);
	const metrics = totals.find(".se-base-roll-selection__metrics");
	totals.prepend(`<div class="se-base-roll-selection__summary-title">${__("Stock Utilization Summary")}</div>`);
	if (required > 0) {
		const extra = metrics.children().slice(5).detach();
		if (extra.length) metrics.after($(`<div class="se-base-roll-stock__secondary-metrics se-base-roll-selection__extra-metrics"></div>`).append(extra));
	}
}

function bind_base_roll_selection(frm) {
	const wrapper = frm.fields_dict.base_roll_stock_availability?.$wrapper;
	if (!wrapper) return;
	const result = frm.__base_roll_stock_result || {};
	const selections = read_base_roll_selection(frm, result);
	const valid_groups = new Set((result.groups || []).map((row) => row.name));
	let stale_selection_removed = false;
	Object.keys(selections).forEach((name) => {
		if (!valid_groups.has(name)) {
			delete selections[name];
			stale_selection_removed = true;
		}
	});
	if (stale_selection_removed) write_base_roll_selection(frm, selections);
	wrapper.find(".se-base-roll-selection-count").on("input", function () {
		const input = $(this);
		const group = (result.groups || []).find((row) => row.name === input.data("roll-length"));
		const raw = input.val();
		const count = Number(raw);
		const invalid = raw !== "" && (!Number.isInteger(count) || count < 0 || count > Number(group?.available_roll_count || 0));
		input.toggleClass("is-invalid", invalid);
		if (invalid) return;
		const selected_roll_count = count || 0;
		if (selected_roll_count) {
			selections[group.name] = { roll_length: Number(group.roll_size_meter || 0), selected_roll_count, selected_meters: selected_roll_count * Number(group.roll_size_meter || 0) };
		} else {
			delete selections[group.name];
		}
		input.closest("tr").find(".se-base-roll-selected-meters").text((selected_roll_count * Number(group.roll_size_meter || 0)).toLocaleString());
		input.closest("tr").find(".se-base-roll-remaining-rolls").text((Number(group?.available_roll_count || 0) - selected_roll_count).toLocaleString());
		write_base_roll_selection(frm, selections);
		render_base_roll_selection_totals(frm, selections);
	});
	if (frm.doc.base_roll_production_method === "Utilize Multiple Base Rolls from Stock") {
		wrapper.find(".se-multi-product-allocation-count").on("input", function () {
			const input = $(this);
			const product_row = String(input.data("product-row"));
			const roll_length = Number(input.data("roll-length"));
			const count = Number(input.val());
			const group = (result.groups || []).find((row) => Number(row.roll_size_meter) === roll_length);
			let payload = {};
			try { payload = JSON.parse(frm.doc.base_roll_selection || "{}"); } catch (error) { payload = {}; }
			const allocations = payload.product_allocations || [];
			const invalid = input.val() !== "" && (!Number.isInteger(count) || count < 0 || count > Number(group?.available_roll_count || 0));
			input.toggleClass("is-invalid", invalid);
			if (invalid) return;
			const existing = allocations.find((row) => row.product_row === product_row && Number(row.roll_length) === roll_length);
			if (existing) {
				existing.selected_roll_count = count || 0;
				existing.selected_meters = (count || 0) * roll_length;
			} else if (count > 0) {
				allocations.push({ product_row, roll_length, selected_roll_count: count, selected_meters: count * roll_length });
			}
			const totals = {};
			allocations.forEach((row) => { totals[row.roll_length] = (totals[row.roll_length] || 0) + Number(row.selected_roll_count || 0); });
			const selections = Object.fromEntries((result.groups || []).map((row) => [row.name, { roll_length: Number(row.roll_size_meter), selected_roll_count: totals[row.roll_size_meter] || 0, selected_meters: (totals[row.roll_size_meter] || 0) * Number(row.roll_size_meter) }]));
			write_base_roll_selection(frm, selections, allocations.filter((row) => Number(row.selected_roll_count || 0) > 0));
			render_base_roll_selection_totals(frm, selections);
			refresh_multi_product_preview(frm);
			const product_total = allocations.filter((row) => row.product_row === product_row).reduce((sum, row) => sum + Number(row.selected_meters || 0), 0);
			input.closest("tr").find(".se-multi-product-selected-meters").text(`${product_total.toLocaleString()} ${__("Meter")}`);
		});
		refresh_multi_product_preview(frm);
	}
	render_base_roll_selection_totals(frm, selections);
}

function update_base_roll_production_method(frm, has_stock) {
	const field = frm.fields_dict.base_roll_production_method;
	if (!field) return;
	// Method availability is configuration, not a stock-result filter. Keep all
	// supported choices available before and after product/material selection;
	// stock eligibility is reported by the availability section and validated at
	// planning time.
	const options = [
		__("Plan Fresh Production"),
		__("Utilize Existing Base Roll Stock"),
		__("Utilize Multiple Base Rolls from Stock"),
	].join("\n");
	if (field.df.options !== options) {
		frm.set_df_property("base_roll_production_method", "options", options);
	}
}

function toggle_existing_base_roll_fields(frm) {
	const existing_stock = ["Utilize Existing Base Roll Stock", "Utilize Multiple Base Rolls from Stock"].includes(frm.doc.base_roll_production_method);
	const fields = [
		"compound_item",
		"compound_consumption_batches",
		"shade_consumption_batches",
		"material_weight_status",
		"material_weight_difference_kg_per_meter",
		"allow_weight_mismatch",
		"compound_batch_allocations",
		"shade_batch_allocations",
	];
	for (const fieldname of fields) {
		frm.toggle_display(fieldname, !existing_stock);
		if (frm.fields_dict[fieldname]) {
			frm.toggle_enable(fieldname, !existing_stock);
		}
	}
	frm.toggle_display("base_roll_stock_section", true);
}

function toggle_multi_product_fields(frm) {
	const multi = frm.doc.base_roll_production_method === "Utilize Multiple Base Rolls from Stock";
	const single_product_fields = [
		"finished_item", "finished_bom", "finished_item_name", "custom_size", "production_quantity",
		"required_production_quantity", "stock_uom", "weight_factor", "thickness_mm", "width_mm",
		"weight_per_meter_gm", "weight_per_meter_kg", "total_eb_weight_kg", "custom_product_type_design_category",
		"custom_type_finish", "custom_type_short_code", "custom_customer_order_code", "item_group",
	];
	for (const fieldname of single_product_fields) frm.toggle_display(fieldname, !multi);
	frm.toggle_display("multi_product_items", multi);
	// In multi-product mode compound_item is hidden. Collapse its associated
	// column break so Base Colour and Source Warehouse form the first balanced
	// two-column row in Material Selection.
	frm.toggle_display("components_col_2", !multi);
	if (multi) {
		frm.toggle_display("base_roll_stock_availability", true);
		frm.toggle_display("base_roll_selection", false);
	} else {
		frm.toggle_display("base_roll_stock_availability", true);
	}
}

function toggle_product_classification_fields(frm) {
	const multi = frm.doc.base_roll_production_method === "Utilize Multiple Base Rolls from Stock";
	const has_finished_item = Boolean(frm.doc.finished_item);
	const show_single_product_details = !multi && has_finished_item;

	const dependent_fields = [
		"finished_item_name",
		"finished_bom",
		"custom_product_category",
		"custom_product_type_design_category",
		"custom_type_finish",
		"custom_size",
		"thickness_mm",
		"width_mm",
		"custom_base_colour",
		"stock_uom",
		"item_group",
		"custom_type_short_code",
		"custom_customer_order_code",
		"weight_factor",
		"weight_per_meter_gm",
		"weight_per_meter_kg",
	];

	for (const fieldname of dependent_fields) {
		const show_field = fieldname === "custom_base_colour"
			? multi || show_single_product_details
			: show_single_product_details;
		frm.toggle_display(fieldname, show_field);
	}

	// These breaks only support the consolidated Product Classification grid. Hide
	// them with the dependent controls while the single-product form is empty so
	// the initial state contains no blank rows or columns.
	const product_layout_breaks = [
		"finished_product_identity_col_2",
		"finished_product_identity_row",
		"fp_col_2",
		"finished_product_classification_col_3",
		"finished_product_dimensions_row",
		"finished_product_dimensions_col_2",
		"finished_product_dimensions_col_3",
		"finished_product_additional_row",
		"finished_product_additional_col_2",
		"finished_product_additional_col_3",
		"finished_product_reference_row",
		"finished_product_reference_col_2",
		"production_quantity_row_2",
		"production_weight_col_2",
		"production_weight_col_3",
	];

	for (const fieldname of product_layout_breaks) {
		frm.toggle_display(fieldname, multi || show_single_product_details);
	}
}

async function refresh_base_roll_stock(frm) {
	const wrapper = frm.fields_dict.base_roll_stock_availability?.$wrapper;
	if (!wrapper) return;
	const multi = frm.doc.base_roll_production_method === "Utilize Multiple Base Rolls from Stock";
	const selected_finished_items = multi ? (frm.doc.multi_product_items || []).map((row) => row.finished_item).filter(Boolean) : [];
	const size = frm.doc.custom_size;
	const base_colour_item = frm.doc.base_colour_item;
	const request_id = (frm.__base_roll_stock_request_id || 0) + 1;
	frm.__base_roll_stock_request_id = request_id;
	if (!multi && !frm.doc.finished_item) {
		update_base_roll_production_method(frm, false);
		render_base_roll_stock_message(frm, __("Select a Finished Product to check Base Roll stock."));
		return;
	}
	if (multi && !selected_finished_items.length) {
		update_base_roll_production_method(frm, false);
		render_base_roll_stock_message(frm, __("Select at least one Finished Product to check Base Roll stock."));
		return;
	}
	if (!multi && (!size || !base_colour_item)) {
		update_base_roll_production_method(frm, false);
		render_base_roll_stock_message(frm, __("Size and Base Colour are required to check Base Roll stock."), "text-warning");
		return;
	}
	render_base_roll_stock_message(frm, __("Checking compatible Base Roll stock..."));
	try {
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.grouped_roll.get_base_roll_stock_availability",
			args: {
				// In multi-product mode the backend derives the complete size set
				// from the selected Finished Product items.  Never use the hidden
				// single-product size as a filter for that workflow.
				custom_size: multi ? null : size,
				base_colour_item,
				selected_finished_items,
				company: frm.doc.company,
				source_warehouse: frm.doc.source_warehouse,
			},
		});
		if (request_id !== frm.__base_roll_stock_request_id) return;
		render_base_roll_stock(frm, response.message || { available_roll_count: 0, available_meter: 0, groups: [] });
	} catch (error) {
		if (request_id === frm.__base_roll_stock_request_id) {
			render_base_roll_stock_message(frm, __("Base Roll stock could not be checked. Please retry."), "text-danger");
		}
	}
}

async function fetch_finished_item_details(frm, request_id) {
	if (!frm.doc.finished_item) {
		return;
	}
	const finished_item = frm.doc.finished_item;
	frm.__finished_item_fetch_pending = true;

	try {
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.final_bom_generator.get_finished_item_details",
			args: { finished_item },
		});

		if (
			request_id !== frm.__finished_item_request_id ||
			frm.doc.finished_item !== finished_item
		) {
			return;
		}

		const details = response.message || {};
		const fields = [
			"finished_item_name",
			"item_group",
			"stock_uom",
			"custom_size",
			"custom_base_colour",
			"custom_product_category",
			"custom_product_type_design_category",
			"custom_type_finish",
			"custom_type_short_code",
			"custom_customer_order_code",
			"thickness_mm",
			"width_mm",
			"printing_type",
			"printing_route",
			"extrusion_type",
			"slitting_requirement",
			"source_warehouse",
		];

		for (const fieldname of fields) {
			if (details[fieldname] !== undefined && details[fieldname] !== null && details[fieldname] !== "") {
				if (
					["source_warehouse", "printing_route", "extrusion_type", "slitting_requirement"].includes(fieldname) &&
					frm.doc[fieldname]
				) {
					continue;
				}
				await frm.set_value(fieldname, details[fieldname]);
			}
		}

		if (
			details.weight_factor !== undefined &&
			details.weight_factor !== null &&
			!is_weight_factor_locked(frm)
		) {
			await frm.set_value("weight_factor", details.weight_factor);
		}

		if (!frm.__base_colour_item_user_override) {
			await set_automatic_base_colour_item(frm, details.base_colour_item || null, request_id);
		}
	} finally {
		if (request_id === frm.__finished_item_request_id) {
			frm.__finished_item_fetch_pending = false;
		}
	}
}

async function set_automatic_base_colour_item(frm, value, request_id) {
	if (
		request_id !== frm.__finished_item_request_id ||
		frm.__base_colour_item_user_override
	) {
		return;
	}
	frm.__setting_automatic_base_colour = true;
	try {
		await frm.set_value("base_colour_item", value || null);
	} finally {
		frm.__setting_automatic_base_colour = false;
	}
}

const WEIGHT_FACTOR_LOCKED_STATUSES = new Set([
	"Ready for Planning",
	"Partially Planned",
	"Planned",
	"In Production",
	"Completed",
	"On Hold",
	"Cancelled",
	"Sent to Planning",
	"Materials Produced",
	"Production Completed",
]);

function is_weight_factor_locked(frm) {
	if (frm.is_new()) {
		return false;
	}

	return [frm.doc.production_status, frm.doc.status].some((status) =>
		WEIGHT_FACTOR_LOCKED_STATUSES.has(status)
	);
}

async function refresh_preview(frm, show_alert = false, refresh_batch_allocations = false, reset_route = false) {
	if (!frm.doc.finished_item) {
		return;
	}

	const request_id = (frm.__preview_request_id || 0) + 1;
	frm.__preview_request_id = request_id;
	const response = await frappe.call({
		method: "smart_edge_custom.manufacturing.final_bom_generator.preview_generator",
		args: {
			doc: refresh_batch_allocations
				? { ...frm.doc, _refresh_batch_allocations: 1, ...(reset_route ? { _refresh_route: 1, operation_preview_customized: 0 } : {}) }
				: (reset_route ? { ...frm.doc, _refresh_route: 1, operation_preview_customized: 0 } : frm.doc),
		},
		freeze: show_alert,
		freeze_message: __("Calculating BOM preview..."),
	});
	if (request_id !== frm.__preview_request_id) {
		return;
	}

	apply_preview(frm, response.message || {}, reset_route);
	show_status(frm);

	if (show_alert) {
		frappe.show_alert({
			message: __("BOM preview refreshed."),
			indicator: get_material_status_indicator(frm.doc.status),
		});
	}
	if (!frm.is_new() && !frm.is_dirty()) {
		await refresh_material_planning(frm);
	}
}

async function refresh_route(frm) {
	if (!frm.doc.operation_preview_customized) {
		await refresh_preview(frm, true, false, true);
		return;
	}
	frappe.confirm(
		__("Refreshing the route will replace your manually modified operations with the default Process Route. Do you want to continue?"),
		() => refresh_preview(frm, true, false, true),
	);
}

function apply_preview(frm, preview, reset_route = false) {
	const scalar_fields = [
		"finished_bom",
		"production_quantity",
		"weight_per_meter_gm",
		"weight_per_meter_kg",
		"total_eb_weight_kg",
		"compound_consumption_per_meter",
		"compound_total_required",
		"compound_available_qty",
		"compound_shortage_qty",
		"shade_consumption_per_meter",
		"shade_total_required",
		"shade_available_qty",
		"shade_shortage_qty",
		"material_weight_status",
		"material_weight_difference_kg_per_meter",
		"compound_cost",
		"shade_cost",
		"material_cost",
		"additional_consumable_cost",
		"operation_cost",
		"labour_cost",
		"total_production_cost",
		"cost_per_meter",
		"warnings",
		"selected_route",
	];

	frm.__applying_preview = true;
	for (const fieldname of scalar_fields) {
		if (preview[fieldname] !== undefined && frm.doc[fieldname] !== preview[fieldname]) {
			frm.set_value(fieldname, preview[fieldname]);
		}
	}
	setTimeout(() => {
		frm.__applying_preview = false;
	}, 0);

	set_child_rows(frm, "material_preview", preview.materials || []);
	set_child_rows(frm, "compound_batch_allocations", preview.compound_batch_allocations || []);
	set_child_rows(frm, "shade_batch_allocations", preview.shade_batch_allocations || []);
	set_child_rows(frm, "additional_costs", preview.additional_costs || []);
	// A saved operation table is the user's finalized route. Preview refreshes
	// must not replace it with new local child rows; only the explicit Refresh
	// Route action may do so. This also covers older documents whose
	// customization marker was never persisted.
	const has_saved_operation_snapshot = !frm.is_new() && Array.isArray(frm.doc.operation_preview);
	if (reset_route || (!has_saved_operation_snapshot && !frm.doc.operation_preview_customized)) {
		set_child_rows(frm, "operation_preview", preview.operations || []);
		if (reset_route) frm.set_value("operation_preview_customized", 0);
	} else if (!reset_route) {
		normalize_operation_preview_sequences(frm);
	}
	render_configurator_summary(frm, preview.route_summary || {});
}

function mark_operation_preview_customized(frm) {
	if (frm.__applying_preview || frm.__resetting_operation_route || frm.doc.operation_preview_customized) return;
	frm.set_value("operation_preview_customized", 1);
}

function normalize_operation_preview_sequences(frm) {
	if (frm.__applying_preview) return;
	(frm.doc.operation_preview || []).forEach((row, index) => {
		if (Number(row.sequence) !== index + 1) row.sequence = index + 1;
	});
	frm.refresh_field("operation_preview");
}

function reorder_operation_preview(frm) {
	if (frm.__applying_preview) return;
	(frm.doc.operation_preview || []).sort((left, right) => Number(left.sequence || 0) - Number(right.sequence || 0));
	normalize_operation_preview_sequences(frm);
}

function set_child_rows(frm, table_field, rows) {
	frm.clear_table(table_field);
	const allowed_fields = new Set(
		(frm.fields_dict[table_field]?.grid?.docfields || []).map((field) => field.fieldname)
	);
	for (const data of rows) {
		const row = frm.add_child(table_field);
		for (const [fieldname, value] of Object.entries(data || {})) {
			if (allowed_fields.has(fieldname)) row[fieldname] = value;
		}
		// Parent metadata, idx and server child names belong to the current
		// grid instance. add_child() has already registered its local identity;
		// overwriting row.name here desynchronizes locals from the serialized row.
	}
	frm.refresh_field(table_field);
}

function show_status(frm) {
	const workflow_status = frm.doc.status;
	if (!workflow_status) {
		return;
	}

	frm.page.set_indicator(__(workflow_status), get_material_status_indicator(workflow_status));
}

function get_material_status_indicator(workflow_status) {
	return ["Ready to Send to Planning", "Sent to Planning", "Materials Produced", "Production Completed"].includes(workflow_status)
		? "green"
		: "orange";
}

function render_configurator_summary(frm, route_summary = {}) {
	const wrapper = frm.fields_dict.route_summary_html?.$wrapper;
	if (!wrapper) {
		return;
	}

	const compound_plus_shade =
		flt(frm.doc.compound_total_required) + flt(frm.doc.shade_total_required);
	const rows = [
		{
			title: __("Finished Product"),
			items: [
				[__("Finished Item"), frm.doc.finished_item],
				[__("Item Name"), frm.doc.finished_item_name],
				[__("Size"), frm.doc.custom_size],
				[__("Thickness"), format_number(frm.doc.thickness_mm, 3)],
				[__("Width"), format_number(frm.doc.width_mm, 3)],
				[__("Product Type"), frm.doc.custom_product_type_design_category],
				[__("Finish"), frm.doc.custom_type_finish],
				[__("Production Qty"), format_uom_quantity(frm.doc.production_quantity, frm.doc.stock_uom)],
				[__("Weight / Meter"), `${format_number(frm.doc.weight_per_meter_kg, 6)} Kg/m`],
				[__("Total Weight"), `${format_number(frm.doc.total_eb_weight_kg, 3)} Kg`],
			],
		},
		{
			title: __("Material Inputs"),
			items: [
				[__("Compound Item"), frm.doc.compound_item],
				[__("Compound Batches"), format_number(frm.doc.compound_consumption_batches, 0)],
				[__("Compound Required"), format_number(frm.doc.compound_total_required, 3)],
				[__("Compound Available"), format_number(frm.doc.compound_available_qty, 3)],
				[__("Shade Item"), frm.doc.base_colour_item],
				[__("Shade Batches"), format_number(frm.doc.shade_consumption_batches, 0)],
				[__("Shade Required"), format_number(frm.doc.shade_total_required, 3)],
				[__("Shade Available"), format_number(frm.doc.shade_available_qty, 3)],
			],
		},
		{
			title: __("Material Workflow"),
			items: [
				[__("Workflow Status"), frm.doc.status],
				[__("Compound Status"), frm.doc.compound_production_status],
				[__("Compound Planned / Completed"), `${cint(frm.doc.compound_planned_batches)} / ${cint(frm.doc.compound_completed_batches)}`],
				[__("Base Colour Status"), frm.doc.base_colour_production_status],
				[__("Base Colour Planned / Completed"), `${cint(frm.doc.base_colour_planned_batches)} / ${cint(frm.doc.base_colour_completed_batches)}`],
			],
		},
		{
			title: __("Process Route"),
			items: [
				[__("Route"), route_summary.route_name || frm.doc.selected_route],
				[__("Extrusion"), frm.doc.extrusion_type],
				[__("Printing"), `${frm.doc.printing_type || ""} / ${frm.doc.printing_route || ""}`],
				[__("Slitting"), frm.doc.slitting_requirement],
			],
		},
		{
			title: __("Final Cost Summary"),
			items: [
				[__("Material Cost"), format_currency(frm.doc.material_cost)],
				[__("Consumables"), format_currency(frm.doc.additional_consumable_cost)],
				[__("Machine Cost"), format_currency(frm.doc.operation_cost)],
				[__("Labour Cost"), format_currency(frm.doc.labour_cost)],
				[__("Total Cost"), format_currency(frm.doc.total_production_cost)],
				[__("Cost / Meter"), format_currency(frm.doc.cost_per_meter)],
			],
		},
	];

	wrapper.html(`
		<div class="smartedge-bom-shell">
			${rows.map(render_summary_section).join("")}
			${render_weight_validation(frm, compound_plus_shade)}
			${render_warning_box(frm)}
		</div>
	`);
}

function render_summary_section(section) {
	return `
		<div class="smartedge-summary-section">
			<div class="smartedge-summary-title">${frappe.utils.escape_html(section.title)}</div>
			<div class="smartedge-summary-grid">
				${section.items
					.map(([label, value]) => {
						const display_value = value === undefined || value === null || value === "" ? "-" : value;
						return `
							<div class="smartedge-summary-card">
								<div class="smartedge-summary-label">${frappe.utils.escape_html(label)}</div>
								<div class="smartedge-summary-value">${frappe.utils.escape_html(display_value)}</div>
							</div>
						`;
					})
					.join("")}
			</div>
		</div>
	`;
}

function render_weight_validation(frm, compound_plus_shade) {
	const matched = frm.doc.material_weight_status === "Material Weight Matched";
	const indicator = matched ? "green" : "orange";
	return `
		<div class="smartedge-validation-card ${indicator}">
			<div>
				<div class="smartedge-summary-title">${__("Material Weight Validation")}</div>
				<div>${__("Calculated EB Weight")}: <strong>${format_number(frm.doc.weight_per_meter_kg, 6)} Kg/m</strong></div>
				<div>${__("Compound + Shade")}: <strong>${format_number(compound_plus_shade, 6)} Kg</strong></div>
			</div>
			<span class="indicator ${indicator}">${frappe.utils.escape_html(frm.doc.material_weight_status || "-")}</span>
		</div>
	`;
}

function render_warning_box(frm) {
	if (!frm.doc.warnings) {
		return "";
	}

	return `<div class="smartedge-summary-warning">${frappe.utils.escape_html(frm.doc.warnings)}</div>`;
}

function format_number(value, precision) {
	if (value === undefined || value === null || value === "") {
		return "-";
	}
	return flt(value, precision).toFixed(precision);
}

function format_meter(value) {
	const number = Number(value);
	if (!Number.isFinite(number)) return "0";
	return number.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 });
}

function format_uom_quantity(value, uom) {
	const normalized_uom = String(uom || "").toLowerCase();
	if (normalized_uom === "meter" || normalized_uom === "m") return `${format_meter(value)} ${uom || ""}`.trim();
	return `${format_requirement_quantity(value)} ${uom || ""}`.trim();
}

function format_requirement_quantity(value, uom) {
	const normalized_uom = String(uom || "").toLowerCase();
	if (normalized_uom === "meter" || normalized_uom === "m") return format_meter(value);
	return Number(flt(value, 6).toFixed(6)).toLocaleString(undefined, { maximumFractionDigits: 6 });
}

function validate_production_quantity_requirement(frm) {
	const reference_rows = frm.doc.sales_order_references || [];
	const sales_order_linked = Boolean(frm.doc.sales_order || reference_rows.length);
	let required_quantity = flt(frm.doc.required_production_quantity);

	if (reference_rows.length) {
		required_quantity = 0;
		for (const row of reference_rows) {
			const converted_quantity = flt(row.converted_production_quantity);
			if (converted_quantity <= 0) {
				frappe.msgprint({
					title: __("Production Quantity Requirement Unavailable"),
					indicator: "red",
					message: __("A valid Converted Production Quantity is required for every Sales Order reference before planning."),
				});
				return false;
			}
			required_quantity += converted_quantity;
		}
	}

	if (required_quantity <= 0) {
		if (sales_order_linked) {
			frappe.msgprint({
				title: __("Production Quantity Requirement Unavailable"),
				indicator: "red",
				message: __("Required Production Quantity could not be determined from the linked Sales Order allocation."),
			});
			return false;
		}
		return true;
	}

	const production_quantity = flt(frm.doc.production_quantity);
	const shortfall = required_quantity - production_quantity;
	if (shortfall <= 0.000001) {
		return true;
	}

	const uom = frm.doc.stock_uom || "";
	if (!uom) {
		frappe.msgprint({
			title: __("Production Quantity Requirement Unavailable"),
			indicator: "red",
			message: __("Production Quantity UOM could not be determined for the required Sales Order allocation."),
		});
		return false;
	}
	frappe.msgprint({
		title: __("Production Quantity Mismatch"),
		indicator: "orange",
		message: [
			__("Production Quantity is less than Required Production Quantity."),
			"",
			__("Required Production Quantity: {0} {1}", [format_requirement_quantity(required_quantity, uom), uom]),
			__("Current Production Quantity: {0} {1}", [format_requirement_quantity(production_quantity, uom), uom]),
			__("Shortfall: {0} {1}", [format_requirement_quantity(shortfall, uom), uom]),
			"",
			__("Please review the quantity before proceeding. Planning can continue."),
		].join("<br>"),
	});
	return true;
}

function validate_base_roll_selection(frm) {
	if (frm.doc.base_roll_production_method !== "Utilize Existing Base Roll Stock") return true;
	const selections = read_base_roll_selection(frm, frm.__base_roll_stock_result || {});
	const groups = Object.fromEntries((frm.__base_roll_stock_result?.groups || []).map((row) => [row.name, row]));
	const selected = Object.values(selections);
	if (!selected.length || selected.every((row) => Number(row.selected_roll_count || 0) <= 0)) {
		frappe.msgprint({ title: __("Base Roll Selection Required"), indicator: "orange", message: __("Select at least one compatible Base Roll before using existing stock.") });
		return false;
	}
	for (const row of selected) {
		const group = groups[`ROLL-LENGTH-${row.roll_length}`] || Object.values(groups).find((candidate) => Number(candidate.roll_size_meter) === Number(row.roll_length));
		if (!group || !Number.isInteger(Number(row.selected_roll_count)) || Number(row.selected_roll_count) < 0 || Number(row.selected_roll_count) > Number(group.available_roll_count)) {
			frappe.msgprint({ title: __("Invalid Base Roll Selection"), indicator: "red", message: __("One or more selected roll counts are no longer available. Refresh the stock check and try again.") });
			return false;
		}
	}
	const required = flt(frm.doc.required_production_quantity);
	const selected_meters = selected.reduce((total, row) => total + flt(row.selected_meters), 0);
	if (required > 0 && selected_meters > required + 0.000001) {
		frappe.msgprint({ title: __("Excess Base Roll Selection"), indicator: "orange", message: __("Selected Base Roll quantity exceeds the required production quantity. Review the excess before proceeding.") });
	}
	return true;
}

async function send_to_planning(frm) {
	if (frm.__sending_to_planning) return;
	frm.__sending_to_planning = true;
	frm.remove_custom_button(__("Send to Planning"), __("Actions"));
	let sent = false;
	try {
		await refresh_preview(frm, true);
		if (!validate_production_quantity_requirement(frm)) return;
		if (!validate_base_roll_selection(frm)) return;
		await frm.save();
		const response = await frm.call({
			method: "send_to_planning",
			doc: frm.doc,
			freeze: true,
			freeze_message: __("Sending to Production Planning..."),
		});

		if (response.message?.already_sent) {
			sent = true;
			frappe.show_alert({ message: response.message.message, indicator: "blue" });
			await frm.reload_doc();
			return;
		}
		if (response.message?.entries) {
			sent = true;
			await frm.reload_doc();
			frappe.show_alert({
				message: __("{0} operation(s) sent to planning.", [response.message.entries.length]),
				indicator: "green",
			});
			frappe.set_route("smartedge-production-planning");
		}
		if (response.message?.generated_productions) {
			sent = true;
			await frm.reload_doc();
			frappe.show_alert({
				message: __("{0} Finished Product production(s) sent to planning.", [response.message.generated_productions.length]),
				indicator: "green",
			});
			frappe.set_route("smartedge-production-planning");
		}
	} finally {
		frm.__sending_to_planning = false;
		if (!sent) update_send_to_planning_button(frm);
	}
}

function update_send_to_planning_button(frm) {
	frm.remove_custom_button(__("Send to Planning"), __("Actions"));
	if (frm.__sending_to_planning || frm.__material_planning_context?.released_to_planning) return;
	frm.add_custom_button(__("Send to Planning"), () => send_to_planning(frm), __("Actions"));
}

async function check_material_shortage_after_user_change(frm) {
	const request_id = (frm.__material_shortage_request_id || 0) + 1;
	frm.__material_shortage_request_id = request_id;
	const configured = [
		["compound_item", "compound_consumption_batches"],
		["base_colour_item", "shade_consumption_batches"],
	].some(([item_field, batch_field]) => frm.doc[item_field] && cint(frm.doc[batch_field]) > 0);
	if (!frm.doc.finished_item || !frm.doc.source_warehouse || !configured || frm.doc.base_roll_production_method === "Utilize Existing Base Roll Stock") {
		frm.__material_shortage_notice_key = null;
		return;
	}

	try {
		const use_saved_record =
			!frm.is_new() &&
			!frm.is_dirty() &&
			Boolean(frm.doc.name) &&
			!frm.doc.__islocal &&
			!String(frm.doc.name).startsWith("new-");
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.material_production.get_material_stock_availability",
			args: {
				production: use_saved_record ? frm.doc.name : null,
				doc: use_saved_record ? null : JSON.stringify(frm.doc),
			},
		});
		if (request_id !== frm.__material_shortage_request_id) return;
		const shortages = (response.message?.requirements || []).filter((row) => cint(row.batches_to_plan) > 0);
		if (!shortages.length) {
			frm.__material_shortage_notice_key = null;
			return;
		}
		const key = JSON.stringify(shortages.map((row) => [
			row.material_type,
			row.item_code,
			cint(row.required_batches),
			cint(row.available_batches),
			cint(row.batches_to_plan),
			flt(row.total_manufacturing_quantity),
			row.stock_uom,
		]));
		if (key === frm.__material_shortage_notice_key) return;
		frm.__material_shortage_notice_key = key;
		show_material_stock_availability_dialog(shortages);
	} catch (error) {
		// Availability notification is informational; save and server validation remain authoritative.
	}
}

function show_material_stock_availability_dialog(shortages) {
	const fields = [];
	for (const row of shortages) {
		const material_label = row.material_type === "Base Colour" ? __("Base Colour") : __("Compound");
		const field_prefix = row.material_type === "Base Colour" ? "base_colour" : "compound";
		fields.push(
			{ fieldtype: "Section Break", label: material_label },
			{ fieldtype: "Data", fieldname: `${field_prefix}_item`, label: __(`${material_label} Item Name`), default: row.item_name || row.item_code || "", read_only: 1 },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Int", fieldname: `${field_prefix}_required`, label: __("Required Batches"), default: cint(row.required_batches), read_only: 1 },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Int", fieldname: `${field_prefix}_available`, label: __("Available Batches"), default: cint(row.available_batches), read_only: 1 },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Int", fieldname: `${field_prefix}_shortage`, label: __("Batches to Manufacture"), default: cint(row.batches_to_plan), read_only: 1 },
		);
	}
	fields.push(
		{ fieldtype: "Section Break" },
		{ fieldtype: "Small Text", fieldname: "material_stock_message", label: __("Information"), default: __("Additional material production is required. You can save this document and proceed to material planning."), read_only: 1 },
	);
	const dialog = new frappe.ui.Dialog({
		title: __("Insufficient Material Stock"),
		size: "large",
		fields,
		primary_action_label: __("OK, Continue"),
		primary_action() {
			dialog.hide();
		},
	});
	dialog.show();
}

async function refresh_material_planning(frm) {
	frm.remove_custom_button(__("Plan Required Materials"));
	if (frm.is_new() || !frm.doc.name) return;
	const response = await frappe.call({
		method: "smart_edge_custom.manufacturing.material_production.get_material_planning_context",
		args: { production: frm.doc.name },
	});
	const context = response.message || {};
	frm.__material_planning_context = context;
	frm.__material_workflow_status = context.workflow_status;
	apply_material_status(frm, context);
	add_material_navigation(frm, context);
	if (context.has_shortage) {
		frm.add_custom_button(__("Plan Required Materials"), () => open_material_planning_dialog(frm));
	}
}

function apply_material_status(frm, context) {
	frm.__material_workflow_status = context.workflow_status || frm.__material_workflow_status;
	frm.doc.material_readiness_status = context.overall_status;
	for (const row of context.requirements || []) {
		const prefix = row.material_type === "Compound" ? "compound" : "base_colour";
		frm.doc[`${prefix}_production_status`] = row.status;
		frm.doc[`${prefix}_production_plan`] = row.production_plan;
		frm.doc[`${prefix}_work_order`] = row.work_order;
		frm.doc[`${prefix}_planned_batches`] = row.already_planned_batches;
		frm.doc[`${prefix}_completed_batches`] = row.completed_batches;
	}
	frm.refresh_fields([
		"material_readiness_status",
		"status",
		"compound_production_status",
		"compound_production_plan",
		"compound_work_order",
		"compound_planned_batches",
		"compound_completed_batches",
		"base_colour_production_status",
		"base_colour_production_plan",
		"base_colour_work_order",
		"base_colour_planned_batches",
		"base_colour_completed_batches",
	]);
	show_status(frm);
	render_configurator_summary(frm);
}

function add_material_navigation(frm, context) {
	for (const label of [
		__("Open Compound Work Order"),
		__("Open Base Colour Work Order"),
		__("Planning Entries"),
		__("Planning Board"),
		__("Reconcile Planning"),
	]) {
		frm.remove_custom_button(label, __("Material Production"));
	}
	const requirements = context.requirements || [];
	for (const row of requirements) {
		if (!row.work_order) continue;
		frm.add_custom_button(
			__("Open {0} Work Order", [row.material_type]),
			() => frappe.set_route("Form", "Work Order", row.work_order),
			__("Material Production")
		);
	}
	frm.add_custom_button(
		__("Planning Entries"),
		() => frappe.set_route("List", "SmartEdge Production Plan Entry", {
			final_eb_bom_generator: frm.doc.name,
			plan_type: "Required Material",
		}),
		__("Material Production")
	);
	frm.add_custom_button(
		__("Planning Board"),
		() => {
			window.location.href = `/app/smartedge-production-planning?search=${encodeURIComponent(frm.doc.name)}`;
		},
		__("Material Production")
	);
	frm.add_custom_button(
		__("Reconcile Planning"),
		async () => {
			await frappe.call({
				method: "smart_edge_custom.manufacturing.material_production.reconcile_required_material_plans",
				args: { production: frm.doc.name },
				freeze: true,
				freeze_message: __("Checking linked material Work Orders..."),
			});
			await frm.reload_doc();
		},
		__("Material Production")
	);
}

async function open_material_planning_dialog(frm) {
	if (!validate_production_quantity_requirement(frm)) return;
	if (frm.is_dirty()) await frm.save();
	const response = await frappe.call({
		method: "smart_edge_custom.manufacturing.material_production.get_material_planning_context",
		args: { production: frm.doc.name },
		freeze: true,
		freeze_message: __("Checking eligible material batches..."),
	});
	const context = response.message || {};
	const shortages = (context.requirements || []).filter((row) => row.batches_to_plan > 0);
	if (!shortages.length) {
		frappe.show_alert({ message: __("All required material batches are available or already planned."), indicator: "green" });
		await refresh_material_planning(frm);
		return;
	}

	const fields = [];
	const material_states = {};
	for (const row of shortages) {
		const prefix = row.material_type === "Compound" ? "compound" : "base_colour";
		const quantity_precision = ["meter", "metre", "m"].includes(String(row.stock_uom || "").trim().toLowerCase()) ? "0" : 6;
		material_states[prefix] = {
			row,
			operation_valid: Boolean(row.operation && (row.operation_options || []).includes(row.operation)),
			workstations: row.compatible_workstations || [],
			restricted: Boolean(row.workstation_filter_applied),
			stock_checked: false,
			stock_available: false,
		};
		fields.push(
			{ fieldtype: "Section Break", label: __("{0} Production", [row.material_type]) },
			{ fieldtype: "Data", fieldname: `${prefix}_material_type`, label: __("Material Type"), read_only: 1, default: row.material_type },
			{ fieldtype: "Link", fieldname: `${prefix}_item`, label: __("Item"), options: "Item", read_only: 1, default: row.item_code },
			{ fieldtype: "Int", fieldname: `${prefix}_required`, label: __("Required Batches"), read_only: 1, default: row.required_batches },
			{ fieldtype: "Int", fieldname: `${prefix}_available`, label: __("Available Eligible Batches"), read_only: 1, default: row.available_batches },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Int", fieldname: `${prefix}_already_planned`, label: __("Already Planned Batches"), read_only: 1, default: row.already_planned_batches },
			{ fieldtype: "Int", fieldname: `${prefix}_batches`, label: __("Batches to Plan"), read_only: 1, default: row.batches_to_plan },
			{ fieldtype: "Float", fieldname: `${prefix}_weight`, label: __("Weight per Batch ({0})", [row.stock_uom]), precision: quantity_precision, read_only: 1, default: row.weight_per_batch },
			{ fieldtype: "Float", fieldname: `${prefix}_total`, label: __("Total Manufacturing Quantity ({0})", [row.stock_uom]), precision: quantity_precision, read_only: 1, default: row.total_manufacturing_quantity },
			{ fieldtype: "Section Break" },
			{ fieldtype: "Link", fieldname: `${prefix}_bom`, label: __("BOM"), options: "BOM", read_only: 1, default: row.bom_no },
			{
				fieldtype: "Link", fieldname: `${prefix}_operation`, label: __("Operation"), options: "Operation", reqd: 1,
				default: row.operation,
				get_query: () => ({ filters: { name: ["in", row.operation_options || []] } }),
			},
			{
				fieldtype: "Link", fieldname: `${prefix}_workstation`, label: __("Workstation"), options: "Workstation", reqd: 1,
				default: row.default_workstation,
				get_query: () => {
					const state = material_states[prefix];
					const filters = { disabled: 0 };
					if (state.restricted) filters.name = ["in", state.workstations];
					return { filters };
				},
			},
			{ fieldtype: "Column Break" },
			{ fieldtype: "Link", fieldname: `${prefix}_employee`, label: __("Operator"), options: "Employee", reqd: 1, get_query: () => ({ filters: { status: "Active", company: frm.doc.company } }) },
			{ fieldtype: "Link", fieldname: `${prefix}_shift`, label: __("Shift"), options: "Shift Type" },
			{ fieldtype: "Datetime", fieldname: `${prefix}_planned_start`, label: __("Planned Start"), reqd: 1, default: frappe.datetime.now_datetime() },
			{ fieldtype: "Section Break", label: __("Warehouses") },
			{ fieldtype: "Link", fieldname: `${prefix}_source`, label: __("Source Warehouse"), options: "Warehouse", reqd: 1, default: row.source_warehouse, get_query: warehouse_query(frm) },
			{ fieldtype: "Link", fieldname: `${prefix}_wip`, label: __("Work-in-Progress Warehouse"), options: "Warehouse", reqd: 1, default: row.wip_warehouse, get_query: warehouse_query(frm) },
			{ fieldtype: "Link", fieldname: `${prefix}_target`, label: __("Target Warehouse"), options: "Warehouse", reqd: 1, default: row.target_warehouse, get_query: warehouse_query(frm) },
			{ fieldtype: "Section Break", label: __("BOM Raw Material Availability") },
			{ fieldtype: "HTML", fieldname: `${prefix}_raw_stock_status`, options: `<div class="text-muted">${__("Checking raw-material stock...")}</div>` }
		);
	}

	const dialog = new frappe.ui.Dialog({
		title: __("Plan Required Material Production"),
		size: "extra-large",
		fields,
		primary_action_label: __("Create Production Plans"),
		primary_action: async (values) => {
			if (!validate_production_quantity_requirement(frm)) return;
			const plans = shortages.map((row) => {
				const prefix = row.material_type === "Compound" ? "compound" : "base_colour";
				return {
					material_type: row.material_type,
					operation: values[`${prefix}_operation`],
					workstation: values[`${prefix}_workstation`], employee: values[`${prefix}_employee`], shift: values[`${prefix}_shift`],
					planned_start: values[`${prefix}_planned_start`], source_warehouse: values[`${prefix}_source`],
					wip_warehouse: values[`${prefix}_wip`], target_warehouse: values[`${prefix}_target`],
				};
			});
			dialog.disable_primary_action();
			try {
				await frappe.call({
					method: "smart_edge_custom.manufacturing.material_production.create_required_material_plans",
					args: { production: frm.doc.name, plans },
					freeze: true,
					freeze_message: __("Creating Work Orders and production plans..."),
				});
				dialog.hide();
				await frm.reload_doc();
				frappe.show_alert({ message: __("Required material production was planned."), indicator: "green" });
			} finally {
				update_primary_state();
			}
		},
	});
	dialog.show();
	dialog.disable_primary_action();

	const render_stock_status = (prefix, stock) => {
		const state = material_states[prefix];
		const wrapper = dialog.fields_dict[`${prefix}_raw_stock_status`].$wrapper;
		const rows = (stock.materials || []).map((item) => `
			<tr class="${flt(item.shortage_qty) > 0 ? "text-danger" : ""}">
				<td>${frappe.utils.escape_html(item.item_name || item.item_code)}</td>
				<td class="text-right">${flt(item.required_qty, 6)} ${frappe.utils.escape_html(item.uom || "")}</td>
				<td class="text-right">${flt(item.available_qty, 6)} ${frappe.utils.escape_html(item.uom || "")}</td>
			</tr>`).join("");
		const table = rows
			? `<div class="table-responsive"><table class="table table-bordered table-sm"><thead><tr><th>${__("Raw Material")}</th><th class="text-right">${__("Required")}</th><th class="text-right">${__("Available after reservations")}</th></tr></thead><tbody>${rows}</tbody></table></div>`
			: "";
		const status = stock.message
			? `<div class="text-danger">${frappe.utils.escape_html(stock.message)}</div>`
			: rows
				? `<div class="${stock.available ? "text-success" : "text-danger"}">${stock.available ? __("Required BOM raw materials are available.") : __("Insufficient BOM raw materials. Production planning is disabled.")}</div>`
				: `<div class="${stock.available ? "text-success" : "text-danger"}">${stock.available ? __("No transferable raw materials are required by this BOM.") : __("Raw-material availability could not be confirmed.")}</div>`;
		wrapper.html(table + status);
		state.stock_available = Boolean(stock.available) && !stock.message;
	};

	const update_primary_state = () => {
		const values = dialog.get_values(true) || {};
		const ready = shortages.every((row) => {
			const prefix = row.material_type === "Compound" ? "compound" : "base_colour";
			const state = material_states[prefix];
			const workstation = values[`${prefix}_workstation`];
			return state.operation_valid && state.stock_checked && state.stock_available &&
				Boolean(values[`${prefix}_operation`] && workstation && values[`${prefix}_employee`] &&
					values[`${prefix}_planned_start`] && values[`${prefix}_source`] &&
					values[`${prefix}_wip`] && values[`${prefix}_target`]) &&
				state.workstations.includes(workstation);
		});
		if (ready) dialog.enable_primary_action();
		else dialog.disable_primary_action();
	};

	const refresh_raw_stock = async (prefix) => {
		const state = material_states[prefix];
		const warehouse = dialog.get_value(`${prefix}_source`);
		if (state.stock_loading && state.stock_warehouse === warehouse) return;
		const request_id = (state.stock_request_id || 0) + 1;
		state.stock_request_id = request_id;
		state.stock_warehouse = warehouse;
		state.stock_loading = true;
		state.stock_checked = false;
		state.stock_available = false;
		update_primary_state();
		const wrapper = dialog.fields_dict[`${prefix}_raw_stock_status`].$wrapper;
		wrapper.html(`<div class="text-muted">${__("Checking raw-material stock...")}</div>`);
		try {
			const response = await frappe.call({
				method: "smart_edge_custom.manufacturing.material_production.get_material_raw_stock",
				args: {
					production: frm.doc.name,
					material_type: state.row.material_type,
					source_warehouse: warehouse,
				},
			});
			if (request_id !== state.stock_request_id) return;
			state.stock_checked = true;
			render_stock_status(prefix, response.message || {});
		} catch (error) {
			if (request_id !== state.stock_request_id) return;
			render_stock_status(prefix, { available: 0, message: get_raw_stock_error_message(error) });
			wrapper.append(`<button type="button" class="btn btn-xs btn-default retry-raw-stock">${__("Retry stock check")}</button>`);
			wrapper.find(".retry-raw-stock").on("click", () => refresh_raw_stock(prefix));
		} finally {
			if (request_id === state.stock_request_id) {
				state.stock_loading = false;
				update_primary_state();
			}
		}
	};

	const refresh_workstations = async (prefix) => {
		const state = material_states[prefix];
		const operation = dialog.get_value(`${prefix}_operation`);
		state.operation_valid = false;
		state.workstations = [];
		dialog.set_value(`${prefix}_workstation`, "");
		update_primary_state();
		if (!operation) return;
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.material_production.get_material_operation_context",
			args: { bom_no: state.row.bom_no, operation },
		});
		const operation_context = response.message || {};
		state.operation_valid = operation_context.operation === operation;
		state.workstations = operation_context.workstations || [];
		state.restricted = Boolean(operation_context.restricted);
		dialog.set_value(`${prefix}_workstation`, operation_context.default_workstation || "");
		dialog.fields_dict[`${prefix}_workstation`].refresh();
		update_primary_state();
	};

	for (const row of shortages) {
		const prefix = row.material_type === "Compound" ? "compound" : "base_colour";
		dialog.fields_dict[`${prefix}_operation`].df.onchange = () => refresh_workstations(prefix);
		dialog.fields_dict[`${prefix}_source`].df.onchange = () => refresh_raw_stock(prefix);
		for (const fieldname of ["workstation", "employee", "planned_start", "wip", "target"]) {
			dialog.fields_dict[`${prefix}_${fieldname}`].df.onchange = update_primary_state;
		}
		refresh_raw_stock(prefix);
	}
}

function warehouse_query(frm) {
	return () => ({ filters: { company: frm.doc.company, is_group: 0, disabled: 0 } });
}

function get_raw_stock_error_message(error) {
	try {
		const messages = JSON.parse(error?.responseJSON?._server_messages || error?._server_messages || "[]");
		for (const value of messages) {
			const entry = typeof value === "string" ? JSON.parse(value) : value;
			if (typeof entry?.message === "string") return entry.message;
		}
	} catch (e) {
		// A transport error may not contain Frappe's message envelope.
	}
	return error?.message || __("Raw-material stock could not be checked. Please retry.");
}
