"""Minimal masters for tests, so the suite runs on a clean site without the seed."""

import frappe


def ensure_supplier(name="Nimbus Consulting LLC"):
	if not frappe.db.exists("Supplier Group", "Services"):
		frappe.get_doc({"doctype": "Supplier Group", "supplier_group_name": "Services",
		                "parent_supplier_group": "All Supplier Groups", "is_group": 0}
		               ).insert(ignore_permissions=True)
	if not frappe.db.exists("Supplier", name):
		frappe.get_doc({"doctype": "Supplier", "supplier_name": name,
		                "supplier_group": "Services", "country": "United States",
		                "default_currency": "USD", "supplier_type": "Company"}
		               ).insert(ignore_permissions=True)
	return name


def ensure_item(code="SVC-ENG-OFF-SR"):
	if not frappe.db.exists("UOM", "Hour"):
		frappe.get_doc({"doctype": "UOM", "uom_name": "Hour"}).insert(ignore_permissions=True)
	if not frappe.db.exists("Item Group", "Services"):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": "Services",
		                "parent_item_group": "All Item Groups", "is_group": 0}
		               ).insert(ignore_permissions=True)
	if not frappe.db.exists("Item", code):
		frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code,
		                "item_group": "Services", "stock_uom": "Hour", "is_stock_item": 0,
		                "is_purchase_item": 1}).insert(ignore_permissions=True)
	return code


def ensure_rate_card(supplier, item_code, rate=125.00,
                     effective_from="2026-01-01", effective_to="2026-12-31"):
	existing = frappe.db.get_value("AP Subcontractor Rate Card", {
		"supplier": supplier, "item_code": item_code, "status": "Active"}, "name")
	if existing:
		return existing
	doc = frappe.get_doc({
		"doctype": "AP Subcontractor Rate Card", "supplier": supplier,
		"item_code": item_code, "role": "Engineer", "level": "Senior",
		"geo": "United States", "cost_rate": rate, "currency": "USD", "uom": "Hour",
		"effective_from": effective_from, "effective_to": effective_to, "status": "Active",
	})
	doc.insert(ignore_permissions=True)
	return doc.name


def extracted(invoice_no="INV-TEST-1", total=10000.00, qty=80, rate=125.00,
              supplier="Nimbus Consulting LLC", invoice_date="2026-05-26"):
	return {
		"supplier_name": supplier, "invoice_no": invoice_no,
		"invoice_date": invoice_date, "currency": "USD", "total": total,
		"po_ref": "AP-PO-2231",
		"lines": [{"description": "Senior Engineer", "qty": qty, "rate": rate,
		           "amount": round(qty * rate, 2), "confidence": 1.0}],
		"unreadable_fields": [], "overall_confidence": 1.0,
	}


def capture_one(**kw):
	from ap_match.capture import capture

	ensure_supplier(kw.pop("supplier", "Nimbus Consulting LLC"))
	ensure_item()
	return capture(
		extracted(**kw), source_file="test.txt", source_channel="test",
		raw_text="test", user="Administrator",
	)
