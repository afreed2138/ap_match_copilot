"""Row-level scoping, applied where the rows are fetched.

These hooks run inside the query frappe builds for the list view, the report view,
search, and /api/resource alike - so an analyst probing sideways gets the same answer
as an analyst using the Desk. Filtering in the front end would not.
"""

import frappe

# Roles that see the whole queue.
FULL_QUEUE_ROLES = {
	"AP Manager", "Procurement Manager", "VP Procurement", "Controller",
	"System Manager", "Administrator",
}


def _sees_everything(user):
	return bool(FULL_QUEUE_ROLES & set(frappe.get_roles(user)))


def intake_query_conditions(user=None):
	user = user or frappe.session.user
	if user == "Administrator" or _sees_everything(user):
		return ""
	# An AP Analyst sees the invoices they captured, and only those.
	return f"`tabAP Invoice Intake`.`captured_by` = {frappe.db.escape(user)}"


def intake_has_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if user == "Administrator" or _sees_everything(user):
		return True
	return doc.get("captured_by") == user


def decision_log_query_conditions(user=None):
	user = user or frappe.session.user
	if user == "Administrator" or _sees_everything(user):
		return ""
	return (
		"`tabAP Decision Log`.`intake` in ("
		"select name from `tabAP Invoice Intake` where captured_by = "
		f"{frappe.db.escape(user)})"
	)
