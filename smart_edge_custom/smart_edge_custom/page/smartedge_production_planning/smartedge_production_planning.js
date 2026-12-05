frappe.pages["smartedge-production-planning"].on_page_load = function (wrapper) {
	wrapper.smartedge_planning = new smart_edge_custom.ProductionPlanningBoard(wrapper);
};

frappe.pages["smartedge-production-planning"].on_page_show = function (wrapper) {
	if (wrapper.smartedge_planning) {
		wrapper.smartedge_planning.refresh_from_route();
	}
};

frappe.provide("smart_edge_custom");

function get_server_error_message(error, fallback) {
	if (typeof error === "string" && error.trim()) return error;
	const response = error?.responseJSON || error?.response || error || {};
	let server_messages = response._server_messages || error?._server_messages;
	if (server_messages) {
		try {
			const messages = JSON.parse(server_messages);
			const first = Array.isArray(messages) ? messages[0] : messages;
			if (typeof first === "string") {
				try {
					const parsed = JSON.parse(first);
					if (parsed.message) return parsed.message;
				} catch (e) {
					return first;
				}
			}
			if (first?.message) return first.message;
		} catch (e) {
			// Fall through to the normal response message.
		}
	}
	return response.message || error?.message || fallback;
}

function get_completion_quantity_defaults(context = {}, card = {}) {
	const has_recorded_output = Boolean(
		flt(context.actual_qty_meter) > 0 ||
		flt(context.actual_qty_kg) > 0 ||
		flt(context.good_qty) > 0
	);
	const release_values_available =
		context.released_qty_meter != null && context.released_qty_kg != null;
	const valid_release_meter = release_values_available && flt(context.released_qty_meter) > 0;
	const meter_matches_release = release_values_available && (
		Math.abs(flt(context.actual_qty_meter) - flt(context.released_qty_meter)) <= 0.000001 ||
		flt(context.actual_qty_meter) === se_floor_meter(context.released_qty_meter)
	);
	const actual_matches_planned =
		flt(context.planned_qty_meter) > 0 &&
		Math.abs(flt(context.actual_qty_meter) - flt(context.planned_qty_meter)) <= 0.000001;
	const use_qc_release =
		context.qc_release_applicable === true &&
		valid_release_meter &&
		(!has_recorded_output || meter_matches_release || actual_matches_planned);
	if (use_qc_release) {
		// A legacy QC release can contain fractional meters. The next whole-meter
		// transaction must stay at or below that exact approved quantity.
		const actual_qty_meter = se_floor_meter(context.released_qty_meter ?? 0);
		const actual_qty_kg = context.released_qty_kg ?? 0;
		return {
			actual_qty_meter,
			actual_qty_kg,
			good_qty: actual_qty_meter,
			good_qty_kg: actual_qty_kg,
		};
	}

	// Frappe may return zero-valued numeric fields as strings. Do not let a
	// string "0" win over the planned quantity when opening a new completion.
	const actual_qty_meter = se_round_meter(
		flt(context.actual_qty_meter) > 0
			? context.actual_qty_meter
			: flt(context.planned_qty_meter) > 0
				? context.planned_qty_meter
				: card.qty || 0
	);
	const actual_qty_kg = flt(context.actual_qty_kg) > 0
		? context.actual_qty_kg
		: context.planned_qty_kg || card.planned_weight_kg || 0;
	return {
		actual_qty_meter,
		actual_qty_kg,
		good_qty: se_round_meter(flt(context.good_qty) > 0 ? context.good_qty : actual_qty_meter),
		good_qty_kg: context.good_qty_kg || context.actual_qty_kg || 0,
	};
}

function sum_roll_quantities(roll_quantities = []) {
	return roll_quantities.reduce((sum, value) => {
		const text = String(value ?? "").trim();
		return /^[0-9]+$/.test(text) ? sum + Number(text) : sum;
	}, 0);
}

function read_meter_field_value(field) {
	const raw_value = typeof field?.get_value === "function" ? field.get_value() : field?.$input?.val();
	if (raw_value === undefined || raw_value === null || String(raw_value).trim() === "") {
		return undefined;
	}
	if (typeof raw_value === "number") {
		return Number.isFinite(raw_value) ? raw_value : NaN;
	}
	const value = Number(String(raw_value).replace(/,/g, "").trim());
	return Number.isFinite(value) ? value : NaN;
}

