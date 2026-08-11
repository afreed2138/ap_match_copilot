"""The duplicate guard. Runs at capture, before anything enters the workflow.

Correctness under concurrency does not come from this Python. The exact key is a UNIQUE
index on AP Invoice Intake.exact_key_hash, so when the original and its resend are
captured in the same instant the database picks exactly one winner and the loser gets an
IntegrityError. The fuzzy rule cannot be expressed as an index, so it runs inside a
per-supplier named lock - two captures for the same supplier serialise, captures for
different suppliers do not.
"""

import hashlib
from contextlib import contextmanager
from decimal import Decimal

import frappe

from ap_match.engine.money import money

EXACT = "exact"
FUZZY = "fuzzy"


def exact_key_hash(supplier, invoice_no, amount, currency):
	"""supplier + invoice number + amount + currency, normalised."""
	parts = [
		(supplier or "").strip().lower(),
		(invoice_no or "").strip().upper(),
		str(money(amount)),
		(currency or "").strip().upper(),
	]
	return hashlib.sha256("|".join(parts).encode()).hexdigest()


def edit_distance(a, b):
	a, b = (a or "").strip().upper(), (b or "").strip().upper()
	if a == b:
		return 0
	prev = list(range(len(b) + 1))
	for i, ca in enumerate(a, 1):
		cur = [i]
		for j, cb in enumerate(b, 1):
			cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
		prev = cur
	return prev[-1]


@contextmanager
def supplier_lock(supplier, timeout=10):
	"""MariaDB named lock; the fuzzy window is not expressible as a unique index."""
	key = "ap_match_dup_" + hashlib.sha256((supplier or "").encode()).hexdigest()[:32]
	got = frappe.db.sql("select get_lock(%s, %s)", (key, timeout))[0][0]
	if not got:
		frappe.throw(f"Could not acquire duplicate-guard lock for {supplier}.")
	try:
		yield
	finally:
		frappe.db.sql("select release_lock(%s)", (key,))


def find_fuzzy_duplicate(supplier, invoice_no, amount, invoice_date, dup_cfg, exclude=None):
	"""Same supplier, amount within N%, invoice no within edit distance, dates within N days.

	Dates compared are the invoice dates printed on the documents, not capture timestamps -
	using capture time would flag INV-8809 against INV-8801 and break the matrix.
	"""
	amount = money(amount)
	within = Decimal(str(dup_cfg["amount_within_pct"]))
	low = money(amount * (1 - within / 100))
	high = money(amount * (1 + within / 100))

	candidates = frappe.get_all(
		"AP Invoice Intake",
		filters={
			"supplier": supplier,
			"invoice_total": ("between", [float(low), float(high)]),
			"name": ("!=", exclude or ""),
			"docstatus": ("<", 2),
		},
		fields=["name", "invoice_no", "invoice_date", "invoice_total", "workflow_state"],
		ignore_permissions=True,
	)
	for row in candidates:
		if row.workflow_state == "Duplicate Blocked":
			continue
		if edit_distance(invoice_no, row.invoice_no) > dup_cfg["edit_distance_max"]:
			continue
		if invoice_date and row.invoice_date:
			delta = abs(frappe.utils.date_diff(invoice_date, row.invoice_date))
			if delta > dup_cfg["date_within_days"]:
				continue
		return row.name
	return None


def find_exact_duplicate(key_hash, exclude=None):
	return frappe.db.get_value(
		"AP Invoice Intake",
		{"exact_key_hash": key_hash, "name": ("!=", exclude or "")},
		"name",
	)
