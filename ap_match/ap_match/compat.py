"""Compatibility shims for native ERPNext, kept apart from the control gate itself.

erpnext 16.11 made Purchase Order.title mandatory with the brace-default
`{supplier_name}`. Frappe only resolves brace-defaults through new_doc(), so any
scripted `get_doc({...}).insert()` - including the assignment's own seed - fails
validation. We fill it rather than patch the seed, so the seed stays as shipped.
"""

import frappe


def purchase_order_before_insert(doc, method=None):
	if not doc.get("title"):
		doc.title = doc.get("supplier_name") or doc.get("supplier") or "Purchase Order"


def purchase_receipt_before_insert(doc, method=None):
	if not doc.get("title"):
		doc.title = doc.get("supplier_name") or doc.get("supplier") or "Purchase Receipt"
