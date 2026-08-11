"""Everything the control gate needs, created from code.

Called from after_install and re-called from patches, so a fresh site and an existing
site converge on the same standing gate without anyone opening a form.
"""

import json
import os

import frappe

ROLES = ["AP Analyst", "AP Manager", "Procurement Manager", "VP Procurement", "Controller"]

DEMO_USERS = [
	("ap.analyst@realtech.example", "Ada", "Analyst", ["AP Analyst"]),
	("ap.analyst2@realtech.example", "Ben", "Analyst", ["AP Analyst"]),
	("ap.manager@realtech.example", "Mia", "Manager", ["AP Manager"]),
	("proc.manager@realtech.example", "Pat", "Procurement", ["Procurement Manager"]),
	("vp.procurement@realtech.example", "Vic", "Procurement", ["VP Procurement"]),
	("controller@realtech.example", "Cleo", "Controller", ["Controller"]),
]
DEMO_PASSWORD = "APmatch#2026"

WORKFLOW_NAME = "AP Invoice Intake Approval"

STATES = [
	# state, doc_status, style, roles that may edit in this state
	("Draft", "0", "", "AP Analyst"),
	("Duplicate Blocked", "0", "Warning", "AP Manager"),
	("Needs Correction", "0", "Warning", "AP Analyst"),
	("Matching", "0", "Info", "AP Analyst"),
	("Parked", "0", "Warning", "AP Manager"),
	("Pending Second Approval", "0", "Warning", "Controller"),
	("Awaiting Receipt", "0", "Info", "AP Analyst"),
	("Released", "0", "Success", "AP Manager"),
	("Rejected", "0", "Danger", "AP Manager"),
]

# state, action, next_state, allowed role, condition
TRANSITIONS = [
	("Draft", "Start Match", "Matching", "AP Analyst", ""),
	("Needs Correction", "Submit Correction", "Matching", "AP Analyst", ""),

	# Capture-time outcomes. A doc must be inserted in the workflow's first state, so the
	# guard and the confidence check move it out of Draft immediately afterwards.
	("Draft", "Start Match", "Duplicate Blocked", "AP Analyst",
	 'doc.match_outcome == "Blocked"'),
	("Draft", "Start Match", "Needs Correction", "AP Analyst", ""),

	# Outcomes the engine drives. Conditioned on what the deterministic match wrote, so
	# an analyst cannot use these to step around the ladder: the only reachable release
	# here is one the match already passed.
	("Matching", "Start Match", "Released", "AP Analyst",
	 'doc.match_outcome == "Matched"'),
	("Matching", "Start Match", "Parked", "AP Analyst",
	 'doc.match_outcome == "Exception" and doc.exception_type != "missing_receipt"'),
	("Matching", "Start Match", "Awaiting Receipt", "AP Analyst",
	 'doc.exception_type == "missing_receipt"'),
	("Matching", "Start Match", "Needs Correction", "AP Analyst",
	 'doc.exception_type == "unreadable"'),
	("Duplicate Blocked", "Confirm Duplicate", "Rejected", "AP Manager", ""),
	("Duplicate Blocked", "Release As Distinct", "Matching", "AP Manager", ""),

	# Override ladder. The condition gates on the level the engine resolved.
	("Parked", "Override", "Released", "AP Manager", 'doc.required_level == "L2"'),
	("Parked", "Override", "Released", "Procurement Manager", 'doc.required_level == "L3"'),
	("Parked", "Override", "Released", "VP Procurement", 'doc.required_level == "L4"'),

	# L5 needs two signatures. Either role may go first - order must not matter.
	("Parked", "Approve", "Pending Second Approval", "Controller",
	 'doc.required_level == "L5"'),
	("Parked", "Approve", "Pending Second Approval", "VP Procurement",
	 'doc.required_level == "L5"'),
	("Pending Second Approval", "Approve", "Released", "Controller",
	 'doc.required_level == "L5"'),
	("Pending Second Approval", "Approve", "Released", "VP Procurement",
	 'doc.required_level == "L5"'),

	("Parked", "Reject", "Rejected", "AP Manager", ""),
	("Parked", "Reject", "Rejected", "VP Procurement", ""),
	("Parked", "Reject", "Rejected", "Controller", ""),
	("Pending Second Approval", "Reject", "Rejected", "Controller", ""),
	("Pending Second Approval", "Reject", "Rejected", "VP Procurement", ""),

	("Awaiting Receipt", "Start Match", "Matching", "AP Analyst", ""),
]

ACTIONS = ["Start Match", "Submit Correction", "Confirm Duplicate", "Release As Distinct",
           "Override", "Approve", "Reject", "Escalate"]


def _data_path(filename):
	return os.path.join(os.path.dirname(__file__), "fixtures", "data", filename)


def ensure_roles():
	for role in ROLES:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({
				"doctype": "Role", "role_name": role, "desk_access": 1,
			}).insert(ignore_permissions=True)


def ensure_users():
	for email, first, last, roles in DEMO_USERS:
		if frappe.db.exists("User", email):
			user = frappe.get_doc("User", email)
		else:
			user = frappe.get_doc({
				"doctype": "User", "email": email, "first_name": first, "last_name": last,
				"send_welcome_email": 0, "user_type": "System User",
				"new_password": DEMO_PASSWORD,
			})
			user.insert(ignore_permissions=True)
		existing = {r.role for r in user.roles}
		for role in roles:
			if role not in existing:
				user.append("roles", {"role": role})
		user.save(ignore_permissions=True)


