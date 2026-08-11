"""The match/tolerance engine.

Pure arithmetic over plain dataclasses so it is testable without a database and so no
agent output can reach it. Bands and the auto-pass cap arrive from the Tolerance Policy
doctype - never from a constant here.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from ap_match.engine.money import money, pct, qty

# Exception types the adjudicator may classify into. Kept here so the vocabulary is
# code-owned, not model-owned.
MISSING_RECEIPT = "missing_receipt"
NO_ACTIVE_RATE_CARD = "no_active_rate_card"
RATE_CARD_BREACH = "rate_card_breach"
PRICE_VARIANCE = "price_variance"
QUANTITY_OVER_RECEIPT = "quantity_over_receipt"
DUPLICATE = "duplicate"
UNREADABLE = "unreadable"
AGENT_RECONCILIATION_MISMATCH = "agent_reconciliation_mismatch"

# How an exception gets resolved: corrected at source and re-matched (L1, no override
# authority), an override up the ladder, or simply waiting.
RESOLUTION_REMATCH = "re_match"
RESOLUTION_OVERRIDE = "override"
RESOLUTION_WAIT = "wait"

RESOLUTION_MODE = {
	MISSING_RECEIPT: RESOLUTION_WAIT,
	QUANTITY_OVER_RECEIPT: RESOLUTION_REMATCH,
	UNREADABLE: RESOLUTION_REMATCH,
	NO_ACTIVE_RATE_CARD: RESOLUTION_OVERRIDE,
	RATE_CARD_BREACH: RESOLUTION_OVERRIDE,
	PRICE_VARIANCE: RESOLUTION_OVERRIDE,
	DUPLICATE: RESOLUTION_OVERRIDE,
	AGENT_RECONCILIATION_MISMATCH: RESOLUTION_OVERRIDE,
}


@dataclass(frozen=True)
class Category:
	category: str
	price_tolerance_pct: Decimal
	qty_tolerance_pct: Decimal
	absolute_auto_pass_applies: bool
	match_mode: str  # "3-way" | "4-way"


@dataclass(frozen=True)
class LineFacts:
	"""Everything resolved out of ERPNext and the rate card for one invoice line."""

	item_code: str
	invoice_qty: Decimal
	invoice_rate: Decimal
	invoice_amount: Decimal
	po_rate: Decimal | None = None
	po_qty: Decimal | None = None
	received_qty: Decimal | None = None  # None means no receipt document exists at all
	carded_rate: Decimal | None = None


@dataclass
class LineVerdict:
	item_code: str
	passed: bool
	authority_rate: Decimal | None
	price_residual: Decimal
	qty_residual: Decimal
	residual: Decimal
	price_variance_pct: Decimal
	qty_variance_pct: Decimal
	exceptions: list = field(default_factory=list)
	auto_passed: bool = False
	notes: list = field(default_factory=list)

	@property
	def governing_exception(self):
		"""The exception that drives routing; ordered by how blocking it is."""
		for kind in (MISSING_RECEIPT, NO_ACTIVE_RATE_CARD, RATE_CARD_BREACH,
		             PRICE_VARIANCE, QUANTITY_OVER_RECEIPT):
			if kind in self.exceptions:
				return kind
		return None


def evaluate_line(facts: LineFacts, category: Category, auto_pass_cap) -> LineVerdict:
	"""Verdict for one line. The cap can never rescue a category that opts out of it."""
	cap = money(auto_pass_cap)
	inv_qty = qty(facts.invoice_qty)
	inv_rate = money(facts.invoice_rate)
	four_way = category.match_mode == "4-way"

	exceptions = []
	notes = []

	# The card is authoritative on a contracted line; the PO is just paperwork.
	if four_way:
		if facts.carded_rate is None:
			exceptions.append(NO_ACTIVE_RATE_CARD)
			notes.append("No Active rate card resolves for this key on the bill date.")
			authority_rate = None
		else:
			authority_rate = money(facts.carded_rate)
			notes.append(f"Rate authority: rate card {authority_rate} (PO rate {facts.po_rate}).")
	else:
		authority_rate = money(facts.po_rate) if facts.po_rate is not None else None
		notes.append(f"Rate authority: purchase order {authority_rate}.")

	# Price leg.
	price_residual = Decimal("0.00")
	price_var_pct = Decimal("0")
	if authority_rate is not None:
		rate_diff = inv_rate - authority_rate
		price_residual = money(abs(rate_diff) * inv_qty)
		price_var_pct = abs(pct(rate_diff, authority_rate))
		if price_var_pct > category.price_tolerance_pct:
			exceptions.append(RATE_CARD_BREACH if four_way else PRICE_VARIANCE)

	# Quantity leg. A bill never matches against an unreceived line.
	qty_residual = Decimal("0.00")
	qty_var_pct = Decimal("0")
	if facts.received_qty is None:
		exceptions.append(MISSING_RECEIPT)
		notes.append("No receipt exists for this purchase order line.")
	else:
		received = qty(facts.received_qty)
		over = inv_qty - received
		if over > 0:
			rate_for_value = authority_rate if authority_rate is not None else inv_rate
			qty_residual = money(over * rate_for_value)
			qty_var_pct = pct(over, received) if received else Decimal("100")
			if qty_var_pct > category.qty_tolerance_pct:
				exceptions.append(QUANTITY_OVER_RECEIPT)
				notes.append(f"Invoiced {inv_qty} against {received} received.")

	residual = money(price_residual + qty_residual)

	# The trap: the absolute cap is a per-category opt-in. A 0%-tolerance contracted
	# line parks on any variance at all, however trivial the dollar amount.
	auto_passed = False
	blocking = [e for e in exceptions if e != MISSING_RECEIPT]
	if blocking and category.absolute_auto_pass_applies and residual < cap:
		auto_passed = True
		notes.append(f"Residual {residual} under the {cap} auto-pass cap for {category.category}.")
		exceptions = [e for e in exceptions if e == MISSING_RECEIPT]
	elif blocking and not category.absolute_auto_pass_applies and residual < cap:
		notes.append(
			f"Residual {residual} is under the {cap} cap, but {category.category} "
			"does not take the absolute auto-pass - it parks anyway."
		)

	return LineVerdict(
		item_code=facts.item_code,
		passed=not exceptions,
		authority_rate=authority_rate,
		price_residual=price_residual,
		qty_residual=qty_residual,
		residual=residual,
		price_variance_pct=price_var_pct,
		qty_variance_pct=qty_var_pct,
		exceptions=exceptions,
		auto_passed=auto_passed,
		notes=notes,
	)
