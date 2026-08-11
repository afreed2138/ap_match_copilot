"""Resolves an invoice against ERPNext and runs the tolerance engine over it.

The PO/receipt ground truth is read out of ERPNext every time. Nothing about which PO
has which receipt is written down in this app.
"""

from decimal import Decimal

import frappe

from ap_match.ap_match_copilot.doctype.ap_subcontractor_rate_card.ap_subcontractor_rate_card import (
	resolve_active_rate,
)
from ap_match.engine.money import money, qty
from ap_match.engine.policy import load_policy
from ap_match.engine.tolerance import (
	MISSING_RECEIPT,
	RESOLUTION_MODE,
	RESOLUTION_OVERRIDE,
	RESOLUTION_WAIT,
	LineFacts,
	evaluate_line,
)

# Which role owns each exception type once it parks.
EXCEPTION_OWNER = {
	"price_variance": "Procurement Manager",
	"rate_card_breach": "VP Procurement",
	"quantity_over_receipt": "AP Analyst",
	"no_active_rate_card": "Procurement Manager",
	"missing_receipt": "AP Analyst",
	"duplicate": "AP Manager",
	"unreadable": "AP Analyst",
	"agent_reconciliation_mismatch": "AP Manager",
}


def resolve_purchase_order(supplier, po_ref_raw, lines):
	"""Find the ERPNext PO for this invoice, and the PO line behind each invoice line.

	The reference printed on an invoice is vendor-controlled text and is not a key in
	ERPNext - the seed's POs are named PUR-ORD-*, while the documents say AP-PO-22xx. It
	is also the field OCR mangles on invoice 10. So it is treated as a hint, never a key:
	resolution fingerprints on supplier plus the ordered quantity and rate, and the item
	code is read off the PO line rather than guessed from the vendor's description.

	A site that does carry an explicit external reference gets an exact match instead.
	"""
	if po_ref_raw and frappe.db.has_column("Purchase Order", "ap_po_ref"):
		name = frappe.db.get_value(
			"Purchase Order", {"ap_po_ref": po_ref_raw.strip(), "docstatus": 1}, "name"
		)
		if name:
			return name, "external_ref"

	candidates = frappe.get_all(
		"Purchase Order", filters={"supplier": supplier, "docstatus": 1},
		fields=["name"], ignore_permissions=True,
	)
	best, best_score = None, 0
	for cand in candidates:
		po = frappe.get_doc("Purchase Order", cand.name)
		# Being this supplier's PO at all is worth something; qty then rate discriminate.
		score = 1
		for inv_line in lines:
			for po_line in po.items:
				if qty(po_line.qty) == qty(inv_line.get("qty") or 0):
					score += 3
				if money(po_line.rate) == money(inv_line.get("rate") or 0):
					score += 2
		if score > best_score:
			best, best_score = cand.name, score
	return (best, "fingerprint") if best else (None, "unresolved")


def assign_item_codes(po_name, lines):
	"""Item code comes off the resolved PO line, closest by ordered quantity."""
	if not po_name:
		return
	po_lines = frappe.get_all(
		"Purchase Order Item", filters={"parent": po_name},
		fields=["item_code", "qty", "rate"], ignore_permissions=True,
	)
	if not po_lines:
		return
	for line in lines:
		if line.item_code:
			continue
		want = qty(line.qty or 0)
		best = min(po_lines, key=lambda p: abs(qty(p.qty) - want))
		line.item_code = best.item_code


def po_line_for(po_name, item_code):
	rows = frappe.get_all(
		"Purchase Order Item", filters={"parent": po_name, "item_code": item_code},
		fields=["qty", "rate"], ignore_permissions=True,
	)
	return rows[0] if rows else None


def received_qty_for(po_name, item_code):
	"""None means no receipt document exists at all - a different case from zero received."""
	rows = frappe.db.sql(
		"""
		select sum(pri.received_qty) as received, count(*) as n
		from `tabPurchase Receipt Item` pri
		join `tabPurchase Receipt` pr on pr.name = pri.parent
		where pr.docstatus = 1 and pri.purchase_order = %s and pri.item_code = %s
		""",
		(po_name, item_code), as_dict=True,
	)
	if not rows or not rows[0].n:
		return None
	return qty(rows[0].received or 0)


