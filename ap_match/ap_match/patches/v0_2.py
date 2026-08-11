"""Ships a change over live data: a new intake field plus an amended tolerance policy.

Existing intakes keep their captured values and decisions; the new column is
backfilled from what is already on the record rather than by re-running the pipeline.
"""

import frappe


def add_reviewed_at_and_amend_policy():
	frappe.reload_doc("ap_match_copilot", "doctype", "ap_invoice_intake")

	# Backfill the new field for rows captured before it existed.
	if frappe.db.has_column("AP Invoice Intake", "first_reviewed_at"):
		frappe.db.sql(
			"""
			update `tabAP Invoice Intake` i
			set i.first_reviewed_at = (
				select min(d.event_time) from `tabAP Decision Log` d
				where d.intake = i.name and d.actor_type = 'human'
			)
			where i.first_reviewed_at is null
			"""
		)

	# Amend the policy in place - the intakes already decided under it are untouched.
	from ap_match.install import load_tolerance_policy

	load_tolerance_policy()
	frappe.db.commit()
