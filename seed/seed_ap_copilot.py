#!/usr/bin/env python3
# Copyright (c) 2026, Fyntwin.
"""
seed_ap_copilot.py - the starting position for the AP Match Copilot assignment.

Creates ONLY native ERPNext master + transaction data:

    Supplier             5 vendors (subcontractors + managed services)
    Item                 5 service items (non-stock, UOM = Hour)
    Purchase Order       6 submitted POs
    Purchase Receipt     5 submitted receipts (one PO is deliberately un-received,
                         and one is only partially received)

It does NOT create the Company - complete the ERPNext setup wizard first, with
RealTech Corporation Inc. / RTC / United States / USD. And it does NOT create
anything from your app - no intake doctype, no rate card, no tolerance policy,
no workflow. Those are the assignment.

The rate cards and the tolerance policy ship as JSON under data/ so you can load
them into your own doctypes however you like. The vendor invoices you must
process live in data/inbox/.

RUN IT (from the folder that contains this file):

    docker compose exec -T backend bash -lc \
      'cd /home/frappe/frappe-bench && ./env/bin/python -' < seed_ap_copilot.py

If your bench container is not called `backend`, swap the name. On the
frappe_docker pwd.yml stack it is `backend`.

Tested against Frappe/ERPNext v16.

Idempotent and additive: it only creates, never deletes. Re-run it any time you
want the starting position back.
"""

import frappe

SITE = None  # resolved from the bench if not running inside a site context

COMPANY_NAME = "RealTech Corporation Inc."
COMPANY_ABBR = "RTC"
CURRENCY = "USD"
COUNTRY = "United States"

# The bill dates in data/inbox/ run late May / early June 2026. POs and receipts
# sit before them, and every date is in the past - ERPNext rejects a future receipt.
RECEIPT_DATE = "2026-05-25"
SCHEDULE_DATE = "2026-05-31"


