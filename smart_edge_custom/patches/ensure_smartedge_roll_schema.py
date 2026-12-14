"""Synchronize the SmartEdge Roll table with its DocType definition.

The roll tracking workflow reads these fields during validation and grouping.
They are standard DocType fields (not Custom Fields), so the supported way to
apply the schema is to reload the DocType from its JSON definition during
migration.  This is intentionally idempotent; Frappe only adds or alters the
columns that differ from the definition.
"""

import frappe


def execute():
	frappe.reload_doc("smart_edge_custom", "doctype", "smartedge_roll")
	frappe.clear_cache(doctype="SmartEdge Roll")