def load_tolerance_policy():
	"""Bands, cap, duplicate rules and ladder from JSON into the doctype."""
	data = json.load(open(_data_path("tolerance_policy.json")))
	company = frappe.db.get_value("Company", {"company_name": data["company"]}, "name") \
		or frappe.db.get_value("Company", {}, "name")
	if not company:
		frappe.throw("No Company on this site; complete ERPNext setup before installing ap_match.")

	code = data["policy_code"]
	if frappe.db.exists("AP Tolerance Policy", code):
		doc = frappe.get_doc("AP Tolerance Policy", code)
		doc.categories = []
		doc.ladder = []
	else:
		doc = frappe.new_doc("AP Tolerance Policy")
		doc.policy_code = code

	doc.company = company
	doc.currency = data.get("currency", "USD")
	doc.is_active = 1
	doc.effective_from = data.get("effective_from")
	doc.effective_to = data.get("effective_to")
	doc.absolute_auto_pass_usd = data["absolute_auto_pass_usd"]

	fuzzy = data["duplicate_guard"]["fuzzy"]
	doc.dup_amount_within_pct = fuzzy["amount_within_pct"]
	doc.dup_invoice_no_edit_distance_max = fuzzy["invoice_no_edit_distance_max"]
	doc.dup_invoice_date_within_days = fuzzy["invoice_date_within_days"]

	sla = data.get("sla", {})
	doc.sla_capture_hours = sla.get("capture_hours", 4)
	doc.sla_exception_business_days = sla.get("exception_resolution_business_days", 2)

	for cat in data["categories"]:
		doc.append("categories", {
			"category": cat["category"],
			"description": cat.get("description"),
			"price_tolerance_pct": cat["price_tolerance_pct"],
			"qty_tolerance_pct": cat["qty_tolerance_pct"],
			"absolute_auto_pass_applies": 1 if cat["absolute_auto_pass_applies"] else 0,
			"match_mode": cat["match_mode"],
			"items": ",".join(cat.get("items", [])),
		})

	for level in data["approval_ladder"]:
		doc.append("ladder", {
			"level": level["level"],
			"role": level["role"],
			"authority": level.get("authority"),
			"residual_usd_min": level.get("residual_usd_min"),
			"residual_usd_max": level.get("residual_usd_max"),
			"requires_two_approvers": 1 if level.get("requires_two_approvers") else 0,
			"minimum_level_for": ",".join(level.get("minimum_level_for", [])),
		})

	doc.flags.ignore_permissions = True
	doc.save() if doc.name else doc.insert(ignore_permissions=True)


def load_rate_cards():
	"""Loads `rows` only. _overlap_test is deliberately not loaded - it is the guard's test."""
	data = json.load(open(_data_path("rate_cards.json")))
	loaded = 0
	for row in data["rows"]:
		if not frappe.db.exists("Supplier", row["supplier"]):
			continue
		existing = frappe.db.get_value("AP Subcontractor Rate Card", {
			"supplier": row["supplier"], "item_code": row["item_code"],
			"effective_from": row["effective_from"], "effective_to": row["effective_to"],
		}, "name")
		if existing:
			continue
		doc = frappe.get_doc({
			"doctype": "AP Subcontractor Rate Card",
			"supplier": row["supplier"], "item_code": row["item_code"],
			"role": row["role"], "level": row["level"], "geo": row["geo"],
			"cost_rate": row["cost_rate"], "currency": row["currency"], "uom": row["uom"],
			"effective_from": row["effective_from"], "effective_to": row["effective_to"],
			"status": row["status"],
		})
		doc.flags.ignore_permissions = True
		doc.insert(ignore_permissions=True)
		loaded += 1
	return loaded


def ensure_workflow():
	for action in ACTIONS:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({
				"doctype": "Workflow Action Master", "workflow_action_name": action,
			}).insert(ignore_permissions=True)

	for state, _ds, style, _role in STATES:
		if not frappe.db.exists("Workflow State", state):
			frappe.get_doc({
				"doctype": "Workflow State", "workflow_state_name": state, "style": style,
			}).insert(ignore_permissions=True)

	if frappe.db.exists("Workflow", WORKFLOW_NAME):
		wf = frappe.get_doc("Workflow", WORKFLOW_NAME)
		wf.states = []
		wf.transitions = []
	else:
		wf = frappe.new_doc("Workflow")
		wf.workflow_name = WORKFLOW_NAME

	wf.document_type = "AP Invoice Intake"
	wf.workflow_state_field = "workflow_state"
	wf.is_active = 1
	wf.send_email_alert = 0

	for state, doc_status, style, role in STATES:
		wf.append("states", {
			"state": state, "doc_status": doc_status, "style": style,
			"allow_edit": role,
		})
	for state, action, next_state, role, condition in TRANSITIONS:
		wf.append("transitions", {
			"state": state, "action": action, "next_state": next_state,
			"allowed": role, "condition": condition, "allow_self_approval": 0,
		})

	wf.flags.ignore_permissions = True
	wf.save() if wf.name else wf.insert(ignore_permissions=True)


def ensure_all():
	ensure_roles()
	ensure_users()
	load_tolerance_policy()
	load_rate_cards()
	ensure_workflow()
	frappe.db.commit()


def after_install():
	ensure_all()
	print("ap_match: control gate installed (roles, users, policy, rate cards, workflow).")


def before_tests():
	"""Test sites get the same standing gate as a real install."""
	frappe.clear_cache()
	if not frappe.db.get_value("Company", {}, "name"):
		from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

		frappe.local.flags.in_setup_wizard = True
		setup_complete({
			"language": "English (United States)", "country": "United States",
			"timezone": "America/New_York", "currency": "USD",
			"company_name": "RealTech Corporation Inc.", "company_abbr": "RTC",
			"chart_of_accounts": "Standard",
			"fy_start_date": "2026-01-01", "fy_end_date": "2026-12-31", "setup_demo": 0,
		})
	ensure_all()