smart_edge_custom.ProductionPlanningBoard = class ProductionPlanningBoard {
	constructor(wrapper) {
		this.wrapper = wrapper;
		this.page = frappe.ui.make_app_page({
			parent: wrapper,
			title: "",
			single_column: true,
		});
		this.method = "smart_edge_custom.manufacturing.planning";
		this.state = {
			week_start: this.get_week_start_from_route(),
			board: null,
			filters: { search: this.get_search_from_route() },
		};
		this.expanded_item_cards = new Set();
		this.expanded_operation_rows = new Set();

		frappe.breadcrumbs.add(__("SmartEdge Manufacturing"));
		this.make_body();
		this.bind_global_events();
		this.bind_realtime_events();
	}

	bind_global_events() {
		$(document)
			.off("click.smartedge-production-planning")
			.on("click.smartedge-production-planning", () => {
				if (this.$body) {
					this.close_card_menus();
				}
			});
	}

	bind_realtime_events() {
		frappe.realtime.on("smartedge_planning_updated", () => {
			clearTimeout(this.realtime_refresh_timer);
			this.realtime_refresh_timer = setTimeout(() => this.refresh(), 500);
		});
	}

	make_body() {
		this.$body = $(`<div class="smartedge-planning"></div>`).appendTo(this.page.main);
		this.$header = $(`
			<div class="se-planning-header">
				<div class="se-title-block">
					<div class="se-week-title"></div>
					<div class="se-summary-pills"></div>
				</div>
				<div class="se-header-actions">
					<button class="btn btn-sm btn-default se-prev-week">${__("Previous Week")}</button>
					<button class="btn btn-sm btn-default se-this-week">${__("This Week")}</button>
					<button class="btn btn-sm btn-default se-next-week">${__("Next Week")}</button>
					<button class="btn btn-sm btn-default se-refresh">${__("Refresh")}</button>
					<button class="btn btn-sm btn-primary se-new-production">${__("+ New Production")}</button>
				</div>
			</div>
		`).appendTo(this.$body);
		this.$week = this.$header.find(".se-week-title");
		this.$summary = this.$header.find(".se-summary-pills");
		this.$header.find(".se-prev-week").on("click", () => this.move_week(-7));
		this.$header.find(".se-this-week").on("click", () => this.set_this_week());
		this.$header.find(".se-next-week").on("click", () => this.move_week(7));
		this.$header.find(".se-refresh").on("click", () => this.refresh());
		this.$header.find(".se-new-production").on("click", () => frappe.new_doc("Final EB BOM Generator"));

		this.$filter_row = $(`<div class="se-filter-row"></div>`).appendTo(this.$body);
		this.$board_container = $(`<div class="planning-board-container"></div>`).appendTo(this.$body);
		this.$board_scroll = $(`<div class="smartedge-board-scroll"></div>`).appendTo(this.$board_container);
		this.$board_scroll.on("wheel.smartedgePlanning", (event) => this.handle_board_wheel(event));
		this.$board = $(`<div class="smartedge-week-board se-board"></div>`).appendTo(this.$board_scroll);
		this.make_filters();
	}

	handle_board_wheel(event) {
		const native_event = event.originalEvent;
		const board = this.$board_scroll && this.$board_scroll[0];
		if (!native_event || !board || !native_event.shiftKey || native_event.deltaX || !native_event.deltaY) {
			return;
		}
		// Trackpads and scrollbar dragging stay fully native.  This small fallback
		// only maps Shift+wheel on browsers that do not perform that conversion.
		event.preventDefault();
		board.scrollLeft += native_event.deltaY;
	}

	make_filters() {
		this.filters = {};
		for (const [fieldname, label] of [
			["category", __("Category")],
			["workstation", __("Workstation")],
			["operation", __("Operation")],
			["status", __("Status")],
			["priority", __("Priority")],
			["finished_product", __("Finished Product")],
			["search", __("Search")],
		]) {
			const fieldtype = fieldname === "finished_product" ? "Link" : fieldname === "search" ? "Data" : "Select";
			const control = frappe.ui.form.make_control({
				parent: this.$filter_row,
				df: {
					fieldname,
					label,
					fieldtype,
					options: fieldname === "finished_product" ? "Item" : [],
					onchange: () => {
						this.state.filters[fieldname] = control.get_value();
							if (this.state.board) this.render();
					},
				},
				render_input: true,
			});
			this.filters[fieldname] = control;
		}
		if (this.state.filters.search) {
			this.filters.search.set_input(this.state.filters.search);
		}
	}

	get_week_start_from_route() {
		const params = new URLSearchParams(window.location.search);
		return params.get("week") || null;
	}

	refresh_from_route() {
		this.state.week_start = this.get_week_start_from_route();
		return this.refresh();
	}

	get_search_from_route() {
		return new URLSearchParams(window.location.search).get("search") || "";
	}

	set_route_week() {
		const params = new URLSearchParams({ week: this.state.week_start });
		if (this.state.filters.search) params.set("search", this.state.filters.search);
		const route = `/app/smartedge-production-planning?${params.toString()}`;
		window.history.replaceState(null, "", route);
	}

	async set_this_week() {
		this.state.week_start = null;
		await this.refresh();
		this.set_route_week();
	}

	move_week(days) {
		this.state.week_start = frappe.datetime.add_days(this.state.week_start, days);
		this.set_route_week();
		this.refresh();
	}

	async refresh() {
		const response = await frappe.call({
			method: `${this.method}.get_weekly_planning_board`,
			args: {
				week_start: this.state.week_start,
			},
		});
		this.state.board = response.message;
		this.state.week_start = response.message.week_start;
		this.populate_filter_options();
		this.render();
		this.schedule_date_refresh();
	}

	schedule_date_refresh() {
		clearTimeout(this.date_refresh_timer);
		const seconds = cint(this.state.board?.date_refresh_after_seconds || 0);
		if (seconds > 0) {
			this.date_refresh_timer = setTimeout(() => this.refresh(), seconds * 1000);
		}
	}

	populate_filter_options() {
		const filters = this.state.board.filters || {};
		this.set_select_options("category", filters.categories || []);
		this.set_select_options("workstation", filters.workstations || []);
		this.set_select_options("operation", filters.operations || []);
		this.set_select_options("status", filters.statuses || []);
		this.set_select_options("priority", filters.priorities || []);
	}

	set_select_options(fieldname, options) {
		const control = this.filters[fieldname];
		if (!control) return;
		const current = control.get_value();
		control.df.options = ["", ...options].join("\n");
		control.refresh();
		if (current) control.set_value(current);
	}

	render() {
		const board = this.state.board;
		this.stop_timers();
		this.$week.text(`${frappe.datetime.str_to_user(board.week_start)} - ${frappe.datetime.str_to_user(board.week_end)}`);
		const item_groups = this.get_item_groups();
		this.render_summary(board);
		this.$board.empty();
		this.render_item_column(
			__("Pending for Planning"),
			"",
			"pending",
			item_groups.filter((group) => group.column_key === "pending")
		);
		for (const day of Object.values(board.days || {})) {
			this.render_item_column(
				day.short_label,
				frappe.datetime.str_to_user(day.date),
				day.date,
				item_groups.filter((group) => group.column_key === day.date),
				day.date === frappe.datetime.get_today()
			);
		}
		this.start_timers();
	}

	render_summary(board) {
		const unique_cards = new Map();
		for (const card of board.all_operations || []) {
			if (this.operation_matches_filters(card)) unique_cards.set(card.id, card);
		}
		const cards = [...unique_cards.values()];
		const planned = cards.filter((card) => get_card_status(card) === "Planned").length;
		const running = cards.filter((card) => get_card_status(card) === "In Progress").length;
		const completed = cards.filter((card) => get_card_status(card) === "Completed").length;
		const pending = cards.filter((card) => get_card_status(card) === "Pending").length;
		this.$summary.html(`
			<span class="se-summary-pill">${__("Pending Ops")} <strong>${pending}</strong></span>
			<span class="se-summary-pill">${__("Planned Ops")} <strong>${planned}</strong></span>
			<span class="se-summary-pill">${__("Running Ops")} <strong>${running}</strong></span>
			<span class="se-summary-pill">${__("Done Ops")} <strong>${completed}</strong></span>
		`);
	}

	get_item_groups() {
		const board = this.state.board || {};
		const operations = board.all_operations || [
			...(board.pending || []),
			...Object.values(board.days || {}).flatMap((day) => day.operations || []),
		];
		const unique_operations = new Map();
		for (const operation of operations) unique_operations.set(operation.id, operation);
		const grouped = new Map();
		for (const operation of unique_operations.values()) {
			const key = get_execution_identity(operation);
			if (!grouped.has(key)) grouped.set(key, []);
			grouped.get(key).push(operation);
		}

		const groups = [];
		for (const [key, group_operations] of grouped.entries()) {
			group_operations.sort(compare_operation_sequence);
			const completed_count = group_operations.filter((operation) => get_card_status(operation) === "Completed").length;
			const matching_operations = group_operations.filter((operation) => this.operation_matches_filters(operation));
			if (!matching_operations.length) continue;
			for (const operation of group_operations) {
				operation._matches_filters = matching_operations.includes(operation);
			}
			const placement = resolve_item_group_placement(group_operations, board.week_start, board.week_end);
			if (!placement) continue;
			groups.push({
				key,
				card_key: key,
				operations: group_operations,
				column_operations: group_operations,
				matching_operations,
				anchor: placement.anchor,
				parent: group_operations.find((operation) => operation.plan_type !== "Required Material") || placement.anchor,
				column_key: placement.column_key,
				status: get_item_group_status(group_operations),
				completed_count,
				total_count: group_operations.length,
				priority: get_group_priority(group_operations),
			});
		}
		return groups.sort(compare_item_groups);
	}

	operation_matches_filters(card) {
		const filters = this.state.filters || {};
		if (filters.category && card.category !== filters.category) return false;
		if (filters.workstation && card.workstation !== filters.workstation) return false;
		if (filters.operation && card.operation !== filters.operation) return false;
		if (filters.priority && card.priority !== filters.priority) return false;
		if (filters.finished_product && card.finished_item !== filters.finished_product) return false;
		if (filters.status) {
			const status = get_card_status(card);
			if (status !== filters.status && !(filters.status === "On Hold" && status === "Paused")) return false;
		}
		if (filters.search) {
			const text = [
				card.production,
				card.work_order,
				card.finished_item,
				card.item_name,
				card.material_type,
				card.operation,
				card.workstation,
				card.customer_code,
			].filter(Boolean).join(" ").toLowerCase();
			if (!text.includes(String(filters.search).toLowerCase())) return false;
		}
		return true;
	}

	render_item_column(title, date, date_key, groups, is_today = false) {
		const operation_count = groups.reduce((total, group) => total + group.matching_operations.length, 0);
		const count = `${groups.length} ${__("Items")} • ${operation_count} ${__("Ops")}`;
		const $column = this.make_column(title, date, count, date_key);
		if (date_key === "pending") $column.addClass("pending-column");
		if (is_today) $column.addClass("today");
		const $body = $column.find(".se-column-body");
		if (!groups.length) {
			$body.append(this.make_empty_state(date_key === "pending" ? __("No pending items") : __("No production items")));
		}
		for (const group of groups) $body.append(this.make_item_card(group));
		this.$board.append($column);
	}

	make_item_card(group) {
		const card = group.parent || group.anchor;
		const placement_card = group.anchor;
		const is_material = card.plan_type === "Required Material";
		const can_manage_planning = Boolean(this.state.board?.can_manage_planning);
		const category_class = CATEGORY_COLOR_CLASSES[card.category_color] || "category-other";
		const status_class = get_status_class(group.status);
		const item_name = card.item_name || card.finished_item || __("Production Item");
		const item_code = card.finished_item && card.finished_item !== item_name ? card.finished_item : "";
		const reference = is_material ? card.work_order : card.production;
		const reference_label = is_material ? __("Work Order") : __("Production");
		const sales_order_reference = !is_material && card.sales_order
			? `<div class="se-item-reference"><span>${__("Sales Order")}:</span> ${frappe.utils.escape_html(card.sales_order)}</div>`
			: "";
		const partial_planning = !is_material ? card.partial_planning : null;
		const partial_planning_warning = partial_planning
			? `<div class="se-partial-planning-warning" role="status">
				<span class="se-partial-planning-icon" aria-hidden="true">⚠</span>
				<span><strong>${__("Partially Planned")}</strong><br>${partial_planning.unplanned_count} ${partial_planning.unplanned_count === 1 ? __("operation remaining to be planned.") : __("operations remaining to be planned.")}<br><span class="se-partial-planning-pending"><strong>${__("Pending")}:</strong> ${frappe.utils.escape_html((partial_planning.unplanned_operations || []).join(", "))}</span><br><small>${__("{0} of {1} operations completed", [partial_planning.completed_count, partial_planning.total_count])} · ${__("{0} of {1} planned", [partial_planning.planned_count, partial_planning.total_count])}</small></span>
			</div>`
			: "";
		const quantity = get_parent_quantity_label(card);
		const active_operation = group.column_operations.find((operation) => ["In Progress", "Paused"].includes(get_card_status(operation))) || card;
		const workstation = active_operation.workstation || __("Not Assigned");
		const group_qc_badge = get_qc_badge_html({
			qc_required: group.column_operations.some((operation) => operation.qc_required),
			qc_display_status: get_group_qc_status(group.column_operations),
		});
		const barcode_status = !is_material && card.barcode_receiving_mode
			? `<span class="se-status-pill ${card.barcode_receiving_mode === "Enabled" ? "se-status-planned" : "se-status-cancelled"}">${__("Barcode Receiving")}: ${frappe.utils.escape_html(card.barcode_receiving_mode)}</span>` : "";
		const expanded = this.expanded_item_cards.has(group.card_key) || this.should_auto_expand_group();
		const $card = $(
			`<div class="se-item-card ${category_class} se-${status_class}" data-execution-key="${frappe.utils.escape_html(group.key)}">
				<div class="se-item-card-head">
					<div class="se-item-statuses">
						<span class="se-status-pill ${status_class}">${frappe.utils.escape_html(get_status_label(group.status))}</span>
						${group_qc_badge}
						${barcode_status}
					</div>
					<div class="se-item-identity">
						<div class="se-item-name" title="${frappe.utils.escape_html(item_name)}">${frappe.utils.escape_html(item_name)}</div>
						${item_code ? `<div class="se-item-code">${frappe.utils.escape_html(item_code)}</div>` : ""}
					</div>
				</div>
				<div class="se-item-reference"><span>${reference_label}:</span> ${frappe.utils.escape_html(reference || "-")}</div>
				${sales_order_reference}
				${partial_planning_warning}
				<div class="se-item-quantity">${frappe.utils.escape_html(quantity)}</div>
				<div class="se-item-meta-grid">
					<div><span>${__("Barcode Receiving")}</span><strong>${frappe.utils.escape_html(card.barcode_receiving_mode || __("Not configured"))}</strong></div>
					<div><span>${__("Progress")}</span><strong>${group.completed_count}/${group.total_count} ${__("Completed")}</strong></div>
					<div><span>${__("Priority")}</span><strong>${frappe.utils.escape_html(group.priority)}</strong></div>
					<div><span>${__("Workstation")}</span><strong>${frappe.utils.escape_html(workstation)}</strong></div>
					<div><span>${__("Planned Date")}</span><strong>${placement_card.planned_date ? frappe.datetime.str_to_user(placement_card.planned_date) : __("Not Scheduled")}</strong></div>
				</div>
				<div class="se-item-card-actions">
					<button class="btn btn-xs btn-default se-toggle-operations" type="button" aria-expanded="${expanded ? "true" : "false"}">
						<span class="se-expand-icon">${expanded ? "▾" : "▸"}</span>
						${expanded ? __("Hide Operations") : __("View Operations")}
						<span class="se-operation-count">${group.column_operations.length}</span>
					</button>
					<div class="dropdown se-card-menu se-item-menu">
						<button class="btn btn-xs btn-default se-icon-btn se-more" aria-label="${__("More actions")}" title="${__("More actions")}">⋯</button>
						<ul class="dropdown-menu dropdown-menu-right">
							<li><a class="dropdown-item se-parent-view" href="#">${is_material ? __("Open Planning Entry") : __("View Production Details")}</a></li>
							${is_material ? `<li><a class="dropdown-item se-parent-work-order" href="#">${__("Open Work Order")}</a></li>` : ""}
							${can_manage_planning && !is_material ? `<li><a class="dropdown-item se-parent-plan-all" href="#">${__("Plan Full Route")}</a></li>` : ""}
							${can_manage_planning ? `<li><a class="dropdown-item se-parent-production" href="#">${__("Open Production")}</a></li>` : ""}
						</ul>
					</div>
				</div>
				<div class="se-item-operations" ${expanded ? "" : "hidden"}></div>
			</div>`
		);
		const $operations = $card.find(".se-item-operations");
		for (const operation of group.column_operations) $operations.append(this.make_operation_row(operation));
		$card.find(".se-toggle-operations").on("click", (event) => {
			event.preventDefault();
			const will_expand = $operations.prop("hidden");
			$operations.prop("hidden", !will_expand);
			$card.toggleClass("is-expanded", will_expand);
			const $button = $(event.currentTarget);
			$button.attr("aria-expanded", will_expand ? "true" : "false");
			$button.html(`
				<span class="se-expand-icon">${will_expand ? "▾" : "▸"}</span>
				${will_expand ? __("Hide Operations") : __("View Operations")}
				<span class="se-operation-count">${group.column_operations.length}</span>
			`);
			if (will_expand) this.expanded_item_cards.add(group.card_key);
			else this.expanded_item_cards.delete(group.card_key);
		});
		this.bind_parent_card_actions($card, group);
		return $card;
	}

	should_auto_expand_group() {
		const filters = this.state.filters || {};
		return Boolean(filters.category || filters.operation || filters.workstation || filters.status);
	}

	bind_parent_card_actions($card, group) {
		const card = group.parent || group.anchor;
		const is_material = card.plan_type === "Required Material";
		const can_manage_planning = Boolean(this.state.board?.can_manage_planning);
		$card.find(".dropdown-item").on("click", (event) => {
			event.preventDefault();
			this.close_card_menus();
		});
		this.bind_more_menu($card.find(".se-item-menu"));
		$card.find(".se-parent-view").on("click", () =>
			is_material || !can_manage_planning
				? frappe.set_route("Form", "SmartEdge Production Plan Entry", card.id)
				: this.open_production_drawer(card.production, card)
		);
		$card.find(".se-parent-work-order").on("click", () => frappe.set_route("Form", "Work Order", card.work_order));
		$card.find(".se-parent-plan-all").on("click", () => this.plan_full_production(card));
		$card.find(".se-parent-production").on("click", () => frappe.set_route("Form", "Final EB BOM Generator", card.production));
	}

	make_operation_row(card) {
		const status = get_card_status(card);
		const status_class = get_status_class(status);
		const is_pending = !card.planned_date;
		const operation_key = String(card.id);
		const operation_label = get_operation_display_label(card);
		const expanded = this.expanded_operation_rows.has(operation_key);
		const can_manage_planning = Boolean(this.state.board?.can_manage_planning);
		const completed_operation = get_card_status(card) === "Completed";
		const workstation = card.workstation || __("Not Assigned");
		const employee = card.operator_name || __("Not Assigned");
		const quantity = get_operation_quantity_label(card);
		const planned_time = get_planned_time_label(card);
		const lot_uom = card.lot_uom || card.uom || "";
		const lot_quantity = (value) => `${se_format_uom_quantity(value, lot_uom)}`.trim();
		const operation_quantity = (value) => `${se_format_meter(value)} m`;
		const output_uom = card.plan_type === "Required Material" ? (card.uom || "") : "m";
		const output_quantity = (value) => se_format_uom_quantity(value, output_uom);
		const usable_scrap_quantity = (value) => se_format_uom_quantity(value, card.scrap_uom || output_uom);
		const unusable_scrap_quantity = (value) => se_format_uom_quantity(value, card.unusable_scrap_uom || card.scrap_uom || output_uom);
		const trace_link = (doctype, name) => `<a href="/app/${doctype}/${encodeURIComponent(name)}">${frappe.utils.escape_html(name)}</a>`;
		const qc_badge = get_qc_badge_html(card);
		const barcode_mode_badge = "";
		const fg_details = card.plan_type !== "Required Material" ? `
			<div><span>${__("Finished Goods Item")}</span><strong>${frappe.utils.escape_html(card.finished_item || "")}</strong></div>
			<div><span>${__("Item Name")}</span><strong>${frappe.utils.escape_html(card.item_name || "")}</strong></div>
			<div><span>${__("Production Job")}</span><strong>${card.production_job ? trace_link("smartedge-production-job", card.production_job) : "—"}</strong></div>
			${card.operation_lot_missing ? `<div><span>${__("Operation Batch/Lot")}</span><strong>${__("Missing record — approved backfill required")}</strong></div>` : ""}
			<div><span>${__("Operation Sequence")}</span><strong>${frappe.utils.escape_html(String(card.actual_operation_sequence ?? ""))}</strong></div>` : "";
		const work_order_warning = card.work_order_warning
			? `<div class="alert alert-warning" role="alert">${frappe.utils.escape_html(card.work_order_warning)}</div>` : "";
		const completion_output_details = card.job_status === "Completed" ? `
			<div><span>${__("Good Output")}</span><strong>${output_quantity(card.job_good_qty)}</strong></div>
			<div><span>${__("Rejected Output")}</span><strong>${output_quantity(card.job_rejected_qty)}</strong></div>
			<div><span>${__("Rework")}</span><strong>${output_quantity(card.job_rework_qty)}</strong></div>
			<div><span>${__("Usable Scrap")}</span><strong>${usable_scrap_quantity(card.job_usable_scrap)}</strong></div>
			<div><span>${__("Unusable Scrap")}</span><strong>${unusable_scrap_quantity(card.job_unusable_scrap)}</strong></div>` : "";
		const physical_details = card.physical_stock_entry ? `
			<div><span>${__("Physical Batch")}</span><strong>${card.physical_batch ? trace_link("batch", card.physical_batch) : "—"}</strong></div>
			<div><span>${__("WIP Warehouse")}</span><strong>${frappe.utils.escape_html(card.physical_wip_warehouse || "")}</strong></div>
			<div><span>${__("Posted Stock")}</span><strong>${lot_quantity(card.physical_posted_quantity)}</strong></div>
			<div><span>${__("Physically Transferred")}</span><strong>${lot_quantity(card.physical_transferred_quantity)}</strong></div>
			<div><span>${__("Physical Available WIP")}</span><strong>${lot_quantity(card.physical_available_quantity)}</strong></div>
			<div><span>${__("Stock Entry")}</span><strong>${trace_link("stock-entry", card.physical_stock_entry)}</strong></div>` : "";
		const material_details = card.material_stock_entry ? `
			<div><span>${__("Material Stock Entry")}</span><strong>${trace_link("stock-entry", card.material_stock_entry)} (${frappe.utils.escape_html(card.material_stock_entry_purpose || "")}, ${frappe.utils.escape_html(card.material_stock_entry_status || "")})</strong></div>
			${(card.material_stock_consumption || []).map((material) => `<div><span>${frappe.utils.escape_html(material.item_code || "")} / ${frappe.utils.escape_html(material.batch_no || "")}</span><strong>${se_format_uom_quantity(material.quantity_consumed, material.uom)} ${__("consumed")} · ${se_format_uom_quantity(material.remaining_quantity, material.uom)} ${__("remaining")}</strong></div>`).join("")}` : "";
		const receiving_details = card.barcode_receiving_enabled ? `
			<div><span>${__("Barcode Receiving Mode")}</span><strong>${__(card.barcode_receiving_mode || "Enabled")}</strong></div>
			<div><span>${__("Source Operation")}</span><strong>${frappe.utils.escape_html(card.previous_operation_lot ? card.previous_operation_lot : (card.released_from_plan_entry || __("Previous mandatory operation")))}</strong></div>
			<div><span>${__("Incoming Quantity")}</span><strong>${operation_quantity(card.incoming_quantity)}</strong></div>
			<div><span>${__("Received Quantity")}</span><strong>${operation_quantity(card.received_quantity)}</strong></div>
			<div><span>${__("Awaiting Receipt")}</span><strong>${operation_quantity(card.awaiting_receipt_quantity)}</strong></div>
			<div><span>${__("Allocated Quantity")}</span><strong>${operation_quantity(card.allocated_quantity)}</strong></div>
			<div><span>${__("Available for Planning")}</span><strong>${operation_quantity(card.available_for_planning)}</strong></div>` : "";
		const receiving_mode_details = "";
		const qc_details = card.qc_required ? `
			<div><span>${__("QC Checkpoint")}</span><strong>${frappe.utils.escape_html(card.qc_checkpoint_operation || card.operation || "")}</strong></div>
			<div><span>${__("QC Status")}</span><strong>${frappe.utils.escape_html(card.qc_display_status || "QC Pending")}</strong></div>
			<div><span>${__("Quality Inspection")}</span><strong>${card.quality_inspection ? trace_link("quality-inspection", card.quality_inspection) : "—"}</strong></div>
			<div><span>${__("Completed Quantity")}</span><strong>${operation_quantity(card.job_good_qty || card.job_actual_qty_meter || card.lot_actual_output_quantity)}</strong></div>
			<div><span>${__("QC Accepted")}</span><strong>${operation_quantity(card.qc_accepted_qty)}</strong></div>
			<div><span>${__("QC Rejected")}</span><strong>${operation_quantity(card.qc_rejected_qty)}</strong></div>
			<div><span>${__("QC Rework")}</span><strong>${operation_quantity(card.qc_rework_qty)}</strong></div>
			${card.qc_notification_warning ? `<div class="alert alert-warning"><span>${__("QC Notification")}</span><strong>${frappe.utils.escape_html(card.qc_notification_warning)}</strong></div>` : ""}` : "";
		const lot_details = card.production_lot ? `
			<div><span>${__("Production Lot")}</span><strong><a href="/app/smartedge-production-lot/${encodeURIComponent(card.production_lot)}">${frappe.utils.escape_html(card.production_lot)}</a></strong></div>
			<div><span>${__("Planned Quantity")}</span><strong>${operation_quantity(card.planned_quantity)}</strong></div>
			<div><span>${__("Actual Output")}</span><strong>${operation_quantity(card.lot_actual_output_quantity)}</strong></div>
			<div><span>${__("Previous Operation Lot")}</span><strong>${card.previous_operation_lot ? trace_link("smartedge-production-lot", card.previous_operation_lot) : "—"}</strong></div>
			<div><span>${__("Finished Goods Batch")}</span><strong>${(card.related_finished_goods_batches || []).map((batch) => trace_link("batch", batch)).join(", ") || "—"}</strong></div>
			<div><span>${__("Available WIP")}</span><strong>${lot_quantity(card.lot_available_quantity)}</strong></div>
			<div><span>${__("Transferred")}</span><strong>${lot_quantity(card.lot_transferred_quantity)}</strong></div>
			<div><span>${__("Remaining WIP")}</span><strong>${lot_quantity(card.lot_remaining_quantity)}</strong></div>
			${physical_details}` : "";
		const saved_lot_link = card.production_lot
			? `<small class="se-operation-lot-id">${trace_link("smartedge-production-lot", card.production_lot)}</small>` : "";
		const match_class = card._matches_filters && has_active_filters(this.state.filters) ? "is-filter-match" : "";
		const $row = $(
			`<div class="se-operation-row se-${status_class} ${match_class} ${expanded ? "is-expanded" : ""}" data-plan-entry="${frappe.utils.escape_html(card.id)}">
				<div class="se-operation-strip">
					<div class="se-operation-title" draggable="${can_manage_planning ? "true" : "false"}" title="${frappe.utils.escape_html(operation_label)}">
						<span class="se-operation-sequence">${frappe.utils.escape_html(card.operation_sequence || "•")}</span>
						<span class="se-operation-title-content">
							<span class="se-operation-statuses">
								<span class="se-status-pill ${status_class}">${frappe.utils.escape_html(get_status_label(status))}</span>
								${qc_badge}
							${barcode_mode_badge}
							</span>
							<span class="se-operation-name">${frappe.utils.escape_html(operation_label)}</span>${saved_lot_link}
						</span>
					</div>
					<button class="btn btn-xs btn-default se-toggle-operation-details" type="button" aria-expanded="${expanded ? "true" : "false"}" aria-label="${expanded ? __("Collapse operation") : __("Expand operation")}">${expanded ? "−" : "+"}</button>
				</div>
				<div class="se-operation-details-panel" ${expanded ? "" : "hidden"}>
					<div class="se-operation-details">
						${fg_details}
						${work_order_warning}
						<div><span>${__("Workstation")}</span><strong>${frappe.utils.escape_html(workstation)}</strong></div>
						<div><span>${__("Employee")}</span><strong>${frappe.utils.escape_html(employee)}</strong></div>
						${card.planned_date ? `<div><span>${__("Planned")}</span><strong>${frappe.datetime.str_to_user(card.planned_date)}${planned_time ? ` • ${frappe.utils.escape_html(planned_time)}` : ""}</strong></div>` : ""}
						${quantity ? `<div><span>${__("Quantity")}</span><strong>${frappe.utils.escape_html(quantity)}</strong></div>` : ""}
						${completion_output_details}
						${card.work_order ? `<div><span>${__("Work Order")}</span><strong>${frappe.utils.escape_html(card.work_order)}</strong></div>` : ""}
						${card.bom_no ? `<div><span>${__("BOM")}</span><strong>${frappe.utils.escape_html(card.bom_no)}</strong></div>` : ""}
						${card.shift ? `<div><span>${__("Shift")}</span><strong>${frappe.utils.escape_html(card.shift)}</strong></div>` : ""}
						${lot_details}
						${material_details}
						${receiving_details}
						${receiving_mode_details}
						${qc_details}
					</div>
					<div class="se-operation-state">${this.get_status_line_html(card, planned_time, status_class)}</div>
					<div class="se-operation-actions">
						${this.get_primary_action_html(card, is_pending, status_class)}
						<div class="dropdown se-card-menu se-operation-menu">
							<button class="btn btn-xs btn-default se-icon-btn se-more" aria-label="${__("More actions")}" title="${__("More actions")}">⋯</button>
							<ul class="dropdown-menu dropdown-menu-right">
								<li><a class="dropdown-item se-view" href="#">${__("View Details")}</a></li>
								${card.barcode_receiving_enabled ? `<li><a class="dropdown-item se-receive-material" href="#">${__("Receive Material")}</a></li>` : ""}
								${card.plan_type === "Required Material" && !card.work_order_missing ? `<li><a class="dropdown-item se-open-work-order" href="#">${__("Open Work Order")}</a></li>` : ""}
								${can_manage_planning ? `<li><a class="dropdown-item se-edit" href="#">${__("Edit Schedule")}</a></li>` : ""}
								${can_manage_planning && card.plan_type !== "Required Material" ? `<li><a class="dropdown-item se-plan-all" href="#">${__("Plan Full Route")}</a></li>` : ""}
								${can_manage_planning && !is_pending ? `<li><a class="dropdown-item se-unplan" href="#">${__("Unplan")}</a></li>` : ""}
								${can_manage_planning && !completed_operation ? `<li><a class="dropdown-item se-change-operator" href="#">${__("Change Operator")}</a></li>` : can_manage_planning ? `<li><span class="dropdown-item disabled" title="${__("Completed operations cannot be reassigned because execution history must be preserved.")}">${__("Change Operator")}</span></li>` : ""}
								${can_manage_planning ? `<li><a class="dropdown-item se-open-production" href="#">${__("Open Production")}</a></li>` : ""}
							</ul>
						</div>
					</div>
				</div>
			</div>`
		);
		const $handle = $row.find(".se-operation-title");
		if (can_manage_planning) $handle.on("dragstart", (event) => {
			$row.addClass("dragging");
			event.originalEvent.dataTransfer.setData("application/json", JSON.stringify(card));
		});
		$handle.on("dragend", () => $row.removeClass("dragging"));
		$row.find(".se-toggle-operation-details").on("click", (event) => {
			event.preventDefault();
			event.stopPropagation();
			const $panel = $row.find(".se-operation-details-panel");
			const will_expand = $panel.prop("hidden");
			$panel.prop("hidden", !will_expand);
			$row.toggleClass("is-expanded", will_expand);
			const $button = $(event.currentTarget);
			$button.text(will_expand ? "−" : "+");
			$button.attr("aria-expanded", will_expand ? "true" : "false");
			$button.attr("aria-label", will_expand ? __("Collapse operation") : __("Expand operation"));
			if (will_expand) this.expanded_operation_rows.add(operation_key);
			else this.expanded_operation_rows.delete(operation_key);
		});
		$row.find(".dropdown-item").on("click", (event) => {
			event.preventDefault();
			this.close_card_menus();
		});
		this.bind_more_menu($row.find(".se-operation-menu"));
		$row.find(".se-view").on("click", () =>
			card.plan_type === "Required Material" || !can_manage_planning
				? frappe.set_route("Form", "SmartEdge Production Plan Entry", card.id)
				: this.open_production_drawer(card.production, card)
		);
		$row.find(".se-receive-material").on("click", () => this.open_receive_dialog(card));
		$row.find(".se-receive-material-primary").on("click", () => this.open_receive_dialog(card));
		$row.find(".se-open-work-order").on("click", () => frappe.set_route("Form", "Work Order", card.work_order));
		$row.find(".se-edit, .se-plan").on("click", () => this.open_schedule_dialog(card, card.planned_date || this.state.week_start));
		$row.find(".se-plan-remaining").on("click", () => this.plan_remaining_packing(card));
		$row.find(".se-plan-all").on("click", () => this.plan_full_production(card));
		$row.find(".se-unplan").on("click", () => this.unplan(card));
		$row.find(".se-change-operator").on("click", () => this.open_change_operator_dialog(card));
		$row.find(".se-open-production").on("click", () => frappe.set_route("Form", "Final EB BOM Generator", card.production));
		$row.find(".se-start").on("click", () => this.open_start_dialog(card));
		$row.find(".se-pause").on("click", () => this.pause_production_job(card));
		$row.find(".se-resume").on("click", () => this.resume_production_job(card));
		$row.find(".se-complete").on("click", () => this.open_complete_dialog(card));
		$row.find(".se-qc-decision").on("click", () => this.open_qc_decision_dialog(card));
		$row.find(".se-qc-resubmit").on("click", () => this.resubmit_qc_rework(card));
		$row.find(".se-qc-view").on("click", () => this.view_qc(card));
		return $row;
	}

	async open_receive_dialog(card) {
		if (!card.barcode_receiving_enabled) return;
		let receiving_context = (await frappe.call({
			method: "smart_edge_custom.manufacturing.material_receiving.get_receiving_context",
			args: { destination_plan_entry: card.id },
		})).message || { candidates: [], received_quantity: 0, pending_quantity: 0 };
		const dialog = new frappe.ui.Dialog({
			title: __("Receive Material"),
			fields: [
				{ fieldtype: "HTML", fieldname: "receiving_summary", options: "" },
				{ fieldtype: "Data", fieldname: "receiving_barcode", label: __("Scan / Enter Barcode"), description: __("Scan a physical identity, or enter a business barcode and choose the exact physical output when it is ambiguous.") },
				{ fieldtype: "HTML", fieldname: "receiving_candidates", options: "" },
			],
			primary_action_label: __("Close"),
			primary_action: () => dialog.hide(),
		});
		const render = () => {
			const rows = receiving_context.candidates || [];
			dialog.fields_dict.receiving_barcode?.$wrapper.toggle(flt(receiving_context.pending_quantity) > 0.000001);
			dialog.fields_dict.receiving_summary.$wrapper.html(`<div class="se-receiving-summary"><strong>${__("Incoming")}: ${se_format_meter((receiving_context.received_quantity || 0) + (receiving_context.pending_quantity || 0))} m</strong> · <strong>${__("Received")}: ${se_format_meter(receiving_context.received_quantity || 0)} m</strong> · <strong>${__("Pending")}: ${se_format_meter(receiving_context.pending_quantity || 0)} m</strong></div>`);
			dialog.fields_dict.receiving_candidates.$wrapper.html(`<div class="se-receiving-candidate-table"><table class="table table-bordered"><thead><tr><th>${__("Roll / Lot")}</th><th>${__("Barcode")}</th><th>${__("Expected")}</th><th>${__("Received")}</th><th>${__("Status")}</th><th></th></tr></thead><tbody>${rows.map((row) => { const packed = Boolean(row.is_packed); return `<tr class="${packed ? "se-receiving-completed" : ""}"><td>${frappe.utils.escape_html(row.name)}</td><td>${row.pending_quantity > 0 && !packed ? `<input type="text" class="form-control input-sm se-receive-row-barcode" data-physical="${frappe.utils.escape_html(row.unique_physical_identity)}" placeholder="${frappe.utils.escape_html(row.unique_physical_identity)}">` : "—"}</td><td>${se_format_uom_quantity(row.source_quantity, row.uom)}</td><td>${se_format_uom_quantity(row.received_quantity, row.uom)}</td><td>${frappe.utils.escape_html(row.receiving_status || "Awaiting Receipt")}</td><td>${row.pending_quantity > 0 && !packed ? `<button type="button" class="btn btn-xs btn-primary se-receive-row-action" disabled data-physical="${frappe.utils.escape_html(row.unique_physical_identity)}">${__("Receive")}</button>` : ""}</td></tr>`; }).join("")}</tbody></table>${!rows.some((row) => row.pending_quantity > 0) ? `<div class="text-muted se-receiving-complete-note">${__("All eligible material is already received; completed rolls remain read-only.")}</div>` : ""}</div>`);
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-receive-row-action").on("click", (event) => {
				const $row = $(event.currentTarget).closest("tr");
				receive_row(event.currentTarget.dataset.physical, $row.find(".se-receive-row-barcode").val());
			});
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-receive-row-barcode").on("input", (event) => {
				$(event.currentTarget).closest("tr").find(".se-receive-row-action").prop("disabled", !String(event.currentTarget.value || "").trim());
			});
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-receive-row-barcode").on("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); receive_scanned(event.currentTarget.value); } });
		};
		const receive_row = async (physical, scanned_barcode) => {
			const row = (receiving_context.candidates || []).find((candidate) => candidate.unique_physical_identity === physical);
			if (!row || row.pending_quantity <= 0) return;
			scanned_barcode = String(scanned_barcode || "").trim();
			if (!scanned_barcode) return;
			try {
				await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.confirm_material_receipt", args: { destination_plan_entry: card.id, business_barcode: scanned_barcode, unique_physical_identity: physical, operation_output_identity: row.operation_output_identity, received_quantity: row.pending_quantity, idempotency_key: `board-receipt-${card.id}-${physical}-${row.pending_quantity}` } });
				receiving_context = (await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.get_receiving_context", args: { destination_plan_entry: card.id } })).message || receiving_context;
				render();
				 dialog.fields_dict.receiving_barcode.$input?.val("").focus();
			} catch (error) { frappe.msgprint({ title: __("Material Receipt Rejected"), indicator: "red", message: get_server_error_message(error, __("The material receipt could not be confirmed.")) }); }
		};
		const receive_scanned = async (barcode) => {
			barcode = String(barcode || "").trim();
			if (!barcode) return;
			try {
				let response;
				try { response = await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.scan_physical_barcode", args: { destination_plan_entry: card.id, physical_barcode: barcode } }); }
				catch (error) { response = await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.scan_business_barcode", args: { destination_plan_entry: card.id, business_barcode: barcode } }); }
				const candidates = response.message?.candidates || [response.message];
				if (candidates.length !== 1) { frappe.msgprint({ title: __("Physical Output Selection Required"), message: __("The business barcode matches multiple outputs. Select the exact row and scan its physical identity."), indicator: "orange" }); return; }
				await receive_row(candidates[0].unique_physical_identity, barcode);
			} catch (error) { frappe.msgprint({ title: __("Barcode Not Received"), indicator: "red", message: get_server_error_message(error, __("The barcode did not identify an eligible physical output.")) }); }
		};
		dialog.show();
		dialog.$wrapper.find(".modal-dialog").addClass("se-wide-dialog");
		dialog.fields_dict.receiving_barcode.$input?.on("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); receive_scanned(event.currentTarget.value); } });
		dialog.fields_dict.receiving_barcode.$input?.focus();
		render();
	}

	async open_change_operator_dialog(card) {
		if (!this.state.board?.can_manage_planning || get_card_status(card) === "Completed") return;
		const dialog = new frappe.ui.Dialog({
			title: __("Change Operator"),
			fields: [
				{ fieldtype: "Data", fieldname: "operation", label: __("Operation"), read_only: 1, default: card.operation || "" },
				{ fieldtype: "Data", fieldname: "current_operator", label: __("Current Assigned Operator"), read_only: 1, default: card.operator_name || __("Not Assigned") },
				{
					fieldtype: "Link",
					fieldname: "new_operator",
					label: __("New Operator"),
					options: "Employee",
					reqd: 1,
					default: card.operator_employee || "",
					get_query: () => ({ filters: { status: "Active", ...(card.company ? { company: card.company } : {}) } }),
				},
				{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason for Change") },
			],
			primary_action_label: __("Update Operator"),
			primary_action: async (values) => {
				await frappe.call({
					method: `${this.method}.change_operator`,
					args: {
						plan_entry: card.id,
						new_operator: values.new_operator,
						reason: values.reason,
					},
					error_handlers: get_planning_error_handlers(),
				});
				dialog.hide();
				await this.refresh();
			},
		});
		dialog.show();
	}

	bind_more_menu($menu) {
		$menu.find(".se-more").on("click", (event) => {
			event.preventDefault();
			event.stopPropagation();
			this.close_card_menus($menu);
			$menu.toggleClass("show");
			if ($menu.hasClass("show")) this.position_card_menu($menu);
		});
		$menu.on("click", (event) => event.stopPropagation());
	}

	render_pending_column(cards) {
		const $column = this.make_column(__("Pending for Planning"), "", `${cards.length} ${__("Operations")}`, "pending");
		$column.addClass("pending-column");
		const $body = $column.find(".se-column-body");
		if (!cards.length) {
			$body.append(this.make_empty_state(__("No pending operations")));
		}
		for (const card of cards) {
			$body.append(this.make_card(card));
		}
		this.$board.append($column);
	}

	render_day_column(day) {
		const today = frappe.datetime.get_today();
		const $column = this.make_column(
			day.short_label,
			frappe.datetime.str_to_user(day.date),
			`${day.operation_count} ${__("Operations")}`,
			day.date
		);
		if (day.date === today) {
			$column.addClass("today");
		}
		const $body = $column.find(".se-column-body");
		for (const group of day.groups || []) {
			const group_color = CATEGORY_COLOR_CLASSES[group.color] || "";
			const $group = $(`
				<div class="se-group">
					<div class="se-group-title ${frappe.utils.escape_html(group_color)}">
						<span>${frappe.utils.escape_html(group.category)}</span>
						<strong>${frappe.utils.escape_html(group.count)}</strong>
					</div>
				</div>
			`);
			for (const workstation of group.workstations || []) {
				const capacity = workstation.capacity || {};
				const utilization = capacity.utilization === null || capacity.utilization === undefined
					? __("Utilization N/A")
					: `${se_format_number(capacity.utilization, 1)}% ${__("utilization")}`;
				const utilization_status = get_utilization_status(capacity.utilization);
				const capacity_label = capacity.configured
					? `${se_format_number(capacity.planned_hours, 1)}h / ${se_format_number(capacity.capacity_hours, 1)}h ${__("planned")} • ${se_format_number(capacity.remaining_hours, 1)}h ${__("remaining")} • ${utilization}`
					: capacity.message || "";
				const $workstation = $(`
					<div class="se-workstation-group" data-workstation="${frappe.utils.escape_html(workstation.workstation)}">
						<div class="se-workstation" title="${frappe.utils.escape_html(workstation.workstation)}">
							<span>${frappe.utils.escape_html(workstation.workstation)}</span>
							${capacity_label ? `<small class="se-capacity-${utilization_status}">${frappe.utils.escape_html(capacity_label)}</small>` : ""}
						</div>
					</div>
				`);
				this.bind_workstation_drop($workstation, day.date, workstation.workstation);
				for (const card of workstation.cards || []) {
					$workstation.append(this.make_card(card));
				}
				$group.append($workstation);
			}
			$body.append($group);
		}
		if (!day.operation_count) {
			$body.append(this.make_empty_state(__("Drop operation here")));
		}
		this.$board.append($column);
	}

	make_column(title, date, count, date_key) {
		const $column = $(`
			<div class="se-column day-column" data-date="${frappe.utils.escape_html(date_key)}">
				<div class="se-column-header day-header">
					<div>
						<div class="se-column-title">${frappe.utils.escape_html(title)}</div>
						<div class="se-column-date">${frappe.utils.escape_html(date || "")}</div>
					</div>
					<div class="se-column-meta">
						<div class="se-column-count">${frappe.utils.escape_html(count || "")}</div>
					</div>
				</div>
				<div class="se-column-body day-drop-zone"></div>
			</div>
		`);
		if (date_key !== "pending" && this.state.board?.can_manage_planning) {
			const $body = $column.find(".se-column-body");
			$body.on("dragover", (event) => {
				event.preventDefault();
				$body.addClass("drag-over");
				$column.addClass("drag-over");
			});
			$body.on("dragleave", () => {
				$body.removeClass("drag-over");
				$column.removeClass("drag-over");
			});
			$body.on("drop", (event) => {
				event.preventDefault();
				$body.removeClass("drag-over");
				$column.removeClass("drag-over");
				const payload = JSON.parse(event.originalEvent.dataTransfer.getData("application/json"));
				this.open_schedule_dialog(payload, date_key);
			});
		}
		return $column;
	}

	bind_workstation_drop($workstation, date_key, workstation) {
		if (!this.state.board?.can_manage_planning) return;
		$workstation.on("dragover", (event) => {
			event.preventDefault();
			event.stopPropagation();
			$workstation.addClass("drag-over");
		});
		$workstation.on("dragleave", () => $workstation.removeClass("drag-over"));
		$workstation.on("drop", async (event) => {
			event.preventDefault();
			event.stopPropagation();
			$workstation.removeClass("drag-over");
			const card = JSON.parse(event.originalEvent.dataTransfer.getData("application/json"));
			await this.handle_workstation_drop(card, date_key, workstation);
		});
	}

	async handle_workstation_drop(card, date_key, workstation) {
		const is_packing = String(card.category || "").toLowerCase() === "packing"
			|| String(card.operation || "").toLowerCase().includes("pack");
		if (is_packing && !card.planned_date) {
			await this.open_schedule_dialog(card, date_key, workstation);
			return;
		}
		if (card.planned_date && card.planned_start) {
			const scheduled = await this.schedule_with_capacity_check({
					plan_entry: card.id,
					planned_date: date_key,
					workstation,
					planned_start: normalize_schedule_time(get_time_from_datetime(card.planned_start) || "09:00"),
					duration_hours: card.duration_hours || 1,
					priority: card.priority,
					planned_employee: card.operator_employee,
			});
			if (scheduled) await this.refresh();
			return;
		}
		await this.open_schedule_dialog(card, date_key, workstation);
	}

	async schedule_with_capacity_check(args) {
		const response = await frappe.call({
			method: `${this.method}.check_schedule_capacity`,
			args: {
				plan_entry: args.plan_entry,
				planned_date: args.planned_date,
				workstation: args.workstation,
				planned_start: args.planned_start,
				duration_hours: args.duration_hours,
				override_capacity: args.override_capacity,
				roll_ids: args.roll_ids,
				material_receipt_ids: args.material_receipt_ids,
				operation_output_identities: args.operation_output_identities,
				physical_output_identities: args.physical_output_identities,
			},
			error_handlers: get_planning_error_handlers(),
		});
		const projection = response.message || {};
		if (flt(projection.planned_hours) > 0) {
			args.duration_hours = flt(projection.planned_hours);
		}
		if (
			projection.status === "duration_insufficient"
			|| (projection.working_hours_status && projection.working_hours_status !== "ok")
			|| projection.scheduling_conflict_blocked
		) {
			frappe.msgprint({
				title: __("Invalid Workstation Schedule"),
				indicator: "red",
				message: capacity_summary_html(projection),
			});
			return false;
		}
		if (!capacity_projection_is_schedulable(projection)) {
			frappe.msgprint({
				title: __("Capacity Verification Required"),
				indicator: "red",
				message: capacity_summary_html(projection),
			});
			return false;
		}
		if (projection.requires_confirmation) {
			if (!args.override_capacity) {
				await this.show_capacity_decision(
					__("Workstation Capacity Overload"),
					`${capacity_projection_html(projection)}<p>${__("Enable Override capacity warning only if you have authorization to continue.")}</p>`,
					false
				);
				return false;
			}
			if (!projection.can_confirm || !projection.confirmation_token) {
				frappe.msgprint({
					title: __("Workstation Capacity Overload"),
					indicator: "red",
					message: `${capacity_projection_html(projection)}<p>${__("Only an authorized Manufacturing Manager can continue with this overload.")}</p>`,
				});
				return false;
			}
			const proceed = await this.show_capacity_decision(
				__("Workstation Capacity Overload"),
				capacity_projection_html(projection),
				true
			);
			if (!proceed) return false;
			args.capacity_confirmation_token = projection.confirmation_token;
		}
		await frappe.call({
			method: `${this.method}.schedule_operation`,
			args,
			error_handlers: get_planning_error_handlers(),
		});
		return true;
	}

	show_capacity_decision(title, message, allow_continue) {
		return new Promise((resolve) => {
			let settled = false;
			const finish = (result) => {
				if (settled) return;
				settled = true;
				dialog.hide();
				resolve(result);
			};
			const dialog = new frappe.ui.Dialog({
				title,
				fields: [{ fieldtype: "HTML", options: message }],
				primary_action_label: allow_continue ? __("Continue Anyway") : __("Close"),
				primary_action: () => finish(Boolean(allow_continue)),
				secondary_action_label: __("Cancel"),
				secondary_action: () => finish(false),
			});
			dialog.$wrapper.on("hidden.bs.modal", () => {
				if (!settled) {
					settled = true;
					resolve(false);
				}
			});
			dialog.show();
		});
	}

	make_card(card) {
		const is_pending = !card.planned_date;
		const is_material = card.plan_type === "Required Material";
		const qty = is_material
			? `${cint(card.planned_batches)} ${__("batches")}`
			: `${se_format_meter(card.qty)} m`;
		const weight = card.planned_weight_kg
			? `${se_format_number(card.planned_weight_kg, 3)} ${is_material ? card.uom || "" : "Kg"}`
			: "";
		const released_qty = get_released_qty_label(card);
		const category_class = CATEGORY_COLOR_CLASSES[card.category_color] || "category-other";
		const effective_status = get_card_status(card);
		const can_manage_planning = Boolean(this.state.board?.can_manage_planning);
		const completed_operation = effective_status === "Completed";
		const status_class = `status-${String(effective_status || "Pending").toLowerCase().replace(/\s+/g, "-")}`;
		const status_label = get_status_label(effective_status);
		const qc_badge = get_qc_badge_html(card);
		const product_line = [is_material ? card.material_type : card.size, card.item_name || card.finished_item].filter(Boolean).join(" • ");
		const qty_line = [qty, weight, released_qty].filter(Boolean).join(" • ");
		const planned_time = get_planned_time_label(card);
		const workstation_label = card.workstation || __("Not Assigned");
		const capacity = card.machine_capacity || {};
		const capacity_details = get_machine_capacity_labels(capacity);
		const material_trace = is_material
			? `<div class="se-card-time">${__("WO")}: ${frappe.utils.escape_html(card.work_order || "-")} • ${__("BOM")}: ${frappe.utils.escape_html(card.bom_no || "-")}</div>
				<div class="se-card-time">${__("Employee")}: ${frappe.utils.escape_html(card.operator_name || "-")} • ${__("Shift")}: ${frappe.utils.escape_html(card.shift || "-")}</div>`
			: "";
		const tooltip = [
			card.production,
			card.item_name || card.finished_item,
			workstation_label,
			card.operation,
			card.operator_name && `${__("Operator")}: ${card.operator_name}`,
			card.planned_start && `${__("Start")}: ${card.planned_start}`,
			card.duration_hours && `${__("Hours")}: ${se_format_number(card.duration_hours, 2)}`,
			...capacity_details.tooltip,
		]
			.filter(Boolean)
			.join("\n");
		const $card = $(`
			<div class="se-card plan-card ${category_class} ${is_pending ? "pending-card" : ""}" draggable="true" title="${frappe.utils.escape_html(tooltip)}">
				<div class="se-card-head">
					<span class="se-card-operation-title">${frappe.utils.escape_html(card.operation || "")}</span>
					<span class="se-sequence-badge">${is_material ? __("MAT") : `#${frappe.utils.escape_html(card.operation_sequence || "")}`}</span>
				</div>
				<div class="se-card-status-row">
					<span class="se-status-pill ${status_class}">${frappe.utils.escape_html(status_label)}</span>
					${qc_badge}
				</div>
				<div class="se-card-main">
					<div class="se-card-workstation" title="${frappe.utils.escape_html(workstation_label)}">
						<span>${__("Workstation")}:</span> ${frappe.utils.escape_html(workstation_label)}
					</div>
					<div class="se-product-name" title="${frappe.utils.escape_html(product_line)}">${frappe.utils.escape_html(product_line)}</div>
					<div class="se-card-qty">${frappe.utils.escape_html(qty_line)}</div>
					${capacity_details.html}
					${material_trace}
					${this.get_status_line_html(card, planned_time, status_class)}
				</div>
				<div class="se-card-actions">
					${this.get_primary_action_html(card, is_pending, status_class)}
					<div class="dropdown se-card-menu">
						<button class="btn btn-xs btn-default se-icon-btn se-more" data-toggle="dropdown" aria-label="${__("More actions")}" title="${__("More actions")}">⋯</button>
						<ul class="dropdown-menu dropdown-menu-right">
							<li><a class="dropdown-item se-view" href="#">${__("View Details")}</a></li>
							${is_material ? `<li><a class="dropdown-item se-open-work-order" href="#">${__("Open Work Order")}</a></li>` : ""}
							<li><a class="dropdown-item se-edit" href="#">${__("Edit")}</a></li>
							${card.workstation && can_change_workstation(card) ? `<li><a class="dropdown-item se-change-workstation" href="#">${__("Change Workstation")}</a></li>` : ""}
							${!is_material ? `<li><a class="dropdown-item se-plan-all" href="#">${__("Plan Full Route")}</a></li>` : ""}
							${!is_pending ? `<li><a class="dropdown-item se-unplan" href="#">${__("Unplan")}</a></li>` : ""}
							${can_manage_planning && !completed_operation ? `<li><a class="dropdown-item se-change-operator" href="#">${__("Change Operator")}</a></li>` : can_manage_planning ? `<li><span class="dropdown-item disabled" title="${__("Completed operations cannot be reassigned because execution history must be preserved.")}">${__("Change Operator")}</span></li>` : ""}
							<li><a class="dropdown-item se-open-production" href="#">${__("Open Production")}</a></li>
						</ul>
					</div>
				</div>
			</div>
		`);
		$card.on("dragstart", (event) => {
			$card.addClass("dragging");
			event.originalEvent.dataTransfer.setData("application/json", JSON.stringify(card));
		});
		$card.on("dragend", () => $card.removeClass("dragging"));
		$card.find(".dropdown-item").on("click", (event) => {
			event.preventDefault();
			this.close_card_menus();
		});
		$card.find(".se-more").on("click", (event) => {
			event.preventDefault();
			event.stopPropagation();
			const $menu = $(event.currentTarget).closest(".se-card-menu");
			this.close_card_menus($menu);
			$menu.toggleClass("show");
			if ($menu.hasClass("show")) {
				this.position_card_menu($menu);
			}
		});
		$card.find(".se-card-menu").on("click", (event) => event.stopPropagation());
		$card.find(".se-view").on("click", () =>
			is_material
				? frappe.set_route("Form", "SmartEdge Production Plan Entry", card.id)
				: this.open_production_drawer(card.production, card)
		);
		$card.find(".se-open-work-order").on("click", () => frappe.set_route("Form", "Work Order", card.work_order));
		$card.find(".se-edit, .se-plan").on("click", () => this.open_schedule_dialog(card, card.planned_date || this.state.week_start));
		$card.find(".se-change-workstation").on("click", () =>
			this.open_schedule_dialog(card, card.planned_date || this.state.week_start, card.workstation, true)
		);
		$card.find(".se-change-operator").on("click", () => this.open_change_operator_dialog(card));
		$card.find(".se-plan-all").on("click", () => this.plan_full_production(card));
		$card.find(".se-unplan").on("click", () => this.unplan(card));
		$card.find(".se-open-production").on("click", () => frappe.set_route("Form", "Final EB BOM Generator", card.production));
		$card.find(".se-start").on("click", () => this.open_start_dialog(card));
		$card.find(".se-pause").on("click", () => this.pause_production_job(card));
		$card.find(".se-resume").on("click", () => this.resume_production_job(card));
		$card.find(".se-complete").on("click", () => this.open_complete_dialog(card));
		$card.find(".se-qc-decision").on("click", () => this.open_qc_decision_dialog(card));
		$card.find(".se-qc-resubmit").on("click", () => this.resubmit_qc_rework(card));
		$card.find(".se-qc-view").on("click", () => this.view_qc(card));
		return $card;
	}

	close_card_menus($except = null) {
		const $menus = $except ? this.$body.find(".se-card-menu.show").not($except) : this.$body.find(".se-card-menu.show");
		$menus.removeClass("show drop-up");
		$menus.find(".dropdown-menu").removeAttr("style");
	}

	position_card_menu($menu) {
		const $dropdown = $menu.find(".dropdown-menu");
		const trigger_rect = $menu.find(".se-more")[0].getBoundingClientRect();
		const menu_width = Math.max($dropdown.outerWidth() || 170, 170);
		const menu_height = Math.max($dropdown.outerHeight() || 150, 150);
		const gutter = 8;
		let top = trigger_rect.bottom + gutter;
		let left = trigger_rect.right - menu_width;
		if (top + menu_height > window.innerHeight - gutter) {
			top = trigger_rect.top - menu_height - gutter;
			$menu.addClass("drop-up");
		}
		left = Math.max(gutter, Math.min(left, window.innerWidth - menu_width - gutter));
		$dropdown.css({
			position: "fixed",
			top: `${Math.max(gutter, top)}px`,
			left: `${left}px`,
			right: "auto",
			zIndex: 1050,
		});
	}

	get_primary_action_html(card, is_pending, status_class) {
		const status = get_card_status(card);
		const qc_status = card.qc_status;
		const can_manage_planning = Boolean(this.state.board?.can_manage_planning);
		const receive_button = card.barcode_receiving_enabled && !["Completed", "Cancelled"].includes(status)
			? `<button class="btn btn-xs btn-default se-receive-material-primary">▣ ${__("Scan / Receive Material")}</button>` : "";
		if (card.barcode_receiving_enabled && !["Completed", "Cancelled"].includes(status) && flt(card.awaiting_receipt_quantity) > 0) {
			return `<button class="btn btn-xs btn-primary se-receive-material-primary">▣ ${__("Scan / Receive Material")}</button>`;
		}
		if (card.is_qc && !is_pending) {
			if (!card.qc_can_review) {
				return `<button class="btn btn-xs btn-default" disabled>${__("QC Action Restricted")}</button>`;
			}
			if (qc_status === "Under Review") {
				if (card.qc_eligible_qty != null && flt(card.qc_eligible_qty) <= 0) {
					return `<button class="btn btn-xs btn-default" disabled>${__("Awaiting QC / Rework")}</button>`;
				}
				return `<button class="btn btn-xs btn-primary se-qc-decision">${__("Submit QC Decision")}</button>`;
			}
			if (qc_status === "Rework Required") {
				return `<button class="btn btn-xs btn-primary se-qc-resubmit">${__("Resubmit Rework")}</button>`;
			}
			if (["Accepted", "Rejected"].includes(qc_status)) {
				return `<button class="btn btn-xs btn-default se-qc-view">${__("View QC Details")}</button>`;
			}
			if (qc_status === "Pending") {
				return `<button class="btn btn-xs btn-primary se-start">▶ ${__("Start QC Review")}</button>`;
			}
		}
		if (card.packing_operation_status === "Partially Completed") {
			if (can_manage_planning && flt(card.packing_available_qty_meter) > 0) {
				return `<button class="btn btn-xs btn-primary se-plan-remaining">${__("Plan Remaining Packing")}</button>`;
			}
			return `<button class="btn btn-xs btn-default" disabled>${__("Awaiting QC / Rework")}</button>`;
		}
		if (status === "Completed") {
			return `<span class="se-state-pill ${status_class}">✓</span>`;
		}
		if (status === "Cancelled") {
			return `<span class="se-state-pill ${status_class}">×</span>`;
		}
		if (card.work_order_missing) {
			return `<button class="btn btn-xs btn-default" disabled title="${frappe.utils.escape_html(card.work_order_warning || "")}">${__("Unavailable")}</button>`;
		}
		if (is_pending) {
			return can_manage_planning
				? `${receive_button}<button class="btn btn-xs btn-primary se-plan">${__("Plan")}</button>`
				: `${receive_button}<button class="btn btn-xs btn-default" disabled>${__("Awaiting Planning")}</button>`;
		}
		if (status === "In Progress") {
			return `
				<button class="btn btn-xs btn-default se-pause">${__("Pause")}</button>
				<button class="btn btn-xs btn-primary se-complete">${__("Complete Process")}</button>
			`;
		}
		if (status === "Paused") {
			return `
				<button class="btn btn-xs btn-default se-resume">${__("Resume")}</button>
				<button class="btn btn-xs btn-primary se-complete">${__("Complete Process")}</button>
			`;
		}
		if (card.start_allowed === false) {
			const reason = frappe.utils.escape_html(card.start_block_reason || __("Schedule the operation before starting production."));
			return `<button class="btn btn-xs btn-primary se-start" disabled title="${reason}" aria-label="${reason}">▶ ${__("Start")}</button>`;
		}
		const start_label = card.is_qc ? __("Start QC Review") : __("Start");
		return `<button class="btn btn-xs btn-primary se-start" title="${frappe.utils.escape_html(start_label)}" aria-label="${frappe.utils.escape_html(start_label)}">▶ ${frappe.utils.escape_html(start_label)}</button>`;
	}

	get_status_line_html(card, planned_time, status_class) {
		const status = get_card_status(card);
		if (card.packing_operation_status === "Partially Completed") {
			const packed = `${se_format_meter(card.packing_packed_qty_meter)} m ${__("packed")}`;
			const available = flt(card.packing_available_qty_meter) > 0
				? ` • ${se_format_meter(card.packing_available_qty_meter)} m ${__("available for Packing")}`
				: "";
			return `<div class="se-card-time">${__("Partially Completed")} • ${packed}${available}</div>`;
		}
		if (status === "In Progress") {
			const running_label = card.operator_name
				? `${__("RUNNING")} • ${frappe.utils.escape_html(card.operator_name)}`
				: __("RUNNING");
			return `
				<div class="se-running-line ${status_class}">● ${running_label}</div>
				${get_timer_html(card, true)}
			`;
		}
		if (status === "Paused") {
			const reason = card.downtime_reason ? frappe.utils.escape_html(card.downtime_reason) : __("Paused");
			const employee = card.operator_name ? `<div class="se-running-line">${__("Employee")}: ${frappe.utils.escape_html(card.operator_name)}</div>` : "";
			return `
				<div class="se-card-time" title="${reason}">${__("PAUSED")} — ${reason}</div>
				${employee}
				${get_timer_html(card, false)}
				${get_downtime_timer_html(card)}
			`;
		}
		if (status === "Completed") {
			return `
				<div class="se-card-time">${__("Completed")}${planned_time ? ` • ${frappe.utils.escape_html(planned_time)}` : ""}</div>
				${get_timer_html(card, false)}
			`;
		}
		if (card.job_completion_type === "Partial Completion" || card.work_order_is_partial) {
			const remaining = get_remaining_qty_label(card);
			const start_block = card.start_allowed === false && card.start_block_reason
				? `<div class="se-card-time">${frappe.utils.escape_html(card.start_block_reason)}</div>`
				: "";
			return `
				<div class="se-card-time">${__("Partially Completed")}${remaining ? ` • ${frappe.utils.escape_html(remaining)}` : ""}</div>
				${start_block}
				${get_timer_html(card, false)}
			`;
		}
		if (card.start_allowed === false && card.start_block_reason) {
			return `
				${planned_time ? `<div class="se-card-time">${__("Planned")} ${frappe.utils.escape_html(planned_time)}</div>` : ""}
				<div class="se-card-time">${frappe.utils.escape_html(card.start_block_reason)}</div>
			`;
		}
		if (status === "Ready") {
			const released = get_released_qty_label(card);
			return `<div class="se-card-time">${__("Ready")}${released ? ` • ${frappe.utils.escape_html(released)}` : ""}</div>`;
		}
		if (planned_time) {
			return `<div class="se-card-time">${__("Planned")} ${frappe.utils.escape_html(planned_time)}</div>`;
		}
		return `<div class="se-card-time">${__("Pending workstation schedule")}</div>`;
	}

	async plan_remaining_packing(card) {
		if (!this.state.board?.can_manage_planning || card.packing_operation_status !== "Partially Completed") return;
		try {
			const response = await frappe.call({
				method: `${this.method}.create_remaining_packing_plan`,
				args: { plan_entry: card.id },
			});
			const plan_entry = response.message?.plan_entry;
			if (!plan_entry) return;
			await this.refresh();
			const follow_up = (this.state.board?.all_operations || []).find((operation) => operation.id === plan_entry);
			if (follow_up) {
				await this.open_schedule_dialog(follow_up, follow_up.planned_date || this.state.week_start, follow_up.workstation);
			}
		} catch (error) {
			frappe.msgprint({ title: __("Unable to Plan Remaining Packing"), message: error.message || error });
		}
	}

	make_empty_state(message) {
		return $(`
			<div class="se-empty">
				<span class="se-empty-icon">↧</span>
				<span>${frappe.utils.escape_html(message)}</span>
			</div>
		`);
	}

	async open_schedule_dialog(card, date_key, default_workstation = null, changing_workstation = false) {
		if (!this.state.board?.can_manage_planning) return;
		const response = await frappe.call({
			method: `${this.method}.get_compatible_workstations`,
			args: {
				operation: card.operation,
				operation_row: card.operation_row,
				include_all_active: 1,
			},
		});
		const workstations = response.message || [];
		if (card.plan_type === "Required Material" && card.workstation && !workstations.includes(card.workstation)) {
			workstations.unshift(card.workstation);
		}
		if (!workstations.length) {
			frappe.throw(__("No compatible Workstation found for Operation {0}.", [card.operation]));
		}
		const site_now = get_schedule_site_now();
		const has_saved_schedule = Boolean(card.planned_date);
		const default_date = has_saved_schedule ? card.planned_date : site_now.date;
		const default_start = has_saved_schedule
			? normalize_schedule_time(get_schedule_time_from_datetime(card.planned_start)) || site_now.time
			: site_now.time;
		const default_duration = card.duration_hours || 1;
		const workstation_editable = !card.workstation || can_change_workstation(card);
		const receiving_enabled = Boolean(card.barcode_receiving_enabled && !changing_workstation);
		let receiving_context = receiving_enabled ? (await frappe.call({
			method: "smart_edge_custom.manufacturing.material_receiving.get_receiving_context",
			args: { destination_plan_entry: card.id },
		})).message || { candidates: [], received_quantity: 0, pending_quantity: 0 } : null;
		const is_packing = String(card.category || card.planning_category || "").toLowerCase() === "packing"
			|| String(card.operation || "").toLowerCase().includes("pack");
		let packing_roll_context = null;
		let selected_packing_roll_ids = [];
		if (is_packing) {
			const roll_response = await frappe.call({
				method: "smart_edge_custom.manufacturing.roll_tracking.get_packing_roll_context",
				args: { plan_entry: card.id },
				error_handlers: get_planning_error_handlers(),
			});
			packing_roll_context = roll_response.message || { eligible_rolls: [], reserved_rolls: [] };
			selected_packing_roll_ids = (packing_roll_context.reserved_rolls || []).map((row) => row.name);
		}
		let selected_received_physical_ids = new Set(
			(receiving_context?.candidates || [])
				.filter((row) => flt(row.received_quantity) > 0 && flt(row.pending_quantity) <= 0.000001)
			.filter((row) => !row.is_packed)
			.map((row) => row.unique_physical_identity)
				.filter(Boolean)
		);
		const dialog = new frappe.ui.Dialog({
			title: changing_workstation ? __("Change Workstation") : __("Plan Operation"),
			fields: [
				{ fieldtype: "Data", fieldname: "operation", label: __("Operation"), read_only: 1, default: card.operation },
				...(receiving_enabled ? [
					{ fieldtype: "Section Break", label: __("Material Receiving") },
					{ fieldtype: "HTML", fieldname: "receiving_summary", options: "" },
					{ fieldtype: "Data", fieldname: "receiving_barcode", label: __("Scan / Enter Barcode"), description: __("Scan a physical identity for an unambiguous receipt, or enter a business barcode and select the exact roll/lot.") },
					{ fieldtype: "HTML", fieldname: "receiving_candidates", options: "" },
				] : []),
				{ fieldtype: "Date", fieldname: "planned_date", label: __("Date"), reqd: 1, default: default_date },
				{
					fieldtype: "Link",
					fieldname: "workstation",
					label: __("Workstation"),
					options: "Workstation",
					reqd: 1,
					default: default_workstation || card.workstation || workstations[0],
					read_only: !workstation_editable,
					get_query: () => ({ filters: { disabled: 0 } }),
				},
				{
					fieldtype: "Link",
					fieldname: "planned_employee",
					label: __("Operator"),
					options: "Employee",
					reqd: 1,
					default: card.operator_employee,
					get_query: () => ({ filters: { status: "Active", ...(card.company ? { company: card.company } : {}) } }),
				},
				{ fieldtype: "Time", fieldname: "planned_start", label: __("Planned Start"), reqd: 1, default: default_start },
				{
					fieldtype: "Float",
					fieldname: "duration_hours",
					label: __("Expected Duration (Hours)"),
					reqd: 1,
					default: default_duration,
				},
				{
					fieldtype: "Data",
					fieldname: "planned_end",
					label: __("Planned End"),
					read_only: 1,
				},
				{ fieldtype: "HTML", fieldname: "capacity_summary", options: "" },
				...(is_packing ? [
					{ fieldtype: "Section Break", label: __("QC-approved Whole Rolls") },
					{ fieldtype: "HTML", fieldname: "packing_rolls", options: "" },
					{ fieldtype: "Float", fieldname: "packing_roll_quantity", label: __("Selected Packing Quantity (m)"), read_only: 1, default: 0 },
				] : []),
				{ fieldtype: "Check", fieldname: "override_sequence", label: __("Override sequence warning") },
				{ fieldtype: "Check", fieldname: "override_capacity", label: __("Override capacity warning") },
			],
			primary_action_label: __("Schedule"),
			primary_action: async (values) => {
				if (!validate_schedule_in_browser(values.planned_date, values.planned_start)) return;
				if (is_packing && !selected_packing_roll_ids.length) {
					frappe.msgprint({ title: __("Packing Rolls Required"), indicator: "red", message: __("Select at least one QC-approved whole roll.") });
					return;
				}
				const selected_received_rows = (receiving_context?.candidates || []).filter((row) => selected_received_physical_ids.has(row.unique_physical_identity));
				if (receiving_enabled && !selected_received_rows.length) {
					frappe.msgprint({ title: __("Received Material Required"), indicator: "red", message: __("Select at least one fully received physical output before scheduling.") });
					return;
				}
				const scheduled = await this.schedule_with_capacity_check({
							plan_entry: card.id,
							planned_date: values.planned_date,
							workstation: values.workstation,
							planned_start: normalize_schedule_time(values.planned_start),
							duration_hours: values.duration_hours,
							planned_employee: values.planned_employee,
							priority: card.priority,
							override_sequence: values.override_sequence,
							override_capacity: values.override_capacity,
							roll_ids: is_packing ? JSON.stringify(selected_packing_roll_ids) : undefined,
							material_receipt_ids: receiving_enabled ? JSON.stringify([...new Set(selected_received_rows.flatMap((row) => row.material_receipt_ids || []))]) : undefined,
							operation_output_identities: receiving_enabled ? JSON.stringify([...new Set(selected_received_rows.map((row) => row.operation_output_identity).filter(Boolean))]) : undefined,
							physical_output_identities: receiving_enabled ? JSON.stringify(selected_received_rows.map((row) => row.unique_physical_identity).filter(Boolean)) : undefined,
				});
				if (!scheduled) return;
				dialog.hide();
				await this.refresh();
			},
		});
		let receiving_schedule_ready = !receiving_enabled || selected_received_physical_ids.size > 0;
		const render_receiving_context = () => {
			if (!receiving_enabled) return;
			const rows = receiving_context?.candidates || [];
			dialog.fields_dict.receiving_barcode?.$wrapper.toggle(flt(receiving_context?.pending_quantity) > 0.000001);
			dialog.fields_dict.receiving_candidates?.$wrapper.prev(".se-receive-scanned").toggle(flt(receiving_context?.pending_quantity) > 0.000001);
			const selected_quantity = rows.filter((row) => selected_received_physical_ids.has(row.unique_physical_identity)).reduce((sum, row) => sum + flt(row.received_quantity), 0);
			dialog.fields_dict.receiving_summary.$wrapper.html(`<div class="se-receiving-summary"><strong>${__("Received")}: ${se_format_meter(receiving_context?.received_quantity || 0)} m</strong> · <strong>${__("Pending")}: ${se_format_meter(receiving_context?.pending_quantity || 0)} m</strong> · <strong>${__("Selected for Planning")}: ${se_format_meter(selected_quantity)} m</strong></div>`);
			dialog.fields_dict.receiving_candidates.$wrapper.html(`<div class="se-receiving-candidate-table"><table class="table table-bordered"><thead><tr><th>${__("Select")}</th><th>${__("Roll / Lot")}</th><th>${__("Barcode")}</th><th>${__("Source")}</th><th>${__("Expected")}</th><th>${__("Received")}</th><th>${__("Status")}</th></tr></thead><tbody>${rows.map((row) => { const packed = Boolean(row.is_packed); const received = row.pending_quantity <= 0.000001 && row.received_quantity > 0; return `<tr class="${packed ? "se-receiving-completed" : ""}"><td>${received && !packed ? `<input type="checkbox" class="se-plan-received-check" data-physical="${frappe.utils.escape_html(row.unique_physical_identity)}" ${selected_received_physical_ids.has(row.unique_physical_identity) ? "checked" : ""}>` : packed ? "✓" : "—"}</td><td>${frappe.utils.escape_html(row.name)}</td><td>${row.pending_quantity > 0 && !packed ? `<input type="text" class="form-control input-sm se-plan-receive-row-barcode" data-physical="${frappe.utils.escape_html(row.unique_physical_identity)}" placeholder="${frappe.utils.escape_html(row.unique_physical_identity)}">` : "—"}</td><td>${frappe.utils.escape_html(row.source_operation || "")}</td><td>${se_format_uom_quantity(row.source_quantity, row.uom)}</td><td>${se_format_uom_quantity(row.received_quantity, row.uom)}</td><td>${frappe.utils.escape_html(row.receiving_status || "Awaiting Receipt")}</td></tr>`; }).join("")}</tbody></table>${!rows.length ? `<div class="text-muted">${__("No eligible incoming rolls or Production Lots are available yet.")}</div>` : ""}</div>`);
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-plan-received-check").on("change", (event) => {
				const physical = event.currentTarget.dataset.physical;
				if (event.currentTarget.checked) selected_received_physical_ids.add(physical);
				else selected_received_physical_ids.delete(physical);
				receiving_schedule_ready = selected_received_physical_ids.size > 0;
				render_receiving_context();
				refresh_capacity_summary();
			});
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-receive-candidate").on("click", async (event) => {
				const $row = $(event.currentTarget).closest("tr");
				const physical = event.currentTarget.dataset.physical;
				await receive_candidate(physical, $row.find(".se-plan-receive-row-barcode").val());
			});
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-plan-receive-row-barcode").on("input", (event) => {
				$(event.currentTarget).closest("tr").find(".se-receive-candidate").prop("disabled", !String(event.currentTarget.value || "").trim());
			});
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-plan-receive-row-barcode").on("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); receive_scanned(event.currentTarget.value); } });
			receiving_schedule_ready = selected_received_physical_ids.size > 0;
			const primary = dialog.get_primary_btn && dialog.get_primary_btn();
			primary?.prop("disabled", !receiving_schedule_ready);
		};
		const receive_candidate = async (physical_identity, scanned_barcode) => {
			try {
				const row = (receiving_context?.candidates || []).find((candidate) => candidate.unique_physical_identity === physical_identity);
				if (!row || row.pending_quantity <= 0) frappe.throw(__("This physical output has already been received."));
				scanned_barcode = String(scanned_barcode || "").trim();
				if (!scanned_barcode) frappe.throw(__("Scan or enter the barcode for the selected physical output."));
				await frappe.call({
					method: "smart_edge_custom.manufacturing.material_receiving.confirm_material_receipt",
					args: { destination_plan_entry: card.id, business_barcode: scanned_barcode, unique_physical_identity: physical_identity, operation_output_identity: row.operation_output_identity, received_quantity: row.pending_quantity, idempotency_key: `plan-receipt-${card.id}-${physical_identity}-${row.pending_quantity}` },
				});
				receiving_context = (await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.get_receiving_context", args: { destination_plan_entry: card.id } })).message || receiving_context;
				render_receiving_context();
				dialog.fields_dict.receiving_barcode.$input?.val("").focus();
				refresh_capacity_summary();
			} catch (error) {
				frappe.msgprint({ title: __("Material Receipt Rejected"), indicator: "red", message: get_server_error_message(error, __("The material receipt could not be confirmed.")) });
			}
		};
		const receive_scanned_barcode = async () => {
			const barcode = String(dialog.get_value("receiving_barcode") || "").trim();
			if (!barcode) return;
			try {
				let response;
				try {
					response = await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.scan_physical_barcode", args: { destination_plan_entry: card.id, physical_barcode: barcode } });
				} catch (physical_error) {
					response = await frappe.call({ method: "smart_edge_custom.manufacturing.material_receiving.scan_business_barcode", args: { destination_plan_entry: card.id, business_barcode: barcode } });
				}
				const candidates = response.message?.candidates || [response.message];
				if (candidates.length !== 1) {
					dialog.fields_dict.receiving_candidates.$wrapper.prepend(`<div class="alert alert-warning">${__("Business barcode is ambiguous. Select one physical roll or Production Lot from the table.")}</div>`);
					return;
				}
				await receive_candidate(candidates[0].unique_physical_identity);
			} catch (error) {
				frappe.msgprint({ title: __("Barcode Not Received"), indicator: "red", message: get_server_error_message(error, __("The barcode did not identify an eligible physical output.")) });
			}
		};
		normalize_time_control(dialog.fields_dict.planned_start);
		dialog.show();
		dialog.$wrapper.find(".modal-dialog").addClass("se-wide-dialog");
		if (receiving_enabled) {
			dialog.fields_dict.receiving_candidates.$wrapper.before(`<button type="button" class="btn btn-sm btn-primary se-receive-scanned" disabled>${__("Receive")}</button>`);
			dialog.fields_dict.receiving_candidates.$wrapper.find(".se-receive-scanned").on("click", receive_scanned_barcode);
			dialog.fields_dict.receiving_barcode.$input?.on("input", (event) => dialog.fields_dict.receiving_candidates.$wrapper.find(".se-receive-scanned").prop("disabled", !String(event.currentTarget.value || "").trim()));
			dialog.fields_dict.receiving_barcode.$input?.on("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); receive_scanned_barcode(); } });
			dialog.fields_dict.receiving_barcode.$input?.focus();
			render_receiving_context();
		}
		if (is_packing) {
			const rolls = [
				...(packing_roll_context?.eligible_rolls || []),
				...(packing_roll_context?.reserved_rolls || []),
			].filter((row, index, all) => all.findIndex((candidate) => candidate.name === row.name) === index);
			const render_packing_rolls = () => {
				const selected = new Set(selected_packing_roll_ids);
				const quantity = rolls.filter((row) => selected.has(row.name)).reduce((sum, row) => sum + flt(row.current_meter_quantity), 0);
				dialog.set_value("packing_roll_quantity", quantity);
				dialog.fields_dict.packing_rolls.$wrapper.html(rolls.length ? `
					<div class="se-packing-roll-selection">
						<table class="table table-bordered"><thead><tr><th></th><th>${__("Roll ID")}</th><th>${__("Current Quantity (m)")}</th><th>${__("Batch")}</th><th>${__("Destination")}</th><th>${__("Transfer Stock Entry")}</th><th>${__("Transfer Status")}</th></tr></thead><tbody>
						${rolls.map((row) => `<tr><td><input type="checkbox" class="se-packing-roll-check" data-roll-id="${frappe.utils.escape_html(row.name)}" ${selected.has(row.name) ? "checked" : ""}></td><td>${frappe.utils.escape_html(row.name)}</td><td>${se_format_meter(row.current_meter_quantity)}</td><td>${frappe.utils.escape_html(row.source_batch || "")}</td><td>${frappe.utils.escape_html(row.destination_warehouse || "")}</td><td>${row.transfer_stock_entry ? `<a href="/app/stock-entry/${encodeURIComponent(row.transfer_stock_entry)}" target="_blank">${frappe.utils.escape_html(row.transfer_stock_entry)}</a>` : ""}</td><td>${frappe.utils.escape_html(row.transfer_status || "Not Requested")}</td></tr>`).join("")}
						</tbody></table>
						${!rolls.length ? `<p class="text-danger">${__("No QC-approved whole rolls are available for Packing.")}</p>` : ""}
					</div>` : `<p class="text-danger">${__("No QC-approved whole rolls are available for Packing.")}</p>`);
				dialog.fields_dict.packing_rolls.$wrapper.find(".se-packing-roll-check").on("change", (event) => {
					const roll_id = event.currentTarget.dataset.rollId;
					if (event.currentTarget.checked) selected_packing_roll_ids = [...new Set([...selected_packing_roll_ids, roll_id])];
					else selected_packing_roll_ids = selected_packing_roll_ids.filter((id) => id !== roll_id);
					render_packing_rolls();
					refresh_capacity_summary();
				});
			};
			render_packing_rolls();
		}
		set_schedule_date_limits(dialog, "planned_date", "planned_start");
		const update_end = () => {
			const values = dialog.get_values(true) || {};
			dialog.set_value("planned_end", compute_planned_end(values.planned_start, values.duration_hours));
		};
		dialog.fields_dict.planned_start.df.onchange = update_end;
		dialog.fields_dict.duration_hours.df.onchange = update_end;
		dialog.fields_dict.planned_start.$input?.on("change", update_end);
		dialog.fields_dict.duration_hours.$input?.on("change", update_end);
		update_end();
		let capacity_request = 0;
		const set_schedule_button_state = (projection) => {
			const primary_button = dialog.get_primary_btn && dialog.get_primary_btn();
			if (!primary_button) return;
			const enabled = receiving_schedule_ready && capacity_projection_is_schedulable(projection);
			primary_button.prop("disabled", !enabled);
			primary_button.attr(
				"title",
				enabled ? "" : __("Capacity must be verified before scheduling this operation.")
			);
		};
		set_schedule_button_state({ status: "not_verified" });
		const refresh_capacity_summary = frappe.utils.debounce(async () => {
			const request_id = ++capacity_request;
			const values = dialog.get_values(true) || {};
			try {
				const response = await frappe.call({
					method: `${this.method}.check_schedule_capacity`,
					args: {
						plan_entry: card.id,
						planned_date: values.planned_date,
						workstation: values.workstation,
						planned_start: normalize_schedule_time(values.planned_start),
						duration_hours: values.duration_hours,
						override_capacity: values.override_capacity,
						roll_ids: is_packing ? JSON.stringify(selected_packing_roll_ids) : undefined,
						material_receipt_ids: receiving_enabled ? JSON.stringify((receiving_context?.candidates || []).filter((row) => selected_received_physical_ids.has(row.unique_physical_identity)).flatMap((row) => row.material_receipt_ids || [])) : undefined,
						operation_output_identities: receiving_enabled ? JSON.stringify((receiving_context?.candidates || []).filter((row) => selected_received_physical_ids.has(row.unique_physical_identity)).map((row) => row.operation_output_identity).filter(Boolean)) : undefined,
						physical_output_identities: receiving_enabled ? JSON.stringify((receiving_context?.candidates || []).filter((row) => selected_received_physical_ids.has(row.unique_physical_identity)).map((row) => row.unique_physical_identity).filter(Boolean)) : undefined,
					},
				});
				if (request_id !== capacity_request) return;
				const projection = response.message || {};
				dialog.fields_dict.capacity_summary.$wrapper.html(capacity_summary_html(projection));
				set_schedule_button_state(projection);
			} catch (error) {
				if (request_id !== capacity_request) return;
				set_schedule_button_state({ status: "not_verified" });
				dialog.fields_dict.capacity_summary.$wrapper.html(
					`<p class="text-danger">${frappe.utils.escape_html(error?.message || __("Capacity could not be calculated."))}</p>`
				);
			}
		}, 180);
		const invalidate_capacity_summary = () => {
			set_schedule_button_state({ status: "not_verified" });
			refresh_capacity_summary();
		};
		for (const fieldname of ["planned_date", "workstation", "planned_start", "duration_hours", "override_capacity"]) {
			const field = dialog.fields_dict[fieldname];
			if (!field) continue;
			const existing_onchange = field.df.onchange;
			field.df.onchange = function (...args) {
				if (typeof existing_onchange === "function") existing_onchange.apply(this, args);
				invalidate_capacity_summary();
			};
			field.$input?.on("input change", invalidate_capacity_summary);
		}
		refresh_capacity_summary();
	}

	async unplan(card) {
		frappe.confirm(__("Remove this operation from the schedule?"), async () => {
			await frappe.call({
				method: `${this.method}.unplan_operation`,
				args: {
					plan_entry: card.id,
				},
			});
			await this.refresh();
		});
	}

	async plan_full_production(card) {
		const dialog = new frappe.ui.Dialog({
			title: __("Plan Full Production"),
			fields: [
				{ fieldtype: "Data", fieldname: "production", label: __("Production"), read_only: 1, default: card.production },
				{ fieldtype: "Date", fieldname: "start_date", label: __("Start Date"), reqd: 1, default: card.planned_date || this.state.week_start },
				{ fieldtype: "Time", fieldname: "start_time", label: __("Start Time"), reqd: 1, default: "09:00" },
			],
			primary_action_label: __("Create Plan"),
			primary_action: async (values) => {
				if (!validate_schedule_in_browser(values.start_date, values.start_time)) return;
				await frappe.call({
					method: `${this.method}.plan_full_production`,
					args: {
						production: card.production,
						start_date: values.start_date,
						start_time: values.start_time,
					},
				});
				dialog.hide();
				await this.refresh();
			},
		});
		dialog.show();
		set_schedule_date_limits(dialog, "start_date", "start_time");
	}

	async open_start_dialog(card) {
		const response = await frappe.call({
			method: `${this.method}.get_start_job_context`,
			args: { plan_entry: card.id },
		});
		const context = response.message || {};
		const material_quantity_precision = se_is_meter_uom(context.quantity_uom) ? "0" : 6;
		const compatible_workstations = context.compatible_workstations || [];
		let starting = false;
		const dialog = new frappe.ui.Dialog({
			title: card.is_qc ? __("Start QC Review") : __("Start Production"),
			fields: [
				{
					fieldtype: "Data",
					fieldname: "production_definition",
					label: __("Production Definition"),
					read_only: 1,
					default: context.production_definition || card.production,
				},
				{
					fieldtype: "Data",
					fieldname: "finished_item",
					label: context.is_material_production ? __("Production Item") : __("Finished Item"),
					read_only: 1,
					default: context.finished_item || card.item_name || card.finished_item,
				},
				{ fieldtype: "Section Break", label: __("Material Production"), hidden: !context.is_material_production },
				{ fieldtype: "Data", fieldname: "material_type", label: __("Material Type"), read_only: 1, hidden: !context.is_material_production, default: context.material_type },
				{ fieldtype: "Link", fieldname: "work_order", label: __("Work Order"), options: "Work Order", read_only: 1, hidden: !context.is_material_production, default: context.work_order },
				{ fieldtype: "Link", fieldname: "bom_no", label: __("BOM"), options: "BOM", read_only: 1, hidden: !context.is_material_production, default: context.bom_no },
				{ fieldtype: "Column Break", hidden: !context.is_material_production },
				{ fieldtype: "Int", fieldname: "planned_batches", label: __("No. of Batches"), read_only: 1, hidden: !context.is_material_production, default: context.planned_batches },
				{ fieldtype: "Float", fieldname: "weight_per_batch", label: __("Weight per Batch ({0})", [context.quantity_uom || ""]), precision: material_quantity_precision, read_only: 1, hidden: !context.is_material_production, default: context.weight_per_batch },
				{ fieldtype: "Float", fieldname: "total_planned_quantity", label: __("Total Planned Quantity ({0})", [context.quantity_uom || ""]), precision: material_quantity_precision, read_only: 1, hidden: !context.is_material_production, default: context.total_planned_quantity },
				{ fieldtype: "Section Break", label: __("Warehouses"), hidden: !context.is_material_production },
				{ fieldtype: "Link", fieldname: "source_warehouse", label: __("Source Warehouse"), options: "Warehouse", read_only: 1, hidden: !context.is_material_production, default: context.source_warehouse },
				{ fieldtype: "Link", fieldname: "wip_warehouse", label: __("Work-in-Progress Warehouse"), options: "Warehouse", read_only: 1, hidden: !context.is_material_production, default: context.wip_warehouse },
				{ fieldtype: "Link", fieldname: "target_warehouse", label: __("Target Warehouse"), options: "Warehouse", read_only: 1, hidden: !context.is_material_production, default: context.target_warehouse },
				{ fieldtype: "Section Break", label: card.is_qc ? __("Operation and QC Employee") : __("Operation and Operator") },
				{ fieldtype: "Data", fieldname: "operation", label: __("Operation"), read_only: 1, default: card.operation },
				{
					fieldtype: "Link",
					fieldname: "workstation",
					label: __("Workstation"),
					options: "Workstation",
					reqd: 1,
					read_only: !context.can_edit_workstation,
					default: context.workstation || card.workstation,
					get_query: () => ({
						filters: {
							name: ["in", compatible_workstations],
							disabled: 0,
						},
					}),
				},
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Link",
					fieldname: "planner_user",
					label: card.is_qc ? __("QC Employee") : __("Operator"),
					options: card.is_qc ? "Employee" : "User",
					reqd: 1,
					default: card.is_qc ? context.operator_employee : context.planner_user,
					read_only: !card.is_qc,
					hidden: !card.is_qc,
					get_query: () => {
						if (card.is_qc) {
							const filters = { status: "Active" };
							if (context.company) {
								filters.company = context.company;
							}
							return { filters };
						}
						return {};
					},
				},
				{
					fieldtype: "Data",
					fieldname: "operator_display_name",
					label: __("Operator"),
					read_only: 1,
					hidden: card.is_qc,
					default: context.planner_name || context.planner_user || "",
				},
				{
					fieldtype: "Link",
					fieldname: "shift",
					label: __("Shift"),
					options: "Shift Type",
					read_only: 1,
					default: context.shift,
				},
				{ fieldtype: "Section Break", label: __("Planned Quantity and Time") },
				{
					fieldtype: "Float",
					fieldname: "planned_meter",
					label: context.is_material_production ? __("Planned Batches") : __("Planned Meter"),
					precision: "0",
					read_only: 1,
					default: context.planned_qty_meter,
				},
				{
					fieldtype: "Float",
					fieldname: "planned_kg",
					label: context.is_material_production ? __("Planned Quantity ({0})", [context.quantity_uom || ""]) : __("Planned Kg"),
					precision: 6,
					read_only: 1,
					default: context.planned_qty_kg,
				},
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Datetime",
					fieldname: "planned_start",
					label: __("Planned Start"),
					read_only: 1,
					default: context.planned_start,
				},
			],
			primary_action_label: card.is_qc ? __("Start QC Review") : __("Start Production"),
			primary_action: async (values) => {
				if (starting) {
					return;
				}
				starting = true;
				const $primary = dialog.get_primary_btn();
				$primary.prop("disabled", true);
				try {
					await frappe.call({
						method: `${this.method}.start_production_job`,
						args: {
							plan_entry: card.id,
							operator_employee: card.is_qc ? values.planner_user : undefined,
							workstation: values.workstation,
							shift: values.shift,
						},
					});
					dialog.hide();
					await this.refresh();
				} finally {
					starting = false;
					$primary.prop("disabled", false);
				}
			},
		});
		dialog.show();
		if (dialog.set_secondary_action_label && dialog.set_secondary_action) {
			dialog.set_secondary_action_label(__("Cancel"));
			dialog.set_secondary_action(() => dialog.hide());
		}
	}

	async pause_production_job(card) {
		let pausing = false;
		const dialog = new frappe.ui.Dialog({
			title: __("Pause Production"),
			fields: [
				{ fieldtype: "Data", fieldname: "production_job", label: __("Production Job"), read_only: 1, default: card.production_job },
				{ fieldtype: "Data", fieldname: "operation", label: __("Operation"), read_only: 1, default: card.operation },
				{ fieldtype: "Data", fieldname: "operator_name", label: __("Employee"), read_only: 1, default: card.operator_name || "" },
				{
					fieldtype: "Link",
					fieldname: "downtime_reason",
					label: __("Downtime Reason"),
					options: "SmartEdge Downtime Reason",
					reqd: 1,
					get_query: () => ({ filters: { disabled: 0 } }),
				},
				{ fieldtype: "Small Text", fieldname: "downtime_remarks", label: __("Remarks") },
			],
			primary_action_label: __("Confirm Pause"),
			primary_action: async (values) => {
				if (pausing) {
					return;
				}
				pausing = true;
				const $primary = dialog.get_primary_btn();
				$primary.prop("disabled", true);
				try {
					await frappe.call({
						method: `${this.method}.pause_production_job`,
						args: {
							plan_entry: card.id,
							downtime_reason: values.downtime_reason,
							downtime_remarks: values.downtime_remarks,
						},
					});
					dialog.hide();
					await this.refresh();
				} finally {
					pausing = false;
					$primary.prop("disabled", false);
				}
			},
		});
		dialog.show();
		if (dialog.set_secondary_action_label && dialog.set_secondary_action) {
			dialog.set_secondary_action_label(__("Cancel"));
			dialog.set_secondary_action(() => dialog.hide());
		}
	}

	async resume_production_job(card) {
		await frappe.call({
			method: `${this.method}.resume_production_job`,
			args: { plan_entry: card.id },
		});
		await this.refresh();
	}

	async open_complete_dialog(card) {
		const response = await frappe.call({
			method: `${this.method}.get_complete_job_context`,
			args: { plan_entry: card.id },
		});
		const context = response.message || {};
		const is_material = Boolean(context.is_material_production);
		const meter_label = is_material ? __("Completed Batches") : __("Actual Completed Qty") + " (m)";
		const output_uom = is_material ? (context.quantity_uom || "") : "m";
		const output_label = (label) => `${__(label)}${output_uom ? ` (${frappe.utils.escape_html(output_uom)})` : ""}`;
		const scrap_uom = context.usable_scrap_uom || context.scrap_uom || output_uom;
		const unusable_scrap_uom = context.unusable_scrap_uom || scrap_uom;
		const meter_to_kg_factor = flt(context.completion_meter_to_kg_factor);
		const completion_defaults = get_completion_quantity_defaults(context, card);
		const uom_options = (values, fallback) => {
			const options = Array.from(new Set([...(values || []), fallback].filter(Boolean)));
			return options.join("\n");
		};
		const kg_required = flt(context.planned_qty_kg) > 0;
		const quantity_calculation_enabled = is_material || kg_required;
		let completing = false;
		let completion_quantity_request = 0;
		let completion_quantity_error = quantity_calculation_enabled;
		let completion_quantity_error_message = null;
		const roll_packing_enabled = Boolean(context.is_extrusion_operation && !is_material);
		const packing_roll_selection_enabled = Boolean(context.packing_rolls?.length && !is_material);
		// The planning selection is persisted by the server in active material
		// allocations.  Carry that assignment into completion automatically;
		// the operator may still narrow it only when partial completion is needed.
		let selected_packing_roll_ids = (context.packing_assigned_roll_ids || []).length
			? [...new Set(context.packing_assigned_roll_ids)]
			: (context.packing_rolls || []).filter((row) => row.reserved_for_plan_entry).map((row) => row.name);
		let roll_groups = [{ meter_per_roll: "", number_of_rolls: "" }];
		let roll_input_rendering = false;
		const dialog = new frappe.ui.Dialog({
			title: __("Complete Process"),
			size: "extra-large",
			fields: [
				{ fieldtype: "Section Break", label: __("Production Information") },
				{ fieldtype: "Data", fieldname: "production_job", label: __("Production Job"), read_only: 1, default: context.production_job || card.production_job },
				{
					fieldtype: "Data",
					fieldname: "finished_item",
					label: is_material ? __("Production Item") : __("Finished Item"),
					read_only: 1,
					default: context.finished_item || card.item_name || card.finished_item,
				},
				{ fieldtype: "Data", fieldname: "material_type", label: __("Material Type"), read_only: 1, hidden: !is_material, default: context.material_type },
				{ fieldtype: "Link", fieldname: "work_order", label: __("Work Order"), options: "Work Order", read_only: 1, hidden: !is_material, default: context.work_order },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "operation", label: __("Operation"), read_only: 1, default: context.operation || card.operation },
				{ fieldtype: "Data", fieldname: "workstation", label: __("Workstation"), read_only: 1, default: context.workstation || card.workstation },
				{ fieldtype: "Data", fieldname: "operator_name", label: __("Employee"), read_only: 1, default: context.operator_name || card.operator_name || "" },
				{ fieldtype: "Section Break" },
				{ fieldtype: "Float", fieldname: "planned_qty_meter", label: is_material ? __("Planned Batches") : __("Planned Qty Meter"), precision: "0", read_only: 1, default: context.planned_qty_meter || card.qty || 0 },
				{ fieldtype: "Float", fieldname: "planned_qty_kg", label: is_material ? __("Planned Quantity ({0})", [context.quantity_uom || ""]) : __("Planned Kg"), precision: 6, read_only: 1, default: context.planned_qty_kg || card.planned_weight_kg || 0 },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "actual_running_time", label: __("Actual Running Time"), read_only: 1, default: format_duration_seconds(context.productive_elapsed_seconds || card.job_productive_elapsed_seconds || 0) },
				{ fieldtype: "Data", fieldname: "total_downtime", label: __("Total Downtime"), read_only: 1, default: format_duration_seconds(context.total_downtime_seconds || 0) },
				{ fieldtype: "Section Break", label: __("Batch Consumption Summary"), hidden: !context.show_batch_consumption },
				{
					fieldtype: "HTML",
					fieldname: "batch_consumption_summary",
					hidden: !context.show_batch_consumption,
					options: render_batch_consumption_summary(context.batch_consumption_preview),
				},
				{ fieldtype: "Section Break", label: __("Completion Details") },
				{
					fieldtype: "Select",
					fieldname: "completion_type",
					label: __("Completion Type"),
					options: "Full Completion\nPartial Completion",
					reqd: 1,
					default: "Full Completion",
				},
				...(packing_roll_selection_enabled ? [
					{ fieldtype: "Section Break", label: __("QC-approved Rolls for Packing") },
					{ fieldtype: "HTML", fieldname: "packing_roll_selection", options: "" },
					{ fieldtype: "Float", fieldname: "packing_selected_qty", label: __("Selected Roll Quantity (m)"), precision: "0", read_only: 1, default: 0 },
				] : []),
				{
					fieldtype: "Float",
					fieldname: "actual_qty_meter",
					label: meter_label,
					precision: "0",
					reqd: 1,
					default: completion_defaults.actual_qty_meter,
				},
				{ fieldtype: "Float", fieldname: "actual_qty_kg", label: is_material ? __("Actual Completed Quantity ({0})", [context.quantity_uom || ""]) : __("Actual Kg"), precision: 6, reqd: kg_required, hidden: !kg_required, default: completion_defaults.actual_qty_kg },
				{
					fieldtype: "Int",
					fieldname: "roll_count",
					label: __("Total Number of Rolls"),
					min: 0,
					reqd: false,
					hidden: !roll_packing_enabled,
					default: 0,
				},
				{
					fieldtype: "Link",
					fieldname: "roll_destination_warehouse",
					label: __("Roll Destination Warehouse"),
					options: "Warehouse",
					hidden: !roll_packing_enabled,
				},
				{ fieldtype: "Column Break" },
				{ fieldtype: "Float", fieldname: "good_qty", label: output_label("Good Output"), precision: is_material ? 6 : "0", hidden: quantity_calculation_enabled, read_only: 1, default: is_material ? (context.good_qty || context.total_planned_quantity || 0) : completion_defaults.good_qty },
				{ fieldtype: "Float", fieldname: "good_qty_kg", label: __("Good Output (Kg)"), precision: 6, hidden: !quantity_calculation_enabled, read_only: 1, default: completion_defaults.good_qty_kg },
				{ fieldtype: "Float", fieldname: "rejected_qty", label: output_label("Rejected Output"), precision: is_material ? 6 : "0", hidden: quantity_calculation_enabled, default: is_material ? (context.rejected_qty || 0) : se_round_meter(context.rejected_qty) },
				{ fieldtype: "Float", fieldname: "rejected_qty_kg", label: __("Rejected Output (Kg)"), precision: 6, hidden: !quantity_calculation_enabled, default: context.rejected_qty_kg || 0 },
				{ fieldtype: "Float", fieldname: "rework_qty", label: output_label("Rework"), precision: is_material ? 6 : "0", hidden: quantity_calculation_enabled, default: is_material ? (context.rework_qty || 0) : se_round_meter(context.rework_qty) },
				{ fieldtype: "Float", fieldname: "rework_qty_kg", label: __("Rework (Kg)"), precision: 6, hidden: !quantity_calculation_enabled, default: context.rework_qty_kg || 0 },
				{ fieldtype: "Section Break", label: __("Roll Quantity Details"), hidden: !roll_packing_enabled },
				{ fieldtype: "HTML", fieldname: "roll_packing_inputs", hidden: !roll_packing_enabled, options: "" },
				{ fieldtype: "HTML", fieldname: "roll_group_summary", hidden: !roll_packing_enabled, options: "" },
				{
					fieldtype: "Float",
					fieldname: "total_roll_quantity",
					label: __("Total Roll Quantity (m)"),
					precision: "0",
					read_only: 1,
					hidden: true,
					default: 0,
				},
				{ fieldtype: "HTML", fieldname: "roll_reconciliation_message", hidden: !roll_packing_enabled, options: "" },
				{ fieldtype: "HTML", fieldname: "roll_packing_message", hidden: !roll_packing_enabled, options: "" },
				{ fieldtype: "Section Break" },
				{ fieldtype: "Float", fieldname: "usable_scrap", label: __("Usable Scrap"), precision: 6, hidden: !quantity_calculation_enabled, default: context.usable_scrap || 0 },
				{ fieldtype: "Select", fieldname: "usable_scrap_uom", label: __("Usable Scrap UOM"), hidden: !quantity_calculation_enabled, options: uom_options(context.usable_scrap_uom_options, scrap_uom), default: scrap_uom },
				{ fieldtype: "Float", fieldname: "usable_scrap_kg", label: __("Usable Scrap (Kg)"), precision: 6, hidden: !quantity_calculation_enabled, read_only: 1, default: 0 },
				{ fieldtype: "Float", fieldname: "unusable_scrap", label: __("Unusable Scrap"), precision: 6, hidden: !quantity_calculation_enabled, default: context.unusable_scrap || 0 },
				{ fieldtype: "Select", fieldname: "unusable_scrap_uom", label: __("Unusable Scrap UOM"), hidden: !quantity_calculation_enabled, options: uom_options(context.unusable_scrap_uom_options, unusable_scrap_uom), default: unusable_scrap_uom },
				{ fieldtype: "Float", fieldname: "unusable_scrap_kg", label: __("Unusable Scrap (Kg)"), precision: 6, hidden: !quantity_calculation_enabled, read_only: 1, default: 0 },
				{ fieldtype: "Small Text", fieldname: "remarks", label: __("Remarks"), default: context.remarks || "" },
			],
			primary_action_label: __("Confirm Completion"),
			primary_action: async (values) => {
				// Read the dialog at click time.  The callback argument can be a stale
				// snapshot when calculated fields have just refreshed.
				const current_values = dialog.get_values() || values || {};
				if (packing_roll_selection_enabled) {
					const selected_qty = (context.packing_rolls || []).filter((row) => selected_packing_roll_ids.includes(row.name)).reduce((sum, row) => sum + flt(row.current_meter_quantity), 0);
					if (!selected_qty) {
						frappe.msgprint({ title: __("Packing Rolls Required"), message: __("Select at least one QC-approved roll."), indicator: "red" });
						return;
					}
					current_values.actual_qty_meter = se_round_meter(selected_qty);
					current_values.good_qty = current_values.actual_qty_meter;
					if (meter_to_kg_factor > 0) {
						current_values.actual_qty_kg = current_values.actual_qty_meter * meter_to_kg_factor;
						current_values.good_qty_kg = current_values.actual_qty_kg;
					}
					current_values.completion_type = selected_qty < flt(context.planned_qty_meter) - flt(context.packing_previously_packed_qty) ? "Partial Completion" : "Full Completion";
				}
				const meter_field = dialog.get_field("actual_qty_meter");
				const actual_meter = read_meter_field_value(meter_field);
				if (actual_meter === undefined) {
					frappe.msgprint({
						title: __("Missing Actual Completed Qty"),
						message: __("Enter Actual Completed Qty (m)."),
						indicator: "red",
					});
					return;
				}
				if (!Number.isFinite(actual_meter) || actual_meter <= 0) {
					frappe.msgprint({
						title: __("Invalid Actual Completed Qty"),
						message: __("Actual Completed Qty (m) must be greater than zero."),
						indicator: "red",
					});
					return;
				}
				current_values.actual_qty_meter = se_round_meter(actual_meter);
				meter_field.set_input(current_values.actual_qty_meter);
				if (!is_material && !quantity_calculation_enabled) {
					for (const fieldname of ["good_qty", "rejected_qty", "rework_qty"]) {
						current_values[fieldname] = se_round_meter(current_values[fieldname]);
						dialog.fields_dict[fieldname]?.set_input(current_values[fieldname]);
					}
				}
				const roll_details = roll_packing_enabled ? collect_roll_details() : null;
				if (roll_packing_enabled && !roll_details) return;
				const invalid_output = get_invalid_completion_output(current_values);
				if (invalid_output) {
					frappe.msgprint({
						title: __("Invalid Output Quantity"),
						message: __("{0} must be a valid number greater than or equal to zero.", [__(invalid_output)]),
						indicator: "red",
					});
					return;
				}
				if (quantity_calculation_enabled && completion_quantity_error) {
					set_completion_quantity_message(
						completion_quantity_error_message || __("Resolve the scrap quantity conversion before completing this process."),
						"danger"
					);
					return;
				}
				if (completing) {
					return;
				}
				completing = true;
				const $primary = dialog.get_primary_btn();
				$primary.prop("disabled", true);
				try {
					const completion_args = {
						method: `${this.method}.complete_production_job`,
						args: {
							plan_entry: card.id,
							completion_type: current_values.completion_type,
							actual_qty_meter: current_values.actual_qty_meter,
							actual_qty_kg: current_values.actual_qty_kg,
							good_qty: current_values.good_qty,
							rejected_qty: current_values.rejected_qty,
							rework_qty: current_values.rework_qty,
							usable_scrap: current_values.usable_scrap,
							unusable_scrap: current_values.unusable_scrap,
							remarks: current_values.remarks,
							roll_count: roll_details?.roll_count,
							roll_packing_details: roll_details ? JSON.stringify(roll_details.rows) : undefined,
							packing_roll_ids: packing_roll_selection_enabled ? JSON.stringify(selected_packing_roll_ids) : undefined,
						},
					};
					if (quantity_calculation_enabled) {
						Object.assign(completion_args.args, {
							good_qty_kg: current_values.good_qty_kg,
							rejected_qty_kg: current_values.rejected_qty_kg,
							rework_qty_kg: current_values.rework_qty_kg,
							usable_scrap_uom: current_values.usable_scrap_uom,
							unusable_scrap_uom: current_values.unusable_scrap_uom,
						});
					}
					await frappe.call(completion_args);
					dialog.hide();
					await this.refresh();
				} finally {
					completing = false;
					$primary.prop("disabled", false);
				}
			},
		});
		dialog.$wrapper.addClass("se-extrusion-completion-dialog");
		const render_packing_roll_selection = () => {
			if (!packing_roll_selection_enabled) return;
			const rolls = [...new Map((context.packing_rolls || []).map((row) => [row.name, row])).values()];
			const selected = new Set(selected_packing_roll_ids);
			const selected_qty = rolls.filter((row) => selected.has(row.name)).reduce((sum, row) => sum + flt(row.current_meter_quantity), 0);
			dialog.set_value("packing_selected_qty", selected_qty);
			dialog.fields_dict.packing_roll_selection.$wrapper.html(`<div class="se-packing-completion-summary"><strong>${__("Released")}: ${se_format_meter(context.planned_qty_meter)} m</strong> · ${__("Previously Packed")}: ${se_format_meter(context.packing_previously_packed_qty)} m · ${__("QC Available")}: ${se_format_meter(context.packing_available_qc_qty)} m${context.packing_received_qty != null ? ` · ${__("Received")}: ${se_format_meter(context.packing_received_qty)} m` : ""} · ${__("Remaining")}: ${se_format_meter(Math.max(flt(context.planned_qty_meter) - flt(context.packing_previously_packed_qty), 0))} m</div><table class="table table-bordered"><thead><tr><th></th><th>${__("Roll")}</th><th>${__("Quantity (m)")}</th><th>${__("Status")}</th></tr></thead><tbody>${rolls.map((row) => `<tr><td><input type="checkbox" class="se-packing-completion-roll" data-roll-id="${frappe.utils.escape_html(row.name)}" ${selected.has(row.name) ? "checked" : ""}></td><td>${frappe.utils.escape_html(row.name)}</td><td>${se_format_meter(row.current_meter_quantity)}</td><td>${frappe.utils.escape_html(row.process_status || "Available")}</td></tr>`).join("")}</tbody></table>`);
			dialog.fields_dict.packing_roll_selection.$wrapper.find(".se-packing-completion-roll").on("change", (event) => {
				const roll_id = event.currentTarget.dataset.rollId;
				selected_packing_roll_ids = event.currentTarget.checked ? [...new Set([...selected_packing_roll_ids, roll_id])] : selected_packing_roll_ids.filter((id) => id !== roll_id);
				render_packing_roll_selection();
			});
		};
		const set_roll_message = (message, indicator = "muted") => {
			const wrapper = dialog.fields_dict.roll_packing_message?.$wrapper;
			if (wrapper) wrapper.html(message ? `<div class="text-${indicator}">${frappe.utils.escape_html(message)}</div>` : "");
		};
		const set_roll_reconciliation = (actual, total) => {
			const wrapper = dialog.fields_dict.roll_reconciliation_message?.$wrapper;
			if (!wrapper || !Number.isFinite(actual)) return;
			const loss = quantity_calculation_enabled
				? Math.max(actual - flt(dialog.get_value("good_qty")), 0)
				: flt(dialog.get_value("rejected_qty")) + flt(dialog.get_value("rework_qty"));
			const remaining = actual - total - loss;
			const balanced = Math.abs(remaining) <= 0.000001;
			const message = balanced
				? __("Accounted: {0} m in rolls + {1} m validated non-roll loss; remaining 0 m.", [total.toLocaleString(), loss.toLocaleString()])
				: __("Unallocated balance: {0} m. Allocate it to rolls or record it through the approved loss/scrap workflow.", [remaining.toLocaleString()]);
			wrapper.html(`<div class="text-${balanced ? "success" : "danger"}"><strong>${frappe.utils.escape_html(message)}</strong></div>`);
		};
		const update_roll_group_summary = (total_rolls, total_meter) => {
			const declared = Number(dialog.get_value("roll_count"));
			const entered = Number.isFinite(total_rolls) ? total_rolls : 0;
			const remaining = (Number.isInteger(declared) ? declared : 0) - entered;
			dialog.fields_dict.roll_group_summary?.$wrapper.html(`<div class="se-roll-group-summary" role="status">
				<div class="se-roll-group-summary__item"><span>${__("Declared Total Rolls")}</span><strong>${Number.isInteger(declared) ? declared.toLocaleString() : "-"}</strong></div>
				<div class="se-roll-group-summary__item"><span>${__("Total Rolls Entered")}</span><strong>${entered.toLocaleString()}</strong></div>
				<div class="se-roll-group-summary__item"><span>${__("Remaining Rolls")}</span><strong class="${remaining < 0 ? "text-danger" : ""}">${remaining.toLocaleString()}</strong></div>
				<div class="se-roll-group-summary__item"><span>${__("Total Production Meter")}</span><strong>${Number.isFinite(total_meter) ? total_meter.toLocaleString() : "0"} m</strong></div>
			</div>`);
		};
		const get_current_actual_meter = () => {
			const actual = read_meter_field_value(dialog.get_field("actual_qty_meter"));
			return actual === undefined ? NaN : actual;
		};
		const set_roll_group_visibility = () => {
			const declared = Number(dialog.get_value("roll_count"));
			const show_groups = Number.isInteger(declared) && declared > 0;
			dialog.fields_dict.roll_packing_inputs?.$wrapper.toggle(show_groups);
			dialog.fields_dict.roll_group_summary?.$wrapper.toggle(show_groups);
		};
		const update_roll_total = () => {
			const total = roll_groups.reduce((sum, group) => {
				const meter = Number(group.meter_per_roll);
				const count = Number(group.number_of_rolls);
				return sum + (Number.isInteger(meter) && meter > 0 && Number.isInteger(count) && count > 0 ? meter * count : 0);
			}, 0);
			const entered = roll_groups.reduce((sum, group) => {
				const count = Number(group.number_of_rolls);
				return sum + (Number.isInteger(count) && count > 0 ? count : 0);
			}, 0);
			dialog.set_value("total_roll_quantity", total);
			update_roll_group_summary(entered, total);
			set_roll_group_visibility();
			if (Number(dialog.get_value("roll_count")) === 0 && entered === 0) {
				set_roll_message(__("No-roll production selected."));
				return;
			}
			const actual = get_current_actual_meter();
			set_roll_reconciliation(actual, total);
			if (roll_packing_enabled && Number.isFinite(actual) && total > actual) {
				set_roll_message(__("Roll quantities exceed the accountable extrusion output."), "danger");
			} else if (roll_packing_enabled) {
				set_roll_message(__("Enter a positive whole-meter quantity and roll count for every group."));
			}
		};
		const render_roll_inputs = () => {
			if (roll_input_rendering || !roll_packing_enabled) return;
			roll_input_rendering = true;
			try {
				const html = roll_groups.map((group, index) => `<tr>
					<td><input type="number" class="form-control se-roll-group-meter" data-group-index="${index}" min="1" step="1" inputmode="numeric" value="${frappe.utils.escape_html(String(group.meter_per_roll))}"></td>
					<td><input type="number" class="form-control se-roll-group-count" data-group-index="${index}" min="1" step="1" inputmode="numeric" value="${frappe.utils.escape_html(String(group.number_of_rolls))}"></td>
					<td class="se-roll-group-total">0 m</td>
					<td class="se-roll-group-actions"><button type="button" class="btn btn-xs btn-default se-remove-roll-group" data-group-index="${index}" title="${__("Remove group")}" aria-label="${__("Remove group")}" ${roll_groups.length === 1 ? "disabled" : ""}><i class="fa fa-trash" aria-hidden="true"></i></button></td>
				</tr>`).join("");
				dialog.fields_dict.roll_packing_inputs.$wrapper.html(`<div class="se-roll-packing-inputs"><table class="table table-bordered"><thead><tr><th>${__("Meter per Roll")}</th><th>${__("Number of Rolls")}</th><th>${__("Total Meter")}</th><th>${__("Remove")}</th></tr></thead><tbody>${html}</tbody></table><button type="button" class="btn btn-secondary btn-sm se-add-roll-group">${__("Add Group")}</button></div>`);
				dialog.fields_dict.roll_packing_inputs.$wrapper.find(".se-roll-group-meter, .se-roll-group-count").on("input change", (event) => {
					const index = Number(event.currentTarget.dataset.groupIndex);
					roll_groups[index][event.currentTarget.classList.contains("se-roll-group-meter") ? "meter_per_roll" : "number_of_rolls"] = event.currentTarget.value;
					update_roll_total();
					const meter = Number(roll_groups[index].meter_per_roll), count = Number(roll_groups[index].number_of_rolls);
					$(event.currentTarget).closest("tr").find(".se-roll-group-total").text(Number.isInteger(meter) && meter > 0 && Number.isInteger(count) && count > 0 ? `${(meter * count).toLocaleString()} m` : "-");
				});
				dialog.fields_dict.roll_packing_inputs.$wrapper.find(".se-add-roll-group").on("click", () => { roll_groups.push({ meter_per_roll: "", number_of_rolls: "" }); render_roll_inputs(); });
				dialog.fields_dict.roll_packing_inputs.$wrapper.find(".se-remove-roll-group").on("click", (event) => { roll_groups.splice(Number(event.currentTarget.dataset.groupIndex), 1); render_roll_inputs(); });
				dialog.fields_dict.roll_packing_inputs.$wrapper.find("tbody tr").each((index, row) => {
					const meter = Number(roll_groups[index].meter_per_roll), count = Number(roll_groups[index].number_of_rolls);
					$(row).find(".se-roll-group-total").text(Number.isInteger(meter) && meter > 0 && Number.isInteger(count) && count > 0 ? `${(meter * count).toLocaleString()} m` : "-");
				});
				update_roll_total();
			} finally {
				roll_input_rendering = false;
			}
		};
		const collect_roll_details = () => {
			const count_text = String(dialog.get_value("roll_count") ?? "").trim();
			if (count_text === "0" && roll_groups.every((group) => !String(group.meter_per_roll || "").trim() && !String(group.number_of_rolls || "").trim())) {
				return { roll_count: 0, rows: [] };
			}
			if (!/^[1-9]\d*$/.test(count_text)) {
				set_roll_message(__("Number of Rolls must be a positive whole number."), "danger");
				return null;
			}
			const count = Number(count_text);
			const rows = [];
			let total = 0;
			let entered = 0;
			for (const group of roll_groups) {
				const meter = String(group.meter_per_roll || "").trim();
				const group_count = String(group.number_of_rolls || "").trim();
				if (!/^[1-9]\d*$/.test(meter) || !/^[1-9]\d*$/.test(group_count)) {
					set_roll_message(__("Meter per Roll and Number of Rolls must be positive whole numbers."), "danger");
					return null;
				}
				const meter_quantity = Number(meter), count_value = Number(group_count);
				entered += count_value;
				total += meter_quantity * count_value;
				rows.push({ meter_per_roll: meter_quantity, number_of_rolls: count_value, total_meter: meter_quantity * count_value, destination_warehouse: dialog.get_value("roll_destination_warehouse") || null });
			}
			if (entered !== count) { set_roll_message(__("Grouped roll counts must exactly match Total Number of Rolls."), "danger"); return null; }
			dialog.set_value("total_roll_quantity", total);
			const actual = get_current_actual_meter();
			const loss = quantity_calculation_enabled
				? Math.max(actual - flt(dialog.get_value("good_qty")), 0)
				: flt(dialog.get_value("rejected_qty")) + flt(dialog.get_value("rework_qty"));
			const remaining = actual - total - loss;
			if (!Number.isFinite(actual) || total > actual || Math.abs(remaining) > 0.000001) {
				set_roll_reconciliation(actual, total);
				set_roll_message(remaining < 0
					? __("Roll quantities exceed the accountable extrusion output.")
					: __("Every extrusion meter must be assigned to a roll or an approved loss/scrap quantity."), "danger");
				return null;
			}
			return { roll_count: count, rows };
		};
		if (roll_packing_enabled) {
			dialog.fields_dict.roll_count.$input?.on("input change", update_roll_total);
			dialog.fields_dict.actual_qty_meter.$input?.on("input change", update_roll_total);
			for (const fieldname of ["good_qty", "rejected_qty", "rework_qty", "good_qty_kg", "rejected_qty_kg", "rework_qty_kg", "usable_scrap", "unusable_scrap"]) {
				dialog.fields_dict[fieldname]?.$input?.on("input change", update_roll_total);
			}
		}
		dialog.show();
		render_packing_roll_selection();
		if (roll_packing_enabled) render_roll_inputs();
		const set_completion_quantity_message = (message, indicator = "muted") => {
			const $help = dialog.fields_dict.good_qty_kg?.$wrapper?.find(".help-box");
			if ($help?.length) {
				$help.attr("class", `help-box text-${indicator}`).text(message || "");
			}
		};
		if (meter_to_kg_factor > 0) {
			set_completion_quantity_message(__("Meter scrap uses {0} Kg/m from the linked Final EB BOM Generator.", [meter_to_kg_factor.toFixed(6)]));
		}
		const refresh_completion_quantities = frappe.utils.debounce(async (request_id) => {
			const values = dialog.get_values() || {};
			try {
				const response = await frappe.call({
					method: `${this.method}.calculate_completion_quantities`,
					args: {
						plan_entry: card.id,
						actual_qty_kg: values.actual_qty_kg,
						rejected_qty_kg: values.rejected_qty_kg,
						rework_qty_kg: values.rework_qty_kg,
						usable_scrap: values.usable_scrap,
						usable_scrap_uom: values.usable_scrap_uom,
						unusable_scrap: values.unusable_scrap,
						unusable_scrap_uom: values.unusable_scrap_uom,
					},
				});
				if (request_id !== completion_quantity_request) return;
				const result = response.message || {};
				dialog.set_value("usable_scrap_kg", result.usable_scrap_kg || 0);
				dialog.set_value("unusable_scrap_kg", result.unusable_scrap_kg || 0);
				dialog.set_value("good_qty_kg", result.good_qty_kg || 0);
				dialog.set_value("good_qty", result.good_qty || 0);
				completion_quantity_error = false;
				completion_quantity_error_message = null;
				set_completion_quantity_message(__("Calculated from Actual Completed Quantity and entered loss quantities."));
			} catch (error) {
				if (request_id !== completion_quantity_request) return;
				completion_quantity_error = true;
				completion_quantity_error_message = get_server_error_message(
					error,
						__("Scrap quantity conversion could not be calculated. Check the linked Final EB BOM Generator and configured scrap Items.")
				);
				set_completion_quantity_message(completion_quantity_error_message, "danger");
			}
		}, 180);
		const schedule_completion_refresh = () => {
			completion_quantity_error = true;
			completion_quantity_error_message = __("Recalculating completion quantities…");
			return refresh_completion_quantities(++completion_quantity_request);
		};
		if (quantity_calculation_enabled) {
			for (const fieldname of [
				"actual_qty_kg", "rejected_qty_kg", "rework_qty_kg", "usable_scrap", "usable_scrap_uom", "unusable_scrap", "unusable_scrap_uom",
			]) {
				const field = dialog.fields_dict[fieldname];
				if (!field) continue;
				field.df.onchange = schedule_completion_refresh;
				field.$input?.on("input change", schedule_completion_refresh);
			}
			schedule_completion_refresh();
		}
		if (context.show_batch_consumption) {
			let preview_request = 0;
			const refresh_batch_preview = frappe.utils.debounce(async () => {
				const request_id = ++preview_request;
				const response = await frappe.call({
					method: `${this.method}.get_final_batch_consumption_preview`,
					args: {
						plan_entry: card.id,
						actual_qty_meter: dialog.get_value("actual_qty_meter"),
						good_qty: dialog.get_value("good_qty"),
					},
				});
				if (request_id !== preview_request) {
					return;
				}
				dialog.fields_dict.batch_consumption_summary.$wrapper.html(
					render_batch_consumption_summary(response.message)
				);
			}, 300);
			for (const fieldname of ["actual_qty_meter", "good_qty"]) {
				dialog.fields_dict[fieldname].df.onchange = refresh_batch_preview;
				dialog.fields_dict[fieldname].$input?.on("change", refresh_batch_preview);
			}
		}
		if (dialog.set_secondary_action_label && dialog.set_secondary_action) {
			dialog.set_secondary_action_label(__("Cancel"));
			dialog.set_secondary_action(() => dialog.hide());
		}
	}

	async open_qc_decision_dialog(card) {
		const response = await frappe.call({
			method: "smart_edge_custom.manufacturing.quality_control.get_qc_context",
			args: { plan_entry: card.id },
		});
		const context = response.message || {};
		if (!context.quality_inspection) {
			frappe.throw(__("No pending Quality Inspection is available."));
		}
		const roll_response = await frappe.call({
			method: "smart_edge_custom.manufacturing.quality_control.get_rolls_for_qc",
			args: { quality_inspection: context.quality_inspection },
		});
		const qc_rolls = roll_response.message || [];
		let submitting = false;
		const safe_eligible_qty = se_floor_meter(context.eligible_qty);
		if (safe_eligible_qty <= 0) {
			await this.refresh();
			frappe.msgprint({
				title: __("QC Not Ready"),
				message: context.qc_display_status === "QC Rework Required"
					? __("No rolls are currently eligible for QC. Complete the existing rework and use Resubmit Rework when the roll is ready.")
					: __("No quantity is currently eligible for QC inspection."),
				indicator: "orange",
			});
			return;
		}
		const existing_inspected_qty = Number(context.inspected_qty);
		const initial_inspected_qty = Number.isFinite(existing_inspected_qty) && existing_inspected_qty > 0
			? se_floor_meter(existing_inspected_qty)
			: safe_eligible_qty;
		const inspection_datetime = context.inspection_datetime
			? frappe.datetime.get_datetime_as_string(context.inspection_datetime)
			: null;
		const result_options = "\nPass\nFail";
		const dialog = new frappe.ui.Dialog({
			title: __("Submit QC Decision"),
			size: "extra-large",
			fields: [
				{ fieldtype: "Link", fieldname: "production", label: __("Final EB BOM Generator"), options: "Final EB BOM Generator", read_only: 1, default: context.production },
				{ fieldtype: "Link", fieldname: "finished_item", label: __("Finished Item"), options: "Item", read_only: 1, default: context.finished_item },
				{ fieldtype: "Data", fieldname: "finished_item_name", label: __("Finished Item Name"), read_only: 1, default: context.finished_item_name },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "quality_inspection", label: __("Quality Inspection"), read_only: 1, default: context.quality_inspection },
				{ fieldtype: "Link", fieldname: "production_job", label: __("Source Production Job"), options: "SmartEdge Production Job", read_only: 1, default: context.production_job },
				{ fieldtype: "Section Break", label: __("QC Checkpoint") },
				{ fieldtype: "Data", fieldname: "operation", label: __("Operation"), read_only: 1, default: context.operation || card.operation },
				{ fieldtype: "Link", fieldname: "workstation", label: __("Workstation"), options: "Workstation", read_only: 1, default: context.workstation || card.workstation },
				{ fieldtype: "Link", fieldname: "production_lot", label: __("Production Lot"), options: "SmartEdge Production Lot", read_only: 1, default: context.production_lot },
				{ fieldtype: "Link", fieldname: "batch", label: __("Batch"), options: "Batch", read_only: 1, default: context.batch },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Link", fieldname: "qc_employee", label: __("QC Employee"), options: "Employee", read_only: 1, default: context.qc_employee },
				{ fieldtype: "Datetime", fieldname: "inspection_datetime", label: __("Inspection Date and Time"), read_only: 1, default: inspection_datetime },
				...(qc_rolls.length ? [] : [
					{ fieldtype: "Section Break", label: __("Measurements") },
					{ fieldtype: "Float", fieldname: "width", label: __("Width"), precision: 6 },
					{ fieldtype: "Float", fieldname: "thickness", label: __("Thickness"), precision: 6 },
					{ fieldtype: "Column Break" },
					{ fieldtype: "Select", fieldname: "color_match", label: __("Color Match"), options: result_options },
					{ fieldtype: "Select", fieldname: "design_match", label: __("Design Match"), options: result_options },
					{ fieldtype: "Select", fieldname: "surface_appearance", label: __("Surface / Appearance"), options: result_options },
					{ fieldtype: "Select", fieldname: "print_quality", label: __("Print Quality"), options: result_options },
				]),
				...(qc_rolls.length ? [
					{ fieldtype: "Section Break", label: __("Whole-Roll Inspection") },
					{ fieldtype: "Table", fieldname: "roll_decisions", label: __("Roll Inspection — one whole-roll decision per row"), cannot_add_rows: true, cannot_delete_rows: true, in_place_edit: true, data: qc_rolls, fields: [
						{ fieldtype: "Data", fieldname: "roll_id", label: __("Roll ID"), read_only: 1, in_list_view: 1 },
						{ fieldtype: "Float", fieldname: "current_meter_quantity", label: __("Current Meter Quantity"), precision: "0", read_only: 1, in_list_view: 1 },
						{ fieldtype: "Float", fieldname: "width", label: __("Width"), precision: 6, in_list_view: 1 },
						{ fieldtype: "Float", fieldname: "thickness", label: __("Thickness"), precision: 6, in_list_view: 1 },
						{ fieldtype: "Select", fieldname: "color_match", label: __("Color Match"), options: result_options, in_list_view: 1 },
						{ fieldtype: "Select", fieldname: "design_match", label: __("Design Match"), options: result_options, in_list_view: 1 },
						{ fieldtype: "Select", fieldname: "surface_appearance", label: __("Surface / Appearance"), options: result_options, in_list_view: 1 },
						{ fieldtype: "Select", fieldname: "print_quality", label: __("Print Quality"), options: result_options, in_list_view: 1 },
						{ fieldtype: "Select", fieldname: "decision", label: __("Final Decision"), options: "\nPassed\nRework Required\nRejected", reqd: 1, in_list_view: 1 },
					] },
					{ fieldtype: "Section Break", label: __("Quantity Summary") },
				] : [
					{ fieldtype: "Section Break", label: __("Quantity Decision") },
				]),
				{ fieldtype: "Float", fieldname: "eligible_qty", label: __("Eligible Quantity"), precision: "0", read_only: 1, default: safe_eligible_qty },
				{ fieldtype: "Float", fieldname: "inspected_qty", label: __("Inspected Quantity"), precision: "0", reqd: 1, default: initial_inspected_qty },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Float", fieldname: "accepted_qty", label: __("Accepted Quantity"), precision: "0", read_only: 1, default: safe_eligible_qty },
				{ fieldtype: "Float", fieldname: "rejected_qty", label: __("Rejected Quantity"), precision: "0", default: 0 },
				{ fieldtype: "Float", fieldname: "rework_qty", label: __("Rework Quantity"), precision: "0", default: 0 },
				{ fieldtype: "Section Break" },
				{ fieldtype: "Small Text", fieldname: "reason", label: __("Rejection / Rework Reason") },
				{ fieldtype: "Small Text", fieldname: "remarks", label: __("QC Remarks") },
			],
			primary_action_label: __("Submit QC Decision"),
			primary_action: async (values) => {
				if (submitting) return;
				const current_values = dialog.get_values() || values || {};
				if (qc_rolls.length) {
					const decisions = (current_values.roll_decisions || []).map((row) => ({ ...row, roll_id: row.roll_id, decision: row.decision }));
					if (decisions.some((row) => !row.decision)) {
						frappe.throw(__("Choose a decision for every roll."));
					}
					submitting = true;
					try {
						await frappe.call({ method: "smart_edge_custom.manufacturing.quality_control.submit_roll_decision", args: { quality_inspection: current_values.quality_inspection, decisions: JSON.stringify(decisions), inspected_qty: current_values.inspected_qty, accepted_qty: current_values.accepted_qty, rejected_qty: current_values.rejected_qty, rework_qty: current_values.rework_qty, reason: current_values.reason, remarks: current_values.remarks, qc_employee: current_values.qc_employee } });
						dialog.hide();
						await this.refresh();
					} finally {
						submitting = false;
					}
					return;
				}
				for (const fieldname of ["inspected_qty", "rejected_qty", "rework_qty"]) {
					const field = dialog.fields_dict[fieldname];
					const parsed_value = read_meter_field_value(field);
					current_values[fieldname] = se_round_meter(
						parsed_value === undefined ? current_values[fieldname] : parsed_value
					);
					field?.set_input(current_values[fieldname]);
				}
				current_values.accepted_qty = Math.max(
					current_values.inspected_qty - current_values.rejected_qty - current_values.rework_qty,
					0
				);
				submitting = true;
				try {
					await frappe.call({
						method: "smart_edge_custom.manufacturing.quality_control.submit_decision",
						args: {
							quality_inspection: current_values.quality_inspection,
							inspected_qty: current_values.inspected_qty,
							accepted_qty: current_values.accepted_qty,
							rejected_qty: current_values.rejected_qty,
							rework_qty: current_values.rework_qty,
							width: current_values.width,
							thickness: current_values.thickness,
							color_match: current_values.color_match,
							design_match: current_values.design_match,
							surface_appearance: current_values.surface_appearance,
							print_quality: current_values.print_quality,
							reason: current_values.reason,
							remarks: current_values.remarks,
							qc_employee: current_values.qc_employee,
						},
					});
					dialog.hide();
					await this.refresh();
				} finally {
					submitting = false;
				}
			},
		});
		dialog.show();
		// Keep the value in FieldGroup's model as well as in the visible input.
		// This preserves mandatory validation while avoiding a stale/empty
		// callback snapshot during submission.
		await dialog.set_value("inspected_qty", initial_inspected_qty);
		dialog.$wrapper.addClass("se-smartedge-qc-dialog");
		dialog.$wrapper.find(".modal-dialog").css({ width: "96vw", maxWidth: "1440px" });
		dialog.$body.css({
			maxHeight: "calc(100vh - 220px)",
			overflowY: "auto",
			overflowX: window.matchMedia("(max-width: 1100px)").matches ? "auto" : "hidden",
		});
		const update_roll_summary = () => {
			if (!qc_rolls.length) return;
			const rows = dialog.get_values()?.roll_decisions || [];
			const totals = { Passed: 0, "Rework Required": 0, Rejected: 0 };
			for (const row of rows) totals[row.decision] = (totals[row.decision] || 0) + se_floor_meter(row.current_meter_quantity);
			dialog.set_value("accepted_qty", totals.Passed || 0);
			dialog.set_value("rework_qty", totals["Rework Required"] || 0);
			dialog.set_value("rejected_qty", totals.Rejected || 0);
		};
		if (qc_rolls.length) {
			dialog.fields_dict.roll_decisions?.grid?.wrapper?.on("change", update_roll_summary);
			update_roll_summary();
			dialog.fields_dict.roll_decisions?.$wrapper?.addClass("se-roll-inspection-table");
			dialog.fields_dict.roll_decisions?.$wrapper?.css({ width: "100%" });
			dialog.fields_dict.roll_decisions?.$wrapper?.find(".grid, .grid-body, .grid-heading-row").css({ width: "100%" });
			const roll_column_widths = {
				roll_id: "150px",
				current_meter_quantity: "125px",
				width: "90px",
				thickness: "100px",
				color_match: "110px",
				design_match: "110px",
				surface_appearance: "140px",
				print_quality: "115px",
				decision: "145px",
			};
			for (const [fieldname, width] of Object.entries(roll_column_widths)) {
				dialog.fields_dict.roll_decisions?.$wrapper?.find(`.col[data-fieldname="${fieldname}"]`).css({ minWidth: width, width });
			}
			dialog.fields_dict.roll_decisions?.$wrapper?.find(".grid-heading-row .col, .grid-row .col").css({ whiteSpace: "nowrap" });
		}
		const update_accepted_quantity = () => {
			const inspected = flt(dialog.get_value("inspected_qty"));
			const rejected = flt(dialog.get_value("rejected_qty"));
			const rework = flt(dialog.get_value("rework_qty"));
			dialog.set_value("accepted_qty", Math.max(inspected - rejected - rework, 0));
		};
		for (const fieldname of ["inspected_qty", "rejected_qty", "rework_qty"]) {
			const field = dialog.fields_dict[fieldname];
			field.df.onchange = update_accepted_quantity;
			field.$input?.on("input change", update_accepted_quantity);
		}
		update_accepted_quantity();
	}

	async resubmit_qc_rework(card) {
		if (!card.quality_inspection) return;
		await frappe.call({
			method: "smart_edge_custom.manufacturing.quality_control.resubmit_rework",
			args: { quality_inspection: card.quality_inspection },
		});
		await this.refresh();
	}

	view_qc(card) {
		if (card.quality_inspection) {
			frappe.set_route("Form", "Quality Inspection", card.quality_inspection);
		}
	}

	async start_production_job(card) {
		const response = await frappe.call({
			method: `${this.method}.start_production_job`,
			args: {
				plan_entry: card.id,
			},
		});
		if (response.message?.production_job) {
			frappe.set_route("Form", "SmartEdge Production Job", response.message.production_job);
		}
	}

	async open_production_drawer(production, selected_card = null) {
		const response = await frappe.call({
			method: `${this.method}.get_production_plan`,
			args: { production },
		});
		const plan = response.message;
		const rows = (plan.operations || [])
			.map((row) => {
				const mark = row.planned_date ? "Planned" : "Not planned";
				return `<div class="se-drawer-row">
					<strong>${frappe.utils.escape_html(row.sequence || "")}. ${frappe.utils.escape_html(row.operation)}</strong>
					<span>${frappe.utils.escape_html(mark)}${row.planned_date ? ` - ${frappe.datetime.str_to_user(row.planned_date)}` : ""}</span>
				</div>`;
			})
			.join("");
		const dialog = new frappe.ui.Dialog({
			title: plan.production,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "summary",
					options: `
						<div class="se-plan-drawer">
							<p><strong>${frappe.utils.escape_html(plan.item_name || plan.finished_item)}</strong></p>
							<p class="text-muted">${se_format_uom_quantity(plan.qty, plan.uom)} - ${se_format_number(plan.weight, 3)} Kg</p>
							${selected_card ? `
								<div class="se-drawer-focus">
									<div><strong>${__("Operation")}</strong><span>${frappe.utils.escape_html(selected_card.operation || "-")}</span></div>
									<div><strong>${__("Workstation")}</strong><span>${frappe.utils.escape_html(selected_card.workstation || "-")}</span></div>
									<div><strong>${__("Planned")}</strong><span>${frappe.utils.escape_html(get_planned_time_label(selected_card) || "-")}</span></div>
									<div><strong>${__("Employee")}</strong><span>${frappe.utils.escape_html(selected_card.operator_name || "-")}</span></div>
								</div>
							` : ""}
							<p>${__("Compound")}: ${frappe.utils.escape_html(plan.compound || "-")}<br>${__("Base Colour")}: ${frappe.utils.escape_html(plan.base_colour || "-")}<br>${__("Route")}: ${frappe.utils.escape_html(plan.route || "-")}</p>
							<hr>
							${rows}
						</div>
					`,
				},
			],
			primary_action_label: __("Open Production"),
			primary_action: () => frappe.set_route("Form", "Final EB BOM Generator", plan.production),
		});
		dialog.show();
	}

	stop_timers() {
		if (this.timer_interval) {
			clearInterval(this.timer_interval);
			this.timer_interval = null;
		}
	}

	start_timers() {
		const tick = () => {
			this.$body.find(".se-running-timer[data-elapsed]").each((_, element) => {
				const $element = $(element);
				let seconds = cint($element.attr("data-elapsed"));
				if ($element.attr("data-running") === "1") {
					seconds += Math.floor((Date.now() - cint($element.attr("data-rendered-at"))) / 1000);
				}
				$element.text(`${__("Elapsed Time")}: ${format_duration_seconds(seconds)}`);
			});
			this.$body.find(".se-downtime-timer[data-elapsed]").each((_, element) => {
				const $element = $(element);
				const seconds = cint($element.attr("data-elapsed")) + Math.floor((Date.now() - cint($element.attr("data-rendered-at"))) / 1000);
				$element.text(`${__("Downtime")}: ${format_duration_seconds(seconds)}`);
			});
		};
		tick();
		this.timer_interval = setInterval(tick, 1000);
	}
};

function get_execution_identity(card) {
	if (card.execution_key) return card.execution_key;
	if (card.plan_type === "Required Material") {
		return `material:${card.work_order || card.id}`;
	}
	return `production:${card.production}`;
}

function get_operation_display_label(card) {
	if (card.plan_type !== "Required Material") return card.operation || "";
	const material_label = card.material_type === "Compound"
		? __("Compound MIXING")
		: card.material_type === "Base Colour"
			? __("Base Colour MIXING")
			: __("Material MIXING");
	const item_label = card.item_name || card.finished_item || card.bom_no || card.operation || "";
	return item_label ? `${material_label} — ${item_label}` : material_label;
}

function resolve_item_group_placement(operations, week_start, week_end) {
	const unfinished = operations.filter(
		(operation) => !["Completed", "Cancelled"].includes(get_card_status(operation))
	);
	if (!unfinished.length) {
		const completed = operations.filter((operation) =>
			get_card_status(operation) === "Completed" && operation.planned_date &&
			(!week_start || operation.planned_date >= week_start) &&
			(!week_end || operation.planned_date <= week_end)
		);
		completed.sort((left, right) => String(left.planned_date).localeCompare(String(right.planned_date)) || compare_operation_sequence(left, right));
		const anchor = completed[completed.length - 1];
		return anchor ? { column_key: anchor.planned_date, anchor } : null;
	}

	const active = unfinished.find(
		(operation) => ["In Progress", "Paused", "On Hold"].includes(get_card_status(operation)) && operation.planned_date
	);
	if (active) {
		return { column_key: active.planned_date, anchor: active };
	}

	const next_scheduled = unfinished.find((operation) => operation.planned_date);
	if (next_scheduled) {
		return { column_key: next_scheduled.planned_date, anchor: next_scheduled };
	}

	return { column_key: "pending", anchor: unfinished[0] };
}

function compare_operation_sequence(left, right) {
	const left_sequence = cint(left.operation_sequence || 0);
	const right_sequence = cint(right.operation_sequence || 0);
	if (left_sequence !== right_sequence) return left_sequence - right_sequence;
	return String(left.id || "").localeCompare(String(right.id || ""));
}

function get_item_group_status(operations) {
	const statuses = operations.map((operation) => get_card_status(operation));
	if (statuses.length && statuses.every((status) => status === "Completed")) return "Completed";
	if (statuses.some((status) => status === "In Progress")) return "In Progress";
	if (statuses.some((status) => status === "Paused" || status === "On Hold")) return "Paused";
	if (statuses.some((status) => status === "Partially Completed")) return "In Progress";
	if (statuses.some((status) => status === "Completed")) return "In Progress";
	if (statuses.some((status) => status === "Planned" || status === "Ready")) return "Planned";
	if (statuses.length && statuses.every((status) => status === "Cancelled")) return "Cancelled";
	return "Pending";
}

function get_group_priority(operations) {
	const ranks = { Urgent: 4, High: 3, Normal: 2, Low: 1 };
	return operations.reduce(
		(current, operation) => (ranks[operation.priority] || 0) > (ranks[current] || 0) ? operation.priority : current,
		"Low"
	);
}

function compare_item_groups(left, right) {
	const ranks = { Urgent: 4, High: 3, Normal: 2, Low: 1 };
	const priority_difference = (ranks[right.priority] || 0) - (ranks[left.priority] || 0);
	if (priority_difference) return priority_difference;
	const left_start = left.anchor.planned_start || "";
	const right_start = right.anchor.planned_start || "";
	return left_start.localeCompare(right_start) || left.key.localeCompare(right.key);
}

function get_status_class(status) {
	return `status-${String(status || "Pending").toLowerCase().replace(/\s+/g, "-")}`;
}

function get_parent_quantity_label(card) {
	const parts = [];
	if (card.plan_type === "Required Material") {
		parts.push(`${cint(card.planned_batches)} ${__("Batches")}`);
		if (flt(card.planned_weight_kg)) {
			parts.push(`${se_format_number(card.planned_weight_kg, 3)} ${card.uom || ""}`.trim());
		}
	} else {
		if (flt(card.qty)) parts.push(`${se_format_meter(card.qty)} m`);
		if (flt(card.planned_weight_kg)) parts.push(`${se_format_number(card.planned_weight_kg, 3)} Kg`);
	}
	return parts.join(" • ") || __("Quantity not available");
}

function get_operation_quantity_label(card) {
	const parts = [];
	if (card.plan_type === "Required Material") {
		const actual_batches = flt(card.job_actual_qty_meter) || cint(card.work_order_completed_batches);
		const actual_quantity = flt(card.job_actual_qty_kg) || flt(card.work_order_produced_qty);
		if (actual_batches || actual_quantity) {
			if (actual_batches) parts.push(`${se_format_meter(actual_batches)} ${__("batches completed")}`);
			if (actual_quantity) parts.push(`${se_format_number(actual_quantity, 3)} ${card.uom || ""}`.trim());
		} else {
			parts.push(get_parent_quantity_label(card));
		}
	} else {
		if (flt(card.job_actual_qty_meter)) parts.push(`${se_format_meter(card.job_actual_qty_meter)} m ${__("actual")}`);
		if (flt(card.job_actual_qty_kg)) parts.push(`${se_format_number(card.job_actual_qty_kg, 3)} Kg ${__("actual")}`);
		if (!parts.length) {
			if (flt(card.qty)) parts.push(`${se_format_meter(card.qty)} m ${__("planned")}`);
			if (flt(card.planned_weight_kg)) parts.push(`${se_format_number(card.planned_weight_kg, 3)} Kg ${__("planned")}`);
		}
	}
	const released = get_released_qty_label(card);
	if (released) parts.push(released);
	return parts.join(" • ");
}

function has_active_filters(filters = {}) {
	return Object.values(filters).some(Boolean);
}

function se_format_number(value, precision) {
	return flt(value || 0, precision).toLocaleString(undefined, {
		minimumFractionDigits: 0,
		maximumFractionDigits: precision,
	});
}

function se_format_meter(value) {
	return se_round_meter(value).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 });
}

function se_round_meter(value) {
	const number = Number(value);
	if (!Number.isFinite(number)) return 0;
	return number < 0
		? -Math.floor(Math.abs(number) + 0.5)
		: Math.floor(number + 0.5);
}

function se_floor_meter(value) {
	const number = Number(value);
	if (!Number.isFinite(number) || number <= 0) return 0;
	return Math.floor(number);
}

function se_format_uom_quantity(value, uom) {
	const formatted = se_is_meter_uom(uom)
		? se_format_meter(value)
		: se_format_number(value, 6);
	return `${formatted} ${frappe.utils.escape_html(uom || "")}`.trim();
}

function se_is_meter_uom(uom) {
	return ["meter", "metre", "m"].includes(String(uom || "").trim().toLowerCase());
}

function get_invalid_completion_output(values = {}) {
	const fields = {
		actual_qty_kg: "Actual Completed Quantity (Kg)",
		good_qty: "Good Output",
		good_qty_kg: "Good Output (Kg)",
		rejected_qty: "Rejected Output",
		rejected_qty_kg: "Rejected Output (Kg)",
		rework_qty: "Rework",
		rework_qty_kg: "Rework (Kg)",
		usable_scrap: "Usable Scrap",
		unusable_scrap: "Unusable Scrap",
	};
	for (const [fieldname, label] of Object.entries(fields)) {
		const value = values[fieldname] === "" || values[fieldname] == null ? 0 : Number(values[fieldname]);
		if (!Number.isFinite(value) || value < 0) return label;
	}
	return null;
}

function get_schedule_site_now() {
	const value = frappe.datetime.system_datetime();
	return {
		date: value.slice(0, 10),
		time: normalize_schedule_time(value.slice(11, 19)),
	};
}

function get_schedule_time_from_datetime(value) {
	if (!value) return "";
	const parts = String(value).trim().split(/[ T]/);
	return parts[parts.length - 1] || "";
}

function get_time_from_datetime(value) {
	return get_schedule_time_from_datetime(value).slice(0, 5);
}

function get_planned_time_label(card) {
	const start = get_time_from_datetime(card.planned_start);
	const end = get_time_from_datetime(card.planned_end);
	if (start && end) {
		return `${start}–${end}`;
	}
	return start || "";
}

function get_card_status(card) {
	if (card.packing_operation_status) return card.packing_operation_status;
	if (
		card.work_order_is_partial &&
		card.job_status !== "In Progress" &&
		card.job_status !== "Paused" &&
		card.status !== "Completed" &&
		card.status !== "Cancelled"
	) {
		return "Partially Completed";
	}
	if (card.job_status === "Draft") {
		return card.status;
	}
	if (card.plan_type === "Required Material" && card.job_status === "Completed" && card.status !== "Completed") {
		return card.status;
	}
	if (card.job_status === "Completed" && card.job_completion_type === "Partial Completion") {
		return card.status;
	}
	return card.job_status || card.status;
}

function get_qc_badge_html(card) {
	if (!card?.qc_required || !card.qc_display_status) return "";
	const state = {
		"QC Pending": "pending",
		"QC Rework Required": "rework",
		"QC Approved": "approved",
		"QC Rejected": "rejected",
		"Awaiting Manufacturing Output": "waiting",
	}[card.qc_display_status] || "pending";
	return `<span class="se-qc-badge se-qc-${state}">${frappe.utils.escape_html(__(card.qc_display_status))}</span>`;
}

function get_group_qc_status(operations) {
	const statuses = operations.filter((operation) => operation.qc_required).map((operation) => operation.qc_display_status);
	if (statuses.includes("QC Rework Required")) return "QC Rework Required";
	if (statuses.includes("QC Pending")) return "QC Pending";
	if (statuses.includes("QC Rejected")) return "QC Rejected";
	if (statuses.includes("QC Approved")) return "QC Approved";
	if (statuses.includes("Awaiting Manufacturing Output")) return "Awaiting Manufacturing Output";
	return null;
}

function get_status_label(status) {
	if (status === "In Progress") {
		return __("Running");
	}
	if (status === "On Hold") {
		return __("Paused");
	}
	if (status === "Awaiting Manufacturing Output") {
		return __("Waiting for Output");
	}
	return __(status || "Pending");
}

function get_remaining_qty_label(card) {
	const parts = [];
	if (cint(card.work_order_remaining_batches)) {
		parts.push(`${cint(card.work_order_remaining_batches)} ${__("batches remaining")}`);
	}
	if (flt(card.work_order_remaining_qty)) {
		parts.push(`${se_format_number(card.work_order_remaining_qty, 3)} ${card.uom || ""} ${__("remaining")}`);
	}
	if (flt(card.job_remaining_qty_meter)) {
		parts.push(`${se_format_meter(card.job_remaining_qty_meter)} m ${__("remaining")}`);
	}
	if (flt(card.job_remaining_qty_kg)) {
		parts.push(`${se_format_number(card.job_remaining_qty_kg, 3)} Kg ${__("remaining")}`);
	}
	return parts.join(" • ");
}

function get_released_qty_label(card) {
	const parts = [];
	if (flt(card.released_qty_meter)) {
		parts.push(`${se_format_meter(card.released_qty_meter)} m ${__("eligible")}`);
	}
	if (flt(card.released_qty_kg)) {
		parts.push(`${se_format_number(card.released_qty_kg, 3)} Kg ${__("eligible")}`);
	}
	return parts.join(" • ");
}

function get_machine_capacity_labels(capacity) {
	if (!capacity.applicable) return { html: "", tooltip: [] };
	const rate_configured = Boolean(capacity.rate_configured ?? capacity.configured);
	const planned_kg = flt(capacity.planned_kg) > 0
		? `${se_format_number(capacity.planned_kg, 3)} Kg`
		: capacity.quantity_uom === "Kg" ? __("Not Available") : null;
	const planned_meter = flt(capacity.planned_meter) > 0
		? `${se_format_meter(capacity.planned_meter)} Meter`
		: capacity.quantity_uom === "Meter" ? __("Not Available") : null;
	const planned_hours = !rate_configured
		? __("Not Configured")
		: capacity.required_hours === null || capacity.required_hours === undefined
			? __("Not Available")
			: `${se_format_number(capacity.required_hours, 2)} Hours`;
	const available_capacity = !rate_configured
		? __("Not Configured")
		: !capacity.availability_configured || capacity.available_capacity === null || capacity.available_capacity === undefined
			? __("Not Available")
			: se_format_uom_quantity(capacity.available_capacity, capacity.quantity_uom);
	const utilization_value = capacity.workstation_utilization;
	const utilization = utilization_value === null || utilization_value === undefined
		? "N/A"
		: `${se_format_number(utilization_value, 1)}%`;
	const utilization_status = get_utilization_status(utilization_value);
	const rate = rate_configured
		? `${se_format_number(capacity.capacity_rate, 2)} ${capacity.capacity_uom}`
		: __("Not Configured");
	const quantities = [
		planned_kg !== null ? `${__("Planned Kg")}: ${planned_kg}` : null,
		planned_meter !== null ? `${__("Planned Meter")}: ${planned_meter}` : null,
	].filter(Boolean).join(" • ");
	const overload = flt(capacity.overallocated_hours) > 0
		? ` • ${__("Overallocated")}: ${se_format_number(capacity.overallocated_hours, 2)} Hours`
		: "";
	const availability = `${__("Available Capacity")}: ${available_capacity}${overload}`;
	const utilization_explanation = utilization_value === null || utilization_value === undefined
		? capacity.message || capacity.calculation_message || __("Workstation utilization is unavailable because net available hours are zero or not configured.")
		: `${__("Workstation Utilization")}: ${se_format_number(capacity.total_allocated_hours, 2)} ${__("allocated hours")} / ${se_format_number(capacity.net_available_hours, 2)} ${__("net available hours")}`;
	return {
		html: `<div class="se-card-capacity se-capacity-${utilization_status}" title="${frappe.utils.escape_html(utilization_explanation)}">
			${quantities ? `<div>${frappe.utils.escape_html(quantities)}</div>` : ""}
			<div>${frappe.utils.escape_html(`${__("Planned Hours")}: ${planned_hours} • ${__("Rate")}: ${rate}`)}</div>
			<div>${frappe.utils.escape_html(`${availability} • ${__("Utilization")}: ${utilization}`)}</div>
		</div>`,
		tooltip: [
			`${__("Capacity")}: ${rate}`,
			quantities,
			`${__("Planned Hours")}: ${planned_hours}`,
			availability,
			utilization_explanation,
		],
	};
}

function capacity_projection_html(projection = {}) {
	const hours = (value) => `${se_format_number(value, 2)} ${__("Hours")}`;
	const display_date = projection.planned_date && frappe.datetime?.str_to_user
		? frappe.datetime.str_to_user(projection.planned_date)
		: projection.planned_date;
	const utilization = projection.utilization === null || projection.utilization === undefined
		? "N/A"
		: `${se_format_number(projection.utilization, 1)}%`;
	const rows = [
		[__("Workstation"), projection.workstation || "—"],
		[__("Date / Shift"), [display_date, projection.shift || __("All Day")].filter(Boolean).join(" / ")],
		[__("Available Capacity"), hours(projection.available_hours)],
		[__("Already Planned"), hours(projection.already_planned_hours)],
		[__("New Operation"), hours(projection.new_operation_hours)],
		[__("Total Planned"), hours(projection.projected_total_hours)],
		[__("Projected Utilization"), utilization],
		[__("Overload"), hours(projection.overload_hours)],
	];
	const unavailable = projection.availability_status === "unavailable"
		? `<p class="text-danger">${__("No working capacity is configured or available for this date and shift.")}</p>`
		: "";
	return `<p>${__("The selected Workstation does not have sufficient available capacity for this date and shift.")}</p>
	${unavailable}<div class="table-responsive"><table class="table table-bordered table-sm">
		<tbody>${rows.map(([label, value]) => `<tr><th>${frappe.utils.escape_html(label)}</th><td>${frappe.utils.escape_html(value)}</td></tr>`).join("")}</tbody>
	</table></div><p>${__("Do you want to continue scheduling this operation despite the overload?")}</p>`;
}

function capacity_summary_html(projection = {}) {
	if (
		!projection
		|| (projection.status === "not_applicable" && !projection.working_hours_status)
	) return "";
	const value_or_na = (value, suffix = "") =>
		value === null || value === undefined || value === ""
			? __("Not Available")
			: `${se_format_number(value, 2)}${suffix ? ` ${suffix}` : ""}`;
	const display_date = projection.planned_date && frappe.datetime?.str_to_user
		? frappe.datetime.str_to_user(projection.planned_date)
		: projection.planned_date;
	const required_hours = value_or_na(projection.required_hours, __("Hours"));
	const planned_hours = value_or_na(projection.planned_hours, __("Hours"));
	const available_hours = value_or_na(projection.available_hours, __("Hours"));
	const already_planned_hours = value_or_na(projection.already_planned_hours, __("Hours"));
	const working_hours_status = projection.working_hours_status || "not_verified";
	const scheduling_conflict = Boolean(projection.scheduling_conflict);
	const scheduling_conflict_blocked = Boolean(projection.scheduling_conflict_blocked);
	const conflict_operations = projection.conflicting_operations || [];
	const conflicting_operation = projection.conflicting_operation
		|| conflict_operations.map((conflict) => conflict.name).filter(Boolean).join(", ");
	const conflicting_time_interval = projection.conflicting_time_interval
		|| conflict_operations
			.map((conflict) => [conflict.start, conflict.end].filter(Boolean).join(" – "))
			.filter(Boolean)
			.join(", ");
	const working_status_labels = {
		ok: __("Within Working Hours"),
		before_open: __("Before Opening Hours"),
		after_close: __("Working Hours Exceeded"),
		outside_working_hours: __("Outside Working Hours"),
		unavailable: __("Workstation Unavailable"),
		not_configured: __("Working Hours Not Configured"),
		not_verified: __("Not Verified"),
	};
	const remaining_hours =
		!scheduling_conflict_blocked
		&& working_hours_status === "ok"
		&& projection.available_hours !== null && projection.available_hours !== undefined
			&& projection.already_planned_hours !== null && projection.already_planned_hours !== undefined
			? value_or_na(Math.max(flt(projection.available_hours) - flt(projection.already_planned_hours), 0), __("Hours"))
			: scheduling_conflict_blocked
				? __("Not Bookable")
				: working_hours_status === "ok" ? __("Not Available") : __("Not Bookable");
	const rate = projection.capacity_rate
		? `${se_format_number(projection.capacity_rate, 2)} ${projection.capacity_uom || ""}`.trim()
		: __("Not Configured");
	const quantity = projection.planned_quantity
		? se_format_uom_quantity(projection.planned_quantity, projection.quantity_uom)
		: __("Not Available");
	const status_labels = {
		ok: __("Within Capacity"),
		overload: __("Capacity Exceeded"),
		duration_insufficient: __("Duration Insufficient"),
		not_configured: __("Not Configured"),
		invalid_quantity: __("Invalid Quantity"),
		quantity_not_available: __("Quantity Not Available"),
		invalid_capacity_unit: __("Invalid Capacity Unit"),
		availability_not_configured: __("Availability Not Configured"),
		schedule_not_configured: __("Schedule Not Configured"),
		not_applicable: __("Capacity Not Applicable"),
	};
	const status = status_labels[projection.status] || __("Not Verified");
	const status_class = ["ok", "not_applicable"].includes(projection.status) ? "text-success" : "text-warning";
	const scheduling_conflict_label = scheduling_conflict
		? scheduling_conflict_blocked ? __("Yes — Scheduling Blocked") : __("Yes — Parallel Capacity")
		: __("No");
	const rows = [
		[__("Workstation"), projection.workstation || "—"],
		[__("Date / Shift"), [display_date, projection.shift || __("All Day")].filter(Boolean).join(" / ")],
		[__("Planned Start"), projection.planned_start || __("Not Available")],
		[__("Planned End"), projection.planned_end || __("Not Available")],
		[__("Workstation Working Hours"), projection.working_hours || __("Not Configured")],
		[__("Scheduling Conflict"), scheduling_conflict_label],
		[__("Conflicting Operation"), conflicting_operation || "—"],
		[__("Conflicting Time Interval"), conflicting_time_interval || "—"],
		[__("Applicable Rate"), rate],
		[__("Planned Quantity"), quantity],
		[__("Required Duration"), required_hours],
		[__("Expected Duration"), planned_hours],
		[__("Available Machine Hours"), available_hours],
		[__("Existing Scheduled Load"), already_planned_hours],
		[__("Remaining Capacity"), remaining_hours],
		[__("Capacity Status"), `<span class="${status_class}">${frappe.utils.escape_html(status)}</span>`],
		[
			__("Working-Hours Status"),
			'<span class="' + (working_hours_status === "ok" ? "text-success" : "text-danger") + '">' +
				frappe.utils.escape_html(working_status_labels[working_hours_status] || __("Not Verified")) +
				"</span>",
		],
	];
	const messages = [
		projection.message,
		working_hours_status !== "ok" && projection.working_hours_message,
		scheduling_conflict && projection.scheduling_conflict_message,
	].filter(Boolean);
	const message = messages.length
		? '<div class="text-warning mb-2">' + messages.map((value) => '<p class="mb-1">' + frappe.utils.escape_html(value) + '</p>').join("") + '</div>'
		: "";
	return `<div class="se-capacity-summary">${message}<div class="table-responsive"><table class="table table-bordered table-sm mb-0">
		<tbody>${rows.map(([label, value]) => `<tr><th>${frappe.utils.escape_html(label)}</th><td>${typeof value === "string" && value.startsWith("<span") ? value : frappe.utils.escape_html(value)}</td></tr>`).join("")}</tbody>
	</table></div></div>`;
}

function capacity_projection_is_schedulable(projection = {}) {
	if (projection.working_hours_status && projection.working_hours_status !== "ok") return false;
	if (projection.scheduling_conflict_blocked) return false;
	return ["ok", "overload", "not_applicable"].includes(projection.status);
}

function get_utilization_status(utilization) {
	if (utilization === null || utilization === undefined) return "unknown";
	if (flt(utilization) > 100) return "overloaded";
	if (flt(utilization) >= 80) return "high";
	return "normal";
}

function get_timer_html(card, running) {
	const seconds = cint(card.job_productive_elapsed_seconds);
	if (!running && !seconds) {
		return "";
	}
	return `<div class="se-running-timer" data-elapsed="${seconds}" data-rendered-at="${Date.now()}" data-running="${running ? 1 : 0}">${__("Elapsed Time")}: ${format_duration_seconds(seconds)}</div>`;
}

function get_downtime_timer_html(card) {
	const seconds = cint(card.downtime_elapsed_seconds);
	if (!card.downtime_start && !seconds) {
		return "";
	}
	return `<div class="se-downtime-timer" data-elapsed="${seconds}" data-rendered-at="${Date.now()}">${__("Downtime")}: ${format_duration_seconds(seconds)}</div>`;
}

function compute_planned_end(start, duration_hours) {
	if (!start || !duration_hours) return "";
	const parts = String(start).split(":").map((part) => cint(part));
	const date = new Date();
	date.setHours(parts[0] || 0, parts[1] || 0, parts[2] || 0, 0);
	date.setMinutes(date.getMinutes() + flt(duration_hours) * 60);
	return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}:${String(date.getSeconds()).padStart(2, "0")}`;
}

function normalize_schedule_time(value) {
	if (value === null || value === undefined || value === "") return value;
	const time = String(value).trim();
	const match = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(time);
	if (!match) return value;

	const hours = Number(match[1]);
	const minutes = Number(match[2]);
	const seconds = Number(match[3] || 0);
	if (hours > 23 || minutes > 59 || seconds > 59) return value;

	return [hours, minutes, seconds].map((part) => String(part).padStart(2, "0")).join(":");
}

function normalize_time_control(control) {
	if (!control || control.__smartedge_time_normalized) return;
	const validate = control.validate.bind(control);
	control.validate = (value) => validate(normalize_schedule_time(value));
	control.__smartedge_time_normalized = true;
}

function get_planning_error_handlers() {
	return {
		InsufficientMaterialQuantityError: (error) => show_planning_material_shortage(error),
	};
}

function show_planning_material_shortage(error) {
	const payload = get_material_shortage_payload(error);
	const shortages = payload?.shortages || [];
	const messages = shortages.map((row) => {
		const name = frappe.utils.escape_html(row.item_name || row.item_code || __("Material"));
		const quantity = format_qty(flt(row.uncovered ?? row.shortage), row.uom || "");
		return `<li><strong>${name}</strong>: ${frappe.utils.escape_html(quantity)} ${__("additional manufacturing required")}</li>`;
	});
	frappe.msgprint({
		title: __("Additional Material Manufacturing Required"),
		message: messages.length
			? `<ul class="mb-0">${messages.join("")}</ul>`
			: __("The material availability check could not be completed. Please review the linked material plans."),
		indicator: "orange",
	});
}

function get_material_shortage_payload(error) {
	try {
		const messages = JSON.parse(error?._server_messages || "[]");
		for (const value of messages) {
			const envelope = typeof value === "string" ? JSON.parse(value) : value;
			const payload = typeof envelope?.message === "string" ? JSON.parse(envelope.message) : envelope;
			if (payload?.type === "insufficient_material_quantity") return payload;
		}
	} catch (e) {
		return null;
	}
	return null;
}

function set_schedule_date_limits(dialog, date_field, time_field) {
	const today = get_schedule_site_now().date;
	const date_input = dialog.fields_dict[date_field]?.$input;
	date_input?.attr("min", today);
	const update_time_min = () => {
		const selected_date = dialog.get_value(date_field);
		const time_input = dialog.fields_dict[time_field]?.$input;
		if (!time_input) return;
		if (selected_date === today) {
			const system_now = frappe.datetime.system_datetime();
			time_input.attr("min", system_now.slice(11, 16));
		} else {
			time_input.removeAttr("min");
		}
	};
	dialog.fields_dict[date_field]?.$input?.on("change", update_time_min);
	update_time_min();
}

function can_change_workstation(card) {
	const status = get_card_status(card);
	if (!["Pending", "Planned", "Ready"].includes(status)) return false;
	if (card.job_actual_start) return false;
	return !["In Progress", "Paused", "Completed", "Cancelled", "On Hold"].includes(card.job_status);
}

function validate_schedule_in_browser(date_value, time_value) {
	if (!date_value || !time_value) return;
	const parts = String(time_value).split(":").map((part) => cint(part));
	const selected = `${date_value} ${String(parts[0] || 0).padStart(2, "0")}:${String(parts[1] || 0).padStart(2, "0")}:00`;
	const system_now = frappe.datetime.system_datetime().slice(0, 16);
	if (selected.slice(0, 16) < system_now) {
		frappe.msgprint({
			title: __("Invalid Production Planning Schedule"),
			message: `<div class="text-center">
				<div class="fa fa-exclamation-triangle text-warning" style="font-size: 24px; margin-bottom: 12px;" aria-hidden="true"></div>
				<div>${__("Production planning cannot be scheduled for a past date or time.")}</div>
			</div>`,
			indicator: "orange",
		});
		return false;
	}
	return true;
}

function render_batch_consumption_summary(preview) {
	if (preview?.message) {
		return `<p class="text-muted">${frappe.utils.escape_html(preview.message)}</p>`;
	}
	const components = preview?.components || [];
	if (!components.length) {
		return `<p class="text-muted">${__("No batch-controlled prepared materials are required.")}</p>`;
	}
	return components
		.map((component) => {
			const rows = (component.batches || [])
				.map(
					(row) => `<tr>
						<td>${frappe.utils.escape_html(row.batch_no || "")}</td>
						<td>${frappe.utils.escape_html(row.warehouse || "")}</td>
						<td class="text-right">${se_format_uom_quantity(row.available_qty, row.uom)}</td>
						<td class="text-right"><strong>${se_format_uom_quantity(row.quantity_to_consume, row.uom)}</strong></td>
					</tr>`
				)
				.join("");
			return `<div class="mb-3">
				<div class="mb-2"><strong>${frappe.utils.escape_html(component.component_type || "")}: ${frappe.utils.escape_html(component.item_name || component.item_code || "")}</strong></div>
				<div class="table-responsive">
					<table class="table table-bordered table-sm mb-0">
						<thead><tr><th>${__("Batch")}</th><th>${__("Source Warehouse")}</th><th class="text-right">${__("Available Quantity")}</th><th class="text-right">${__("Quantity to Consume")}</th></tr></thead>
						<tbody>${rows}</tbody>
					</table>
				</div>
			</div>`;
		})
		.join("");
}

function format_duration_seconds(seconds) {
	seconds = Math.max(cint(seconds), 0);
	const hours = Math.floor(seconds / 3600);
	const minutes = Math.floor((seconds % 3600) / 60);
	const remaining = seconds % 60;
	return [hours, minutes, remaining].map((value) => String(value).padStart(2, "0")).join(":");
}

function format_qty(value, uom) {
	if (!flt(value)) return "";
	return se_format_uom_quantity(value, uom);
}

const CATEGORY_COLOR_CLASSES = {
	blue: "category-extrusion",
	purple: "category-printing",
	indigo: "category-slitting",
	green: "category-qc",
	teal: "category-packing",
	orange: "category-mixing",
	gray: "category-other",
};

if (typeof module !== "undefined" && module.exports) {
	module.exports = {
		get_card_status,
		get_group_qc_status,
		get_machine_capacity_labels,
		capacity_projection_html,
		capacity_summary_html,
		capacity_projection_is_schedulable,
		get_utilization_status,
		get_invalid_completion_output,
		get_server_error_message,
		get_completion_quantity_defaults,
		sum_roll_quantities,
		read_meter_field_value,
		get_operation_display_label,
		resolve_item_group_placement,
		can_change_workstation,
	};
}
