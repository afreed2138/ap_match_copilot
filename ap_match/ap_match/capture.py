"""Capture: raw OCR text -> an AP Invoice Intake row, with the duplicate guard applied.

The guard runs here, before anything enters the workflow, so a blocked draft creates no
payable and no exception - it goes straight to the AP Manager to disposition.
"""

import json
from decimal import Decimal

import frappe
from frappe import _

from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record
from ap_match.engine.dedupe import (
	EXACT,
	FUZZY,
	edit_distance,
	exact_key_hash,
	find_exact_duplicate,
	find_fuzzy_duplicate,
	supplier_lock,
)
from ap_match.engine.money import money
from ap_match.engine.policy import load_policy

LOW_CONFIDENCE_THRESHOLD = 0.85

# Flagging one of these means the invoice cannot be identified or valued without a human.
# A flag on anything else (a description, a note) is information, not a blocker: routing
# to correction on any flag at all made the terminal state depend on how talkative the
# reader felt, which moved invoice 2 between Parked and Needs Correction across runs.
CRITICAL_FIELDS = {"currency", "invoice_no", "invoice_date", "total", "supplier_name"}


def resolve_supplier(printed_name):
	"""Vendor-printed names are OCR-damaged ('NIMBUS C0NSULTING LLC'); match, never trust."""
	if not printed_name:
		return None
	printed = printed_name.strip()
	exact = frappe.db.get_value("Supplier", {"supplier_name": printed}, "name")
	if exact:
		return exact

	def norm(s):
		return "".join(ch for ch in s.upper() if ch.isalnum())

	target = norm(printed).replace("0", "O").replace("1", "I")
	best, best_d = None, 999
	for name in frappe.get_all("Supplier", pluck="name"):
		cand = norm(name).replace("0", "O").replace("1", "I")
		d = edit_distance(target, cand)
		if d < best_d:
			best, best_d = name, d
	# Allow roughly one damaged character per eight.
	return best if best_d <= max(2, len(target) // 8) else None


def repair_lines(lines):
	"""Derive a missing qty, rate or amount from the other two, in code.

	The reader is not reliably complete on every layout - it will occasionally return an
	amount and a rate but no quantity. That is arithmetic, which is not the agent's job,
	so it is recovered here deterministically rather than by asking the model again.
	A line is only underdetermined when two of the three are missing.
	"""
	# A row carrying only an amount is a subtotal or total the reader mistook for a line
	# item, not something billed. Drop it, but only when a real line survives - never
	# discard the sole line on a document.
	real = [
		line for line in lines
		if money(line.get("qty") or 0) > 0 or money(line.get("rate") or 0) > 0
	]
	if real:
		lines = real

	repaired = []
	for line in lines:
		qty = money(line.get("qty") or 0)
		rate = money(line.get("rate") or 0)
		amount = money(line.get("amount") or 0)
		if qty <= 0 and rate > 0 and amount > 0:
			qty = money(amount / rate)
		elif rate <= 0 and qty > 0 and amount > 0:
			rate = money(amount / qty)
		elif amount <= 0 and qty > 0 and rate > 0:
			amount = money(qty * rate)
		line = dict(line)
		line["qty"], line["rate"], line["amount"] = float(qty), float(rate), float(amount)
		repaired.append(line)
	return repaired


def check_arithmetic(lines, stated_total):
	"""Structural extraction failures only - a missing quantity or rate, or no lines.

	Without this a line that came back with a zero quantity or rate matches silently and
	produces a nonsense verdict (a rate-card breach with a zero residual, for instance).

	Deliberately narrow. An earlier version also flagged any line whose amount did not
	equal qty x rate, and any document whose lines did not sum to the printed total.
	That reads well but it made a terminal state depend on how the model rounded a
	figure, and it moved invoices between Parked and Needs Correction across runs. The
	match engine recomputes every amount from qty and rate anyway, so a disagreement
	there costs nothing; a missing quantity is the only thing that cannot be recovered.
	"""
	problems = []
	if not lines:
		return ["lines"]

	for idx, line in enumerate(lines, start=1):
		if money(line.get("qty") or 0) <= 0:
			problems.append(f"line[{idx}].qty")
		if money(line.get("rate") or 0) <= 0:
			problems.append(f"line[{idx}].rate")
	return problems


def capture(extracted: dict, *, source_file, source_channel, raw_text, user=None):
	"""Creates one intake. Returns (doc, blocked_reason_or_None)."""
	user = user or frappe.session.user
	policy = load_policy()

	supplier = resolve_supplier(extracted.get("supplier_name"))
	invoice_no = (extracted.get("invoice_no") or "").strip()
	invoice_date = extracted.get("invoice_date")
	currency = (extracted.get("currency") or "USD").strip().upper()
	total = money(extracted.get("total") or 0)

	unreadable = list(extracted.get("unreadable_fields") or [])
	confidence = float(extracted.get("overall_confidence") or 1.0)
	extracted = dict(extracted, lines=repair_lines(extracted.get("lines") or []))
	structural = check_arithmetic(extracted["lines"], total)
	unreadable.extend(structural)
	needs_correction = (
		confidence < LOW_CONFIDENCE_THRESHOLD
		or bool(set(unreadable) & CRITICAL_FIELDS)
		or bool(structural)
	)

	key_hash = exact_key_hash(supplier, invoice_no, total, currency)

	doc = frappe.new_doc("AP Invoice Intake")
	doc.supplier = supplier
	doc.supplier_name_raw = extracted.get("supplier_name")
	doc.invoice_no = invoice_no
	doc.invoice_date = invoice_date
	doc.currency = currency if frappe.db.exists("Currency", currency) else "USD"
	doc.invoice_total = float(total)
	doc.source_file = source_file
	doc.source_channel = source_channel
	doc.raw_text = raw_text
	doc.po_ref_raw = extracted.get("po_ref")
	doc.capture_confidence = confidence
	doc.low_confidence_fields = ", ".join(unreadable) if unreadable else None
	doc.captured_by = user
	doc.match_outcome = "Pending"

	for idx, line in enumerate(extracted.get("lines") or [], start=1):
		doc.append("lines", {
			"line_no": idx,
			"description_raw": line.get("description"),
			"qty": line.get("qty"),
			"rate": line.get("rate"),
			"amount": line.get("amount"),
		})

	# The fuzzy window is not expressible as an index, so it runs under a supplier lock.
	# The exact key is a UNIQUE index, so the database - not this code - settles the race.
	blocked_on, duplicate_of = None, None
	# Close any transaction opened while the reader agent was running, so the guard's
	# reads below start a fresh snapshot under REPEATABLE READ rather than one taken
	# before a competing capture committed.
	frappe.db.commit()
	with supplier_lock(supplier or "unknown"):
		existing = find_exact_duplicate(key_hash)
		if existing:
			blocked_on, duplicate_of = EXACT, existing
		else:
			fuzzy = find_fuzzy_duplicate(
				supplier, invoice_no, total, invoice_date, policy.dup
			)
			if fuzzy:
				blocked_on, duplicate_of = FUZZY, fuzzy

		if blocked_on:
			doc.exact_key_hash = None
			doc.duplicate_of = duplicate_of
			doc.duplicate_rule = blocked_on
			doc.match_outcome = "Blocked"
			doc.exception_type = "duplicate"
			doc.resolution_mode = "override"
			doc.required_level = "L2"
			doc.exception_owner_role = "AP Manager"
		else:
			doc.exact_key_hash = key_hash

		# Frappe requires a new document to enter the workflow at its first state.
		doc.workflow_state = "Draft"
		doc.flags.ignore_permissions = True
		try:
			doc.insert(ignore_permissions=True)
		except frappe.UniqueValidationError:
			# Lost the race on the exact key: another capture of the same invoice won.
			frappe.db.rollback()
			return _recapture_as_blocked(doc, key_hash, user)

		target = ("Duplicate Blocked" if blocked_on
		          else "Needs Correction" if needs_correction else None)
		if target:
			doc.workflow_state = target
			doc.flags.ap_system_transition = True
			doc.save(ignore_permissions=True)

		# Commit before the lock is released. Otherwise the next capture for this
		# supplier acquires the lock, reads a snapshot that does not yet contain this
		# row, and both invoices come through clean - which is how a resend and its
		# original both became payables in the first concurrent run.
		frappe.db.commit()

	record(
		intake=doc.name, event_type="captured", actor_type="system", actor=user,
		to_state=doc.workflow_state,
		decision="blocked_duplicate" if blocked_on else "captured",
		rationale=(
			f"Duplicate guard hit on the {blocked_on} rule against {duplicate_of}."
			if blocked_on else
			f"Captured from {source_file} via {source_channel} at confidence {confidence}."
		),
		payload_json=json.dumps(extracted, default=str)[:100000],
	)
	frappe.db.commit()
	return doc, blocked_on


def _recapture_as_blocked(doc, key_hash, user):
	"""The database picked a winner; this one is stored as the blocked draft."""
	winner = find_exact_duplicate(key_hash)
	doc.exact_key_hash = None
	doc.duplicate_of = winner
	doc.duplicate_rule = EXACT
	doc.match_outcome = "Blocked"
	doc.exception_type = "duplicate"
	doc.resolution_mode = "override"
	doc.required_level = "L2"
	doc.exception_owner_role = "AP Manager"
	doc.workflow_state = "Draft"
	doc.insert(ignore_permissions=True)
	doc.workflow_state = "Duplicate Blocked"
	doc.flags.ap_system_transition = True
	doc.save(ignore_permissions=True)
	record(
		intake=doc.name, event_type="captured", actor_type="system", actor=user,
		to_state=doc.workflow_state, decision="blocked_duplicate",
		rationale=f"Lost the exact-key race to {winner}; stored as a blocked draft.",
	)
	frappe.db.commit()
	return doc, EXACT
