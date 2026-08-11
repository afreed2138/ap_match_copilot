"""Baseline: converge an existing site onto the current control gate."""

import frappe


def reload_control_gate():
	from ap_match.install import ensure_all

	frappe.reload_doc("ap_match_copilot", "doctype", "ap_invoice_intake")
	frappe.reload_doc("ap_match_copilot", "doctype", "ap_subcontractor_rate_card")
	frappe.reload_doc("ap_match_copilot", "doctype", "ap_tolerance_policy")
	frappe.reload_doc("ap_match_copilot", "doctype", "ap_decision_log")
	ensure_all()
