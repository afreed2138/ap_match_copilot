import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record
from ap_match.engine import release as release_engine

TERMINAL_STATES = {"Released", "Rejected", "Awaiting Receipt"}


class APInvoiceIntake(Document):
	def before_insert(self):
		self.captured_by = self.captured_by or frappe.session.user
		# Frozen at capture: a correction never overwrites what the vendor actually sent.
		if not self.original_capture_json:
			self.original_capture_json = json.dumps(self.as_capture_snapshot(), indent=1)

	def as_capture_snapshot(self):
		return {
			"supplier": self.supplier,
			"supplier_name_raw": self.supplier_name_raw,
			"invoice_no": self.invoice_no,
			"invoice_date": str(self.invoice_date or ""),
			"currency": self.currency,
			"invoice_total": str(self.invoice_total or ""),
			"po_ref_raw": self.po_ref_raw,
			"capture_confidence": self.capture_confidence,
			"low_confidence_fields": self.low_confidence_fields,
			"lines": [
				{"item_code": l.item_code, "description_raw": l.description_raw,
				 "qty": str(l.qty or ""), "rate": str(l.rate or ""), "amount": str(l.amount or "")}
				for l in (self.lines or [])
			],
		}

	def validate(self):
		self.compute_line_amounts()
		self.validate_immutable_original()
		if self.has_value_changed("workflow_state"):
			self.validate_transition()

	def compute_line_amounts(self):
		"""Line amount is derived from qty x rate, server-side.

		The grid script keeps the form live while someone types, but a browser is only
		one of the ways a row gets written - REST, a data import and the capture pipeline
		never run it. Deriving here means the stored amount agrees with the quantity and
		rate on every route. What the vendor originally printed is not lost; it stays in
		original_capture_json.
		"""
		for line in self.lines or []:
			derived = flt(flt(line.qty) * flt(line.rate), line.precision("amount"))
			if flt(line.amount, line.precision("amount")) != derived:
				line.amount = derived

	def validate_immutable_original(self):
		"""The original capture snapshot is written once and never rewritten."""
		if self.is_new():
			return
		before = self.get_doc_before_save()
		if before and before.original_capture_json and \
				before.original_capture_json != self.original_capture_json:
			frappe.throw(_("The original captured values cannot be rewritten."))

	def validate_transition(self):
		before = self.get_doc_before_save()
		from_state = before.workflow_state if before else None
		to_state = self.workflow_state
		user = frappe.session.user

		# Record this approval first, so the release gate below sees the signature that
		# this very transition is adding rather than only the ones already stored.
		if _is_override_transition(from_state, to_state):
			self.validate_maker_checker(user)
			self.record_approver(user)

		if to_state in ("Released",):
			# Single choke point. No agent, prompt or tool reaches this.
			release_engine.assert_release_allowed(self, user)

	def validate_maker_checker(self, user):
		"""The approver is never the analyst who captured the invoice."""
		if user == self.captured_by:
			frappe.throw(
				_("Maker-checker: {0} captured this invoice and cannot approve the override on "
				  "it. A different user at {1} must decide.").format(user, self.required_level),
				frappe.PermissionError, title=_("Maker cannot be checker"),
			)

	def record_approver(self, user):
		"""L5 needs two different people; order does not matter and roles do not double up."""
		roles = set(frappe.get_roles(user))
		if not self.first_approver:
			self.first_approver = user
			self.first_approver_role = _first_matching_role(roles, self.required_level)
			return
		if self.first_approver == user:
			frappe.throw(
				_("{0} has already approved this invoice. L5 requires two different people, "
				  "even if one person holds both roles.").format(user),
				frappe.PermissionError, title=_("Second approver must differ"),
			)
		self.second_approver = user
		self.second_approver_role = _first_matching_role(roles, self.required_level,
		                                                 exclude=self.first_approver_role)
		if not self.second_approver_role:
			frappe.throw(
				_("{0} does not hold the second role required at L5 (already satisfied: {1})."
				  ).format(user, self.first_approver_role), frappe.PermissionError,
			)


def _required_roles(level):
	from ap_match.engine.policy import load_policy

	policy = load_policy()
	return policy.roles_for(level)


def _first_matching_role(user_roles, level, exclude=None):
	for role in _required_roles(level):
		if role != exclude and role in user_roles:
			return role
	return None


def _is_override_transition(from_state, to_state):
	return from_state in ("Parked", "Pending Second Approval") and to_state in (
		"Released", "Pending Second Approval", "Rejected",
	)


def on_workflow_state_change(doc, method=None):
	"""Writes the audit entry and hands the decision to Temporal via the outbox."""
	before = doc.get_doc_before_save()
	if not before or before.workflow_state == doc.workflow_state:
		return

	from ap_match.temporal_bridge.outbox import enqueue_signal

	# Engine-driven moves (capture, match) are made by the workflow itself; signalling
	# them back would deliver to an execution that is not waiting and leave the rows
	# retrying forever. Only a human decision is worth a signal.
	system_driven = bool(doc.flags.get("ap_system_transition"))

	record(
		intake=doc.name,
		event_type="workflow_transition",
		actor_type="system" if system_driven else "human",
		actor=frappe.session.user,
		actor_role=doc.second_approver_role or doc.first_approver_role,
		from_state=before.workflow_state,
		to_state=doc.workflow_state,
		decision=doc.workflow_state,
		required_level=doc.required_level,
		residual_variance=doc.residual_variance,
		rationale=f"Transition {before.workflow_state} -> {doc.workflow_state}",
		shown_to_actor=doc.exception_notice,
	)

	if system_driven:
		return

	# Never call Temporal inline - the click returns without waiting on it.
	enqueue_signal(
		intake=doc.name,
		workflow_id=doc.temporal_workflow_id,
		signal_name="human_decision",
		payload={
			"state": doc.workflow_state,
			"decided_by": frappe.session.user,
			"required_level": doc.required_level,
			"first_approver": doc.first_approver,
			"second_approver": doc.second_approver,
		},
	)
