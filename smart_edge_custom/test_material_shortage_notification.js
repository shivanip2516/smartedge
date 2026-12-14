const assert = require("assert");
const fs = require("fs");
const vm = require("vm");

const source = fs.readFileSync(
	"apps/smart_edge_custom/smart_edge_custom/smart_edge_custom/doctype/final_eb_bom_generator/final_eb_bom_generator.js",
	"utf8"
);
const handlers = {};
const dialogs = [];
const calls = [];
let stockResponse = {
	message: {
		requirements: [
			{ material_type: "Compound", item_code: "COMP-001", required_batches: 4, available_batches: 1, batches_to_plan: 3, total_manufacturing_quantity: 120, stock_uom: "Kg" },
			{ material_type: "Base Colour", item_code: "BC-001", required_batches: 2, available_batches: 0, batches_to_plan: 2, total_manufacturing_quantity: 40, stock_uom: "Kg" },
		],
	},
};

const context = vm.createContext({
	console,
	setTimeout,
	clearTimeout,
});
context.__ = (value, args = []) => String(value).replace(/\{(\d+)\}/g, (_, index) => args[index] ?? "");
context.cint = (value) => Number.parseInt(value || 0, 10) || 0;
context.flt = (value) => Number(value || 0);
context.frappe = {
	ui: {
		form: { on: (_doctype, events) => Object.assign(handlers, events) },
		Dialog: class {
			constructor(options) {
				this.options = options;
				this.hidden = false;
				dialogs.push(this);
			}
			show() { this.shown = true; }
			hide() { this.hidden = true; }
		},
	},
	utils: {
		debounce: (callback) => callback,
		escape_html: (value) => String(value).replace(/[&<>\"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;" }[char])),
	},
	call: async (options) => {
		calls.push(options);
		return stockResponse;
	},
};
vm.runInContext(source, context, { filename: "final_eb_bom_generator.js" });

const frm = {
	doc: {
		name: "FEBG-TEST",
		finished_item: "FG-001",
		source_warehouse: "Stores - SE",
		compound_item: "COMP-001",
		compound_consumption_batches: 4,
		base_colour_item: "BC-001",
		shade_consumption_batches: 2,
		base_roll_production_method: "Plan Fresh Production",
	},
	preview_debounced: () => {},
	is_new: () => Boolean(frm.doc.__islocal),
	is_dirty: () => Boolean(frm.doc.__unsaved),
};
frm.material_shortage_check_debounced = () => context.check_material_shortage_after_user_change(frm);

async function flush() {
	await new Promise((resolve) => setImmediate(resolve));
	await new Promise((resolve) => setImmediate(resolve));
}

(async () => {
	const availability_call = () => calls.filter((call) => call.method.includes("get_material_stock_availability")).at(-1);
	const assert_current_form_payload = (message) => {
		const call = availability_call();
		assert.ok(call, message);
		assert.strictEqual(call.args.production, null, "unsaved or dirty forms must not send a persisted production name");
		const payload = JSON.parse(call.args.doc);
		assert.strictEqual(payload.compound_consumption_batches, frm.doc.compound_consumption_batches);
		assert.strictEqual(payload.shade_consumption_batches, frm.doc.shade_consumption_batches);
	};

	handlers.compound_item(frm);
	await flush();
	assert.strictEqual(availability_call().args.production, "FEBG-TEST", "saved unchanged forms may use their persisted name");
	assert.strictEqual(availability_call().args.doc, null);
	assert.strictEqual(dialogs.length, 1, "an explicit material change should show one dialog");
	assert.strictEqual(dialogs[0].options.title, "Insufficient Material Stock");
	const fields = dialogs[0].options.fields;
	assert.ok(fields.some((field) => field.fieldtype === "Section Break" && field.label === "Compound"));
	assert.ok(fields.some((field) => field.fieldtype === "Section Break" && field.label === "Base Colour"));
	assert.strictEqual(fields.filter((field) => field.label === "Required Batches").length, 2);
	assert.strictEqual(fields.filter((field) => field.label === "Available Batches").length, 2);
	assert.strictEqual(fields.filter((field) => field.label === "Batches to Manufacture").length, 2);
	assert.ok(fields.some((field) => field.fieldname === "material_stock_message" && field.read_only === 1));
	assert.ok(fields.every((field) => field.fieldtype !== "HTML"), "shortage dialog must use native Frappe fields only");
	handlers.compound_item(frm);
	await flush();
	assert.strictEqual(dialogs.length, 1, "unchanged shortage data should not duplicate the dialog");

	frm.compound_consumption_batches = 5;
	frm.doc.__unsaved = 1;
	stockResponse = { message: { requirements: [{ material_type: "Compound", item_code: "COMP-001", required_batches: 5, available_batches: 1, batches_to_plan: 4 }] } };
	handlers.compound_consumption_batches(frm);
	await flush();
	assert_current_form_payload("dirty saved document must send current form data");
	assert.strictEqual(dialogs.length, 2, "a changed shortage should show a new dialog");

	frm.doc.name = "new-final-eb-bom-generator-mizbkptayc";
	delete frm.doc.__unsaved;
	frm.doc.compound_consumption_batches = 6;
	frm.doc.shade_consumption_batches = 3;
	handlers.compound_consumption_batches(frm);
	await flush();
	assert_current_form_payload("temporary names must use the complete current form data");

	frm.doc.__islocal = 1;
	frm.doc.compound_consumption_batches = 8;
	handlers.compound_consumption_batches(frm);
	await flush();
	assert_current_form_payload("Frappe local documents must use the complete current form data");

	delete frm.doc.__islocal;
	frm.doc.__unsaved = 1;
	frm.doc.compound_consumption_batches = 7;
	frm.doc.shade_consumption_batches = 4;
	handlers.shade_consumption_batches(frm);
	await flush();
	assert_current_form_payload("current Base Colour quantity must be sent in the form payload");

	const countBeforeRouteChange = dialogs.length;
	handlers.printing_route(frm);
	await flush();
	assert.strictEqual(dialogs.length, countBeforeRouteChange, "route changes must not show shortage notifications");

	frm.base_roll_production_method = "Utilize Existing Base Roll Stock";
	handlers.compound_item(frm);
	await flush();
	assert.strictEqual(dialogs.length, countBeforeRouteChange, "existing-base-roll mode must not show the dialog");
	console.log("material shortage notification regression tests: PASS");
})().catch((error) => {
	console.error(error);
	process.exitCode = 1;
});
