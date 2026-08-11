"""Whitelisted entry points. Everything a human or the UI does goes through here."""

import json

import frappe
from frappe import _

from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record

CORRECTABLE_FIELDS = {
	"supplier", "invoice_no", "invoice_date", "currency", "invoice_total", "po_ref_raw",
}
CORRECTABLE_LINE_FIELDS = {"qty", "rate", "amount", "item_code"}


@frappe.whitelist()
def apply_correction(intake_name, corrections, line_corrections=None, reason=None):
	"""A human fixes badly-captured fields.

	The original capture snapshot is never touched, so what the vendor actually sent
	stays readable afterwards; the audit log carries who changed what, to what, and when.
	"""
	doc = frappe.get_doc("AP Invoice Intake", intake_name)
	if isinstance(corrections, str):
		corrections = json.loads(corrections)
	if isinstance(line_corrections, str):
		line_corrections = json.loads(line_corrections or "null")

	if doc.workflow_state not in ("Needs Correction", "Draft"):
		frappe.throw(_("Invoice {0} is in {1}; corrections are only accepted at capture.")
		             .format(intake_name, doc.workflow_state))

	changes = []
	for field, new_value in (corrections or {}).items():
		if field not in CORRECTABLE_FIELDS:
			frappe.throw(_("{0} is not a correctable field.").format(field))
		old = doc.get(field)
		if str(old) != str(new_value):
			doc.set(field, new_value)
			changes.append({"field": field, "from": str(old), "to": str(new_value)})

	for row in (line_corrections or []):
		line = doc.lines[int(row["idx"])]
		for field, new_value in row.get("values", {}).items():
			if field not in CORRECTABLE_LINE_FIELDS:
				frappe.throw(_("{0} is not a correctable line field.").format(field))
			old = line.get(field)
			if str(old) != str(new_value):
				line.set(field, new_value)
				changes.append({"field": f"line[{row['idx']}].{field}",
				                "from": str(old), "to": str(new_value)})

	if not changes:
		return {"changed": []}

	doc.was_corrected = 1
	doc.capture_confidence = 1.0
	doc.low_confidence_fields = None
	doc.workflow_state = "Matching"
	doc.flags.ignore_permissions = True
	doc.save(ignore_permissions=True)

	record(
		intake=doc.name, event_type="capture_corrected", actor_type="human",
		actor=frappe.session.user, from_state="Needs Correction", to_state="Matching",
		decision="corrected",
		rationale=reason or "Low-confidence capture corrected by a human at capture.",
		shown_to_actor=doc.original_capture_json,
		payload_json=json.dumps(changes, indent=1),
	)
	frappe.db.commit()
	return {"changed": changes}


@frappe.whitelist()
def get_original_capture(intake_name):
	"""What the vendor actually sent, whatever has been corrected since."""
	doc = frappe.get_doc("AP Invoice Intake", intake_name)
	doc.check_permission("read")
	return json.loads(doc.original_capture_json or "{}")


@frappe.whitelist()
def disposition_duplicate(intake_name, outcome, reason=None):
	"""AP Manager disposes of a duplicate-guard block. Both outcomes are reachable."""
	if outcome not in ("confirm_duplicate", "release_as_distinct"):
		frappe.throw(_("outcome must be confirm_duplicate or release_as_distinct."))

	doc = frappe.get_doc("AP Invoice Intake", intake_name)
	if doc.workflow_state != "Duplicate Blocked":
		frappe.throw(_("Invoice {0} is not blocked on the duplicate guard.").format(intake_name))

	if outcome == "confirm_duplicate":
		doc.workflow_state = "Rejected"
	else:
		# A legitimate distinct invoice that collided on the fuzzy rule re-enters the
		# pipeline and takes its own exact key.
		from ap_match.engine.dedupe import exact_key_hash

		doc.duplicate_of = None
		doc.duplicate_rule = None
		doc.exception_type = None
		doc.required_level = None
		doc.exact_key_hash = exact_key_hash(
			doc.supplier, doc.invoice_no, doc.invoice_total, doc.currency
		)
		doc.match_outcome = "Pending"
		doc.workflow_state = "Matching"

	doc.flags.ignore_permissions = True
	doc.save(ignore_permissions=True)
	record(
		intake=doc.name, event_type="duplicate_disposition", actor_type="human",
		actor=frappe.session.user, to_state=doc.workflow_state, decision=outcome,
		rationale=reason or f"AP Manager disposition: {outcome}.",
	)
	frappe.db.commit()
	return doc.workflow_state
