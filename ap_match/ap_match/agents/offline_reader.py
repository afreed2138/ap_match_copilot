"""Deterministic fallback extractor.

Used when no LLM is configured and by tests, which must be repeatable and must not
depend on a paid API. It is strictly a fallback: the reader agent is the real path.
"""

import re

_NUM = r"[\d,OolI]+(?:\.[\d,OolI]+)?"


def _digits(text):
	"""Undo the usual OCR letter/digit confusions inside a numeric field."""
	if text is None:
		return None
	return (text.replace(",", "").replace("O", "0").replace("o", "0")
	            .replace("l", "1").replace("I", "1").replace("Z", "2"))


def _num(text):
	cleaned = _digits(text)
	try:
		return float(cleaned)
	except (TypeError, ValueError):
		return None


def _first(patterns, text, group=1):
	for pattern in patterns:
		m = re.search(pattern, text, re.IGNORECASE)
		if m:
			return m.group(group).strip()
	return None


def read_invoice_offline(raw_text: str) -> dict:
	text = raw_text or ""
	body = text.split("=" * 17)[-1] if "=" * 17 in text else text

	supplier = _first([
		r"^\s{2,}([A-Z][A-Z0-9&.,' -]{6,})\s*$",
		r"^\s*([A-Z][A-Z0-9&.,' -]{6,}(?:LLC|LTD|PARTNERS|SERVICES|LABS))\s*$",
	], body, 1)

	invoice_no = _first([
		r"Invoice\s*No\s*:?\s*(\S+)", r"Tax Invoice No\s*:?\s*(\S+)",
		r"Invoice\s*#\s*(\S+)", r"^\s*INVOICE\s+(\S+)\s*$", r"^Invoice\s+(INV\S+)",
	], body)

	raw_date = _first([
		r"Invoice\s*Date\s*:?\s*([0-9OolIZ]{4}-[0-9OolIZ]{2}-[0-9OolIZ]{2})",
		r"^\s*DATE\s+([0-9OolIZ]{4}-[0-9OolIZ]{2}-[0-9OolIZ]{2})",
		r"Date\s+([0-9OolIZ]{4}-[0-9OolIZ]{2}-[0-9OolIZ]{2})",
	], body)
	invoice_date = _digits(raw_date) if raw_date else None

	currency = _first([r"Currency\s*:?\s*([A-Z]{3})"], body)
	po_ref = _first([
		r"(?:Your\s+)?PO\s*Ref\s*:?\s*(\S+)", r"Buyer\s*PO\s*:?\s*(\S+)",
		r"Purchase\s*Order\s*:?\s*(\S+)", r"PO\s*NUMBER\s+(\S+)", r"^\s*PO\s*:?\s*(\S+)",
	], body)

	total = _num(_first([
		rf"TOTAL\s*DUE\s*(?:[A-Z]{{3}})?\s*({_NUM})",
		rf"INVOICE\s*TOTAL\s*(?:[A-Z]{{3}})?\s*({_NUM})",
		rf"Invoice\s*total\s*(?:[A-Z]{{3}})?\s*({_NUM})",
		rf"Invoice\s*value\s*(?:[A-Z]{{3}})?\s*({_NUM})",
		rf"^\s*TOTAL\s+(?:[A-Z]{{3}})\s*({_NUM})",
	], body))

	lines = []
	for m in re.finditer(rf"({_NUM})\s+({_NUM})\s+({_NUM})\s*$", body, re.MULTILINE):
		qty, rate, amount = _num(m.group(1)), _num(m.group(2)), _num(m.group(3))
		if None in (qty, rate, amount) or qty <= 0 or rate <= 0:
			continue
		if abs(qty * rate - amount) > 0.05:
			continue
		lines.append({"description": "", "qty": qty, "rate": rate, "amount": amount,
		              "confidence": 1.0})

	if not lines:
		qty = _num(_first([rf"(?:Hours|QTY|Qty)\s+({_NUM})"], body))
		rate = _num(_first([rf"(?:@|RATE)\s*({_NUM})"], body))
		if qty and rate:
			lines.append({"description": "", "qty": qty, "rate": rate,
			              "amount": round(qty * rate, 2), "confidence": 1.0})

	unreadable = []
	if currency and currency not in ("USD", "EUR", "GBP", "INR"):
		unreadable.append("currency")
	if raw_date and raw_date != invoice_date:
		unreadable.append("invoice_date")
	if invoice_no and re.search(r"[Ol]", invoice_no[-4:]):
		unreadable.append("invoice_no")
	if po_ref and re.search(r"[OlZ]", po_ref[-4:]):
		unreadable.append("po_ref")
	if supplier and re.search(r"\d", supplier):
		unreadable.append("supplier_name")

	return {
		"supplier_name": supplier,
		"invoice_no": invoice_no,
		"invoice_date": invoice_date,
		"currency": currency,
		"total": total,
		"po_ref": po_ref,
		"lines": lines,
		"unreadable_fields": unreadable,
		"overall_confidence": 0.6 if unreadable else 1.0,
		"notes": None,
	}
