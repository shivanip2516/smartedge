const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

let handlers;
const pending = {};
global.frappe = {
	ui: { form: { on: (doctype, events) => { handlers = events; } } },
	utils: { debounce: (callback) => callback },
	call: ({ args }) => new Promise((resolve) => { pending[args.finished_item] = resolve; }),
};
global.__ = (value) => value;
global.cint = (value) => Number(value) || 0;
global.flt = global.cint;
vm.runInThisContext(fs.readFileSync(require.resolve("./smart_edge_custom/doctype/final_eb_bom_generator/final_eb_bom_generator.js"), "utf8"));

function make_form() {
	const frm = {
		doc: { stock_posting_mode: "Physical WIP", finished_item: null, base_colour_item: null },
		is_new: () => true,
		set_query: () => {},
		preview_debounced: () => {},
		set_value: async (fieldname, value) => {
			frm.doc[fieldname] = value;
			if (fieldname === "base_colour_item") handlers.base_colour_item(frm);
		},
	};
	handlers.setup(frm);
	return frm;
}

(async () => {
	const frm = make_form();
	const details = (base_colour_item) => ({ message: { base_colour_item, weight_factor: 1.5 } });

	frm.doc.finished_item = "FINISHED-A";
	const first = handlers.finished_item(frm);
	await Promise.resolve();
	frm.doc.finished_item = "FINISHED-B";
	const second = handlers.finished_item(frm);
	await Promise.resolve();
	pending["FINISHED-A"](details("BASE-A"));
	pending["FINISHED-B"](details("BASE-B"));
	await Promise.all([first, second]);
	assert.equal(frm.doc.base_colour_item, "BASE-B", "stale response must not win");

	frm.doc.finished_item = "FINISHED-A";
	const manual_pending = handlers.finished_item(frm);
	await Promise.resolve();
	await frm.set_value("base_colour_item", "MANUAL-OVERRIDE");
	pending["FINISHED-A"](details("BASE-A"));
	await manual_pending;
	assert.equal(frm.doc.base_colour_item, "MANUAL-OVERRIDE", "manual override must win");

	frm.doc.finished_item = "FINISHED-NONE";
	const unlinked = handlers.finished_item(frm);
	await Promise.resolve();
	pending["FINISHED-NONE"](details(null));
	await unlinked;
	assert.equal(frm.doc.base_colour_item, null, "unlinked product must clear stale selection");

	await frm.set_value("base_colour_item", "MANUAL-WITHOUT-DEFAULT");
	assert.equal(frm.doc.base_colour_item, "MANUAL-WITHOUT-DEFAULT");

	console.log("Final EB Base Colour client checks passed: stale responses, defaults, clearing and overrides.");
})().catch((error) => {
	console.error(error);
	process.exitCode = 1;
});
