#!/usr/bin/env python3
"""Completes ERPNext setup for the assignment company, without touching the Desk UI.

    cd <bench> && ./env/bin/python - < infra/bootstrap_site.py

Site comes from FRAPPE_SITE, else the bench default. Idempotent.
"""

import frappe

COMPANY = "RealTech Corporation Inc."
ABBR = "RTC"
COUNTRY = "United States"
CURRENCY = "USD"
FY_START, FY_END = "2026-01-01", "2026-12-31"


def note(msg):
	print(msg, flush=True)


def run_setup_wizard():
	"""The wizard also installs ERPNext's default masters (warehouse types, UOMs, groups)."""
	from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

	frappe.set_user("Administrator")
	frappe.local.flags.in_setup_wizard = True
	setup_complete({
		"language": "English (United States)",
		"country": COUNTRY,
		"timezone": "America/New_York",
		"currency": CURRENCY,
		"company_name": COMPANY,
		"company_abbr": ABBR,
		"chart_of_accounts": "Standard",
		"fy_start_date": FY_START,
		"fy_end_date": FY_END,
		"setup_demo": 0,
		"full_name": "Administrator",
		"email": "admin@realtech.example",
	})
	note(f"  setup wizard completed for {COMPANY}")


def run():
	note("=== bootstrap site: START ===")
	if frappe.db.get_single_value("System Settings", "setup_complete"):
		note("  setup already complete")
	else:
		run_setup_wizard()
	frappe.db.commit()
	note(f"  Companies on site: {frappe.get_all('Company', pluck='name')}")
	note("=== bootstrap site: DONE ===")


if __name__ == "__main__":
	import os
	import sys

	from frappe.utils import get_sites

	sites_path = os.path.abspath("sites" if os.path.isdir("sites") else ".")
	sites = get_sites(sites_path=sites_path)
	site = os.environ.get("FRAPPE_SITE") or (sites[0] if sites else None)
	if not site:
		print("No site found; run from the bench root.")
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