def note(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- masters

SUPPLIERS = [
    # name, group, country, currency
    ("Nimbus Consulting LLC", "Services", "United States", "USD"),
    ("Bluewave Infotech Pvt Ltd", "Services", "India", "USD"),
    ("Northwind Managed Services", "Services", "United States", "USD"),
    ("Orion Cloud Labs", "Services", "United States", "USD"),
    ("Vertex Digital Partners", "Services", "United States", "USD"),
]

ITEMS = [
    # code, name
    ("SVC-ENG-OFF-SR", "Senior Engineer - Subcontracted"),
    ("SVC-QA-NEAR-MID", "QA Analyst - Subcontracted"),
    ("SVC-DEVOPS-SR", "DevOps Engineer - Managed Service"),
    ("SVC-SUPPORT-L1", "L1 Support Analyst - Managed Service"),
    ("SVC-MIGRATION-SR", "Migration Engineer - Subcontracted"),
]

# po_ref, po_date, supplier, [(item, qty, rate)], received_qty_by_item (None = no receipt)
# Each PO gets its own transaction_date - that pair is how the seed recognises its
# own records on a re-run without adding a custom field to a vanilla site.
PURCHASE_ORDERS = [
    (
        "AP-PO-2231",
        "2026-05-01",
        "Nimbus Consulting LLC",
        [("SVC-ENG-OFF-SR", 80, 125.00)],
        {"SVC-ENG-OFF-SR": 80},
    ),
    (
        "AP-PO-2232",
        "2026-05-02",
        "Bluewave Infotech Pvt Ltd",
        [("SVC-QA-NEAR-MID", 120, 45.00)],
        {"SVC-QA-NEAR-MID": 120},
    ),
    (
        "AP-PO-2233",
        "2026-05-03",
        "Northwind Managed Services",
        [("SVC-DEVOPS-SR", 160, 95.00)],
        {"SVC-DEVOPS-SR": 100},  # partial receipt on purpose
    ),
    (
        "AP-PO-2234",
        "2026-05-04",
        "Orion Cloud Labs",
        [("SVC-SUPPORT-L1", 200, 30.00)],
        None,  # invoice will arrive before any receipt exists
    ),
    (
        "AP-PO-2235",
        "2026-05-05",
        "Vertex Digital Partners",
        [("SVC-MIGRATION-SR", 1000, 125.00)],
        {"SVC-MIGRATION-SR": 1000},
    ),
    (
        "AP-PO-2236",
        "2026-05-06",
        "Nimbus Consulting LLC",
        [("SVC-ENG-OFF-SR", 40, 125.00)],
        {"SVC-ENG-OFF-SR": 40},
    ),
]


def resolve_company():
    """The ERPNext setup wizard makes the company. This seed only finds it."""
    if frappe.db.exists("Company", COMPANY_NAME):
        note(f"  company  {COMPANY_NAME}")
        return COMPANY_NAME

    existing = frappe.get_all("Company", pluck="name")
    if len(existing) == 1:
        note(f"  company  using the site's only company: {existing[0]}")
        return existing[0]

    if not existing:
        raise SystemExit(
            "\nNo Company on this site.\n"
            "Open the site in a browser and complete the ERPNext setup wizard first:\n"
            f"    Company      {COMPANY_NAME}\n"
            f"    Abbreviation {COMPANY_ABBR}\n"
            f"    Country      {COUNTRY}\n"
            f"    Currency     {CURRENCY}\n"
            "Then re-run this seed.\n"
        )

    raise SystemExit(
        f"\nThis site has {len(existing)} companies and none of them is "
        f"'{COMPANY_NAME}'.\n"
        "Create that company, or edit COMPANY_NAME at the top of this file to name the "
        "one you want the purchase orders raised against.\n"
    )


def ensure_uom():
    if not frappe.db.exists("UOM", "Hour"):
        frappe.get_doc({"doctype": "UOM", "uom_name": "Hour", "must_be_whole_number": 0}).insert(
            ignore_permissions=True
        )
        note("  uom      Hour created")


def ensure_supplier_group(group):
    if not frappe.db.exists("Supplier Group", group):
        frappe.get_doc(
            {
                "doctype": "Supplier Group",
                "supplier_group_name": group,
                "parent_supplier_group": "All Supplier Groups",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)


def seed_suppliers():
    note("Suppliers")
    for name, group, country, currency in SUPPLIERS:
        if frappe.db.exists("Supplier", name):
            note(f"  {name} exists")
            continue
        ensure_supplier_group(group)
        frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": name,
                "supplier_group": group,
                "country": country,
                "default_currency": currency,
                "supplier_type": "Company",
            }
        ).insert(ignore_permissions=True)
        note(f"  {name} created")


def seed_items():
    note("Items (service, non-stock, UOM = Hour)")
    if not frappe.db.exists("Item Group", "Services"):
        frappe.get_doc(
            {
                "doctype": "Item Group",
                "item_group_name": "Services",
                "parent_item_group": "All Item Groups",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)

    for code, item_name in ITEMS:
        if frappe.db.exists("Item", code):
            note(f"  {code} exists")
            continue
        frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": code,
                "item_name": item_name,
                "item_group": "Services",
                "stock_uom": "Hour",
                "is_stock_item": 0,
                "is_purchase_item": 1,
                "is_sales_item": 0,
                "include_item_in_manufacturing": 0,
            }
        ).insert(ignore_permissions=True)
        note(f"  {code} created")


# ---------------------------------------------------------------- transactions


def seed_purchase_orders(company):
    note("Purchase Orders")
    made = {}
    for po_no, po_date, supplier, lines, _received in PURCHASE_ORDERS:
        existing = frappe.db.get_value(
            "Purchase Order",
            {"supplier": supplier, "transaction_date": po_date, "docstatus": 1},
            "name",
        )
        if existing:
            note(f"  {po_no} -> {existing} exists")
            made[po_no] = existing
            continue

        doc = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "company": company,
                "supplier": supplier,
                "transaction_date": po_date,
                "schedule_date": SCHEDULE_DATE,
                "currency": CURRENCY,
                "conversion_rate": 1.0,
                "status": "Draft",
                "items": [
                    {
                        "item_code": code,
                        "qty": qty,
                        "rate": rate,
                        "uom": "Hour",
                        "conversion_factor": 1.0,
                        "schedule_date": SCHEDULE_DATE,
                    }
                    for code, qty, rate in lines
                ],
            }
        )
        doc.insert(ignore_permissions=True)
        doc.submit()
        made[po_no] = doc.name
        total = sum(q * r for _c, q, r in lines)
        note(f"  {po_no} -> {doc.name}  {supplier}  {CURRENCY} {total:,.2f}")
    return made


