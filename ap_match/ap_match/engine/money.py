"""Money and quantity arithmetic. Decimal only - the agents never do this."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
QTY_PLACES = Decimal("0.0001")


def money(value) -> Decimal:
	"""Coerce anything (str from OCR, float from Frappe) to a cent-quantised Decimal."""
	if isinstance(value, Decimal):
		d = value
	else:
		try:
			d = Decimal(str(value if value is not None else 0).replace(",", "").strip() or "0")
		except InvalidOperation:
			raise ValueError(f"not a number: {value!r}")
	return d.quantize(CENT, rounding=ROUND_HALF_UP)


def qty(value) -> Decimal:
	if isinstance(value, Decimal):
		d = value
	else:
		try:
			d = Decimal(str(value if value is not None else 0).replace(",", "").strip() or "0")
		except InvalidOperation:
			raise ValueError(f"not a quantity: {value!r}")
	return d.quantize(QTY_PLACES, rounding=ROUND_HALF_UP)


def pct(numerator: Decimal, denominator: Decimal) -> Decimal:
	"""Percentage to 4dp; a zero denominator yields 0 so callers fall back to absolutes."""
	if denominator == 0:
		return Decimal("0")
	return ((numerator / denominator) * 100).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