def match_invoice(intake_doc):
	"""Populates the intake with per-line verdicts and the document-level outcome."""
	policy = load_policy()
	lines_payload = [
		{"item_code": l.item_code, "qty": l.qty, "rate": l.rate} for l in intake_doc.lines
	]
	po_name, how = resolve_purchase_order(
		intake_doc.supplier, intake_doc.po_ref_raw, lines_payload
	)
	intake_doc.purchase_order = po_name
	assign_item_codes(po_name, intake_doc.lines)

	total_price_residual = Decimal("0.00")
	total_qty_residual = Decimal("0.00")
	all_exceptions = []
	modes = set()

	for line in intake_doc.lines:
		category = policy.category_for_item(line.item_code)
		if not category:
			frappe.throw(f"No tolerance category covers item {line.item_code}.")
		modes.add(category.match_mode)

		po_line = po_line_for(po_name, line.item_code) if po_name else None
		carded = None
		if category.match_mode == "4-way":
			card = resolve_active_rate(intake_doc.supplier, line.item_code,
			                           intake_doc.invoice_date)
			carded = card.cost_rate if card else None

		facts = LineFacts(
			item_code=line.item_code,
			invoice_qty=qty(line.qty),
			invoice_rate=money(line.rate),
			invoice_amount=money(line.amount),
			po_rate=money(po_line.rate) if po_line else None,
			po_qty=qty(po_line.qty) if po_line else None,
			received_qty=received_qty_for(po_name, line.item_code) if po_name else None,
			carded_rate=money(carded) if carded is not None else None,
		)
		verdict = evaluate_line(facts, category, policy.auto_pass_cap)

		line.category = category.category
		line.match_mode = category.match_mode
		line.po_rate = float(facts.po_rate) if facts.po_rate is not None else None
		line.received_qty = float(facts.received_qty) if facts.received_qty is not None else None
		line.authority_rate = float(verdict.authority_rate) if verdict.authority_rate else None
		line.verdict = "Pass" if verdict.passed else "Exception"
		line.exception_types = ",".join(verdict.exceptions)
		line.price_variance_pct = float(verdict.price_variance_pct)
		line.qty_variance_pct = float(verdict.qty_variance_pct)
		line.price_residual = float(verdict.price_residual)
		line.qty_residual = float(verdict.qty_residual)
		line.residual = float(verdict.residual)
		line.auto_passed = 1 if verdict.auto_passed else 0
		line.verdict_notes = "\n".join(verdict.notes)

		if not verdict.passed:
			total_price_residual += verdict.price_residual
			total_qty_residual += verdict.qty_residual
			all_exceptions.extend(verdict.exceptions)

	intake_doc.match_mode = "4-way" if "4-way" in modes else "3-way"
	intake_doc.price_residual = float(money(total_price_residual))
	intake_doc.qty_residual = float(money(total_qty_residual))
	intake_doc.residual_variance = float(money(total_price_residual + total_qty_residual))

	if not all_exceptions:
		intake_doc.match_outcome = "Matched"
		intake_doc.exception_type = None
		intake_doc.required_level = None
		intake_doc.resolution_mode = None
		intake_doc.exception_owner_role = None
		return intake_doc

	governing = _governing(all_exceptions)
	intake_doc.match_outcome = "Exception"
	intake_doc.exception_type = governing
	intake_doc.resolution_mode = RESOLUTION_MODE.get(governing, RESOLUTION_OVERRIDE)
	intake_doc.exception_owner_role = EXCEPTION_OWNER.get(governing)

	if intake_doc.resolution_mode == RESOLUTION_OVERRIDE:
		intake_doc.required_level = policy.resolve_level(
			intake_doc.residual_variance, governing
		)
	elif intake_doc.resolution_mode == RESOLUTION_WAIT:
		intake_doc.required_level = None
	else:
		# Corrected at source and re-matched; L1 has no override authority by design.
		intake_doc.required_level = "L1"
	return intake_doc


def _governing(exceptions):
	from ap_match.engine.tolerance import (
		NO_ACTIVE_RATE_CARD,
		PRICE_VARIANCE,
		QUANTITY_OVER_RECEIPT,
		RATE_CARD_BREACH,
	)

	for kind in (MISSING_RECEIPT, NO_ACTIVE_RATE_CARD, RATE_CARD_BREACH, PRICE_VARIANCE,
	             QUANTITY_OVER_RECEIPT):
		if kind in exceptions:
			return kind
	return exceptions[0]