def seed_receipts(made):
    note("Purchase Receipts")
    from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

    for po_no, _po_date, supplier, lines, received in PURCHASE_ORDERS:
        po_name = made.get(po_no)
        if not po_name:
            continue
        if received is None:
            note(f"  {po_no} -> NO RECEIPT (invoice-before-receipt case, on purpose)")
            continue

        already = frappe.db.exists(
            "Purchase Receipt Item", {"purchase_order": po_name, "docstatus": 1}
        )
        if already:
            note(f"  {po_no} receipt exists")
            continue

        try:
            pr = make_purchase_receipt(po_name)
            pr.posting_date = RECEIPT_DATE
            pr.set_posting_time = 1
            for row in pr.items:
                row.qty = received.get(row.item_code, row.qty)
                row.received_qty = row.qty
            pr.insert(ignore_permissions=True)
            pr.submit()
            qty_txt = ", ".join(f"{k} x {v}" for k, v in received.items())
            note(f"  {po_no} -> {pr.name}  ({qty_txt})")
        except Exception as exc:  # noqa: BLE001 - seed must report, not die
            note(f"  !! {po_no} receipt failed: {exc}")
            note("     Create the receipt by hand from the PO if you hit this.")


# ---------------------------------------------------------------- verify


def verify(company):
    note("")
    note("Verify")
    note(f"  Company          {company}")
    note(f"  Suppliers        {frappe.db.count('Supplier')}")
    note(f"  Service items    {frappe.db.count('Item', {'item_group': 'Services'})}")
    note(f"  Submitted POs    {frappe.db.count('Purchase Order', {'docstatus': 1})}")
    note(f"  Submitted PRs    {frappe.db.count('Purchase Receipt', {'docstatus': 1})}")
    note("")
    note("  PO -> receipt map (this is what your match engine reads):")
    for po_no, po_date, supplier, lines, received in PURCHASE_ORDERS:
        name = frappe.db.get_value(
            "Purchase Order",
            {"supplier": supplier, "transaction_date": po_date, "docstatus": 1},
            "name",
        )
        state = "no receipt" if received is None else ", ".join(
            f"{k}={v}" for k, v in received.items()
        )
        note(f"    {po_no:12s} {name or '(missing)':16s} {supplier:32s} received: {state}")


def run():
    note("=== AP Match Copilot seed: START ===")
    company = resolve_company()
    ensure_uom()
    seed_suppliers()
    seed_items()
    made = seed_purchase_orders(company)
    seed_receipts(made)
    frappe.db.commit()
    verify(company)
    note("=== AP Match Copilot seed: DONE ===")
    note("")
    note("Next: load data/tolerance_policy.json and data/rate_cards.json into your")
    note("own doctypes, then start processing data/inbox/.")


if __name__ == "__main__":
    import os
    import sys

    from frappe.utils import get_sites

    # frappe resolves logs and file paths relative to the CURRENT directory, so it has
    # to be the bench's sites/ folder - not the bench root. Works either way.
    sites_path = os.path.abspath("sites" if os.path.isdir("sites") else ".")

    sites = get_sites(sites_path=sites_path)
    if not sites:
        print("No site found. Run this from the bench root (/home/frappe/frappe-bench).")
        sys.exit(1)

    site = SITE or os.environ.get("FRAPPE_SITE") or sites[0]
    if site not in sites:
        print(f"Site {site} not found. Sites on this bench: {', '.join(sites)}")
        sys.exit(1)
    print(f"(site: {site})")

    os.chdir(sites_path)
    frappe.init(site=site, sites_path=sites_path)
    frappe.connect()
    frappe.flags.in_import = True
    try:
        run()
    except Exception:
        import traceback

        traceback.print_exc()
        frappe.db.rollback()
        raise
    finally:
        frappe.destroy()
