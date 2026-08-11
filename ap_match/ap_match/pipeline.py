"""Runs the deterministic match over a captured intake and lands it in the next state.

Called from a Temporal activity. Nothing here consults agent output; the agents run
alongside to classify and draft, and their numbers are reconciled against these.
"""

import frappe

from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record
from ap_match.engine.matcher import match_invoice

STATE_FOR_OUTCOME = {
	"Matched": "Released",
	"missing_receipt": "Awaiting Receipt",
	"unreadable": "Needs Correction",
}


def run_match(intake_name, actor="Administrator"):
	"""Idempotent: re-running on a corrected invoice re-matches it from current data."""
	doc = frappe.get_doc("AP Invoice Intake", intake_name)

	if doc.workflow_state in ("Duplicate Blocked", "Needs Correction"):
		# Waiting on a human; the guard and the corrector both precede the match.
		return doc.workflow_state

	if doc.workflow_state == "Draft":
		doc.workflow_state = "Matching"
		doc.flags.ignore_permissions = True
		doc.flags.ap_system_transition = True
		doc.save(ignore_permissions=True)

	match_invoice(doc)

	# Persist the match result while still in Matching. Frappe evaluates a transition's
	# condition against the document as it was before this save, so the outcome the
	# condition tests has to already be committed when the state actually moves.
	doc.flags.ignore_permissions = True
	doc.flags.ap_system_transition = True
	doc.save(ignore_permissions=True)

	if doc.match_outcome == "Matched":
		next_state = "Released"
	elif doc.exception_type == "missing_receipt":
		next_state = "Awaiting Receipt"
	elif doc.exception_type == "unreadable":
		next_state = "Needs Correction"
	else:
		next_state = "Parked"

	doc.workflow_state = next_state
	doc.flags.ignore_permissions = True
	doc.flags.ap_system_transition = True
	doc.save(ignore_permissions=True)

	record(
		intake=doc.name,
		event_type="match_computed",
		actor_type="system",
		actor=actor,
		to_state=next_state,
		decision=doc.match_outcome,
		required_level=doc.required_level,
		residual_variance=doc.residual_variance,
		rationale=_explain(doc),
		shown_to_actor=_line_evidence(doc),
	)
	frappe.db.commit()
	return next_state


def _explain(doc):
	if doc.match_outcome == "Matched":
		return (
			f"{doc.match_mode} match passed on all {len(doc.lines)} line(s); "
			"releasing with no human touch."
		)
	return (
		f"{doc.match_mode} match raised {doc.exception_type}; residual "
		f"USD {doc.residual_variance}; resolution {doc.resolution_mode}; "
		f"level {doc.required_level or 'n/a'}; owner {doc.exception_owner_role or 'n/a'}."
	)


def _line_evidence(doc):
	out = []
	for line in doc.lines:
		out.append(
			f"line {line.line_no} {line.item_code}: billed {line.qty} @ {line.rate} "
			f"(authority {line.authority_rate}, received {line.received_qty}) -> "
			f"{line.verdict} {line.exception_types or ''} residual {line.residual}"
		)
	return "\n".join(out)
