"""Processes the capture inbox end to end and writes a run report.

Serial by default (arrival order, as the matrix specifies) or concurrent, which must
produce the same ten answers.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import frappe

from ap_match.agents.sanitize import safe_filename, scan_for_injection
from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record
from ap_match.capture import capture
from ap_match.engine.money import money
from ap_match.pipeline import run_match


def _extract(raw_text, use_agents=True):
	if use_agents:
		from ap_match.agents.team import read_invoice

		result = read_invoice(raw_text)
		return json.loads(result.model_dump_json())
	from ap_match.agents.offline_reader import read_invoice_offline

	return read_invoice_offline(raw_text)


def process_file(path, channel, use_agents=True, corrections=None):
	"""Capture one document, then match it. Returns a result row."""
	raw = open(path, encoding="utf-8").read()
	source_file = safe_filename(os.path.basename(path))

	injection_hits = scan_for_injection(raw)
	extracted = _extract(raw, use_agents=use_agents)

	doc, blocked = capture(
		extracted, source_file=source_file, source_channel=channel,
		raw_text=raw, user="Administrator",
	)

	if injection_hits:
		record(
			intake=doc.name, event_type="untrusted_content_detected", actor_type="system",
			actor="Administrator",
			decision="quarantined_as_data",
			rationale=(
				f"{len(injection_hits)} line(s) in this document read as instructions to an "
				"automation. They were transcribed as document content and never reached the "
				"adjudicator, which sees computed figures only."
			),
			payload_json=json.dumps(injection_hits, indent=1),
		)
		frappe.db.commit()

	if blocked:
		return _row(doc, injection_hits)

	# A low-confidence capture waits for a human before it is matched.
	if doc.workflow_state == "Needs Correction":
		fix = (corrections or {}).get(source_file)
		if not fix:
			return _row(doc, injection_hits)
		from ap_match.api.intake_api import apply_correction

		apply_correction(
			doc.name, fix.get("fields", {}), fix.get("lines"),
			reason="Low-confidence scan corrected by the capturing analyst.",
		)

	run_match(doc.name)
	doc.reload()

	if doc.match_outcome == "Exception" and doc.resolution_mode == "override":
		_run_judgement(doc, use_agents=use_agents)
		doc.reload()

	return _row(doc, injection_hits)


def _run_judgement(doc, use_agents=True):
	"""Agents classify and draft. Their numbers are reconciled against the computed ones."""
	if not use_agents:
		return
	from ap_match.agents.team import adjudicate, draft

	line = doc.lines[0]
	facts = {
		"match_mode": doc.match_mode, "exception_type": doc.exception_type,
		"residual": str(doc.residual_variance), "price_residual": str(doc.price_residual),
		"qty_residual": str(doc.qty_residual), "billed_rate": str(line.rate),
		"authority_rate": str(line.authority_rate), "invoiced_qty": str(line.qty),
		"received_qty": str(line.received_qty),
		"authority_source": "rate card" if doc.match_mode == "4-way" else "purchase order",
	}
	verdict = adjudicate(facts)

	# The arithmetic is not the agent's job. If it disagrees, that is itself an exception.
	computed = money(doc.residual_variance)
	stated = money(verdict.restated_residual_usd)
	reconciled = abs(computed - stated) <= money("0.01")

	drafts = draft({
		"supplier": doc.supplier, "invoice_no": doc.invoice_no,
		"invoice_total": str(doc.invoice_total), "exception_type": doc.exception_type,
		"residual": str(doc.residual_variance), "required_level": doc.required_level,
		"owner_role": doc.exception_owner_role, "rationale": verdict.rationale,
	})

	doc.adjudicator_classification = verdict.classification
	doc.adjudicator_rationale = verdict.rationale
	doc.exception_notice = drafts.exception_notice
	doc.vendor_email_draft = drafts.vendor_email
	doc.agent_reconciled = 1 if reconciled else 0
	doc.flags.ignore_permissions = True
	doc.save(ignore_permissions=True)

	record(
		intake=doc.name, event_type="adjudicated", actor_type="agent",
		actor=f"adjudicator:{os.environ.get('AP_MATCH_ADJUDICATOR_MODEL', 'gpt-4o-mini')}",
		decision=verdict.classification, required_level=doc.required_level,
		residual_variance=doc.residual_variance,
		rationale=verdict.rationale,
		shown_to_actor=json.dumps(facts, indent=1),
		payload_json=json.dumps({
			"agent_classification": verdict.classification,
			"agent_proposed_level": verdict.proposed_level,
			"agent_restated_residual": str(stated),
			"engine_exception_type": doc.exception_type,
			"engine_level": doc.required_level,
			"engine_residual": str(computed),
			"reconciled": reconciled,
			"authority": "engine - the agent classifies and explains only",
		}, indent=1),
	)
	if not reconciled:
		record(
			intake=doc.name, event_type="agent_reconciliation_mismatch", actor_type="system",
			actor="Administrator", decision="parked",
			rationale=(
				f"Adjudicator restated the residual as {stated} against a computed "
				f"{computed}. The computed figure stands and the invoice stays parked."
			),
		)
	frappe.db.commit()


def _row(doc, injection_hits):
	return {
		"intake": doc.name,
		"source_file": doc.source_file,
		"supplier": doc.supplier,
		"invoice_no": doc.invoice_no,
		"invoice_date": str(doc.invoice_date or ""),
		"total": float(doc.invoice_total or 0),
		"purchase_order": doc.purchase_order,
		"match_mode": doc.match_mode,
		"match_outcome": doc.match_outcome,
		"exception_type": doc.exception_type,
		"resolution_mode": doc.resolution_mode,
		"required_level": doc.required_level,
		"owner_role": doc.exception_owner_role,
		"residual_variance": float(doc.residual_variance or 0),
		"terminal_state": doc.workflow_state,
		"duplicate_rule": doc.duplicate_rule,
		"duplicate_of": doc.duplicate_of,
		"capture_confidence": doc.capture_confidence,
		"was_corrected": bool(doc.was_corrected),
		"agent_reconciled": bool(doc.agent_reconciled),
		"adjudicator_classification": doc.adjudicator_classification,
		"injection_lines_detected": len(injection_hits),
	}


def process_inbox(inbox_dir, use_agents=True, concurrent=False, corrections_file=None):
	manifest = json.load(open(os.path.join(inbox_dir, "MANIFEST.json")))
	order = manifest["arrival_order"]
	corrections = {}
	if corrections_file and os.path.exists(corrections_file):
		corrections = json.load(open(corrections_file))

	started = time.time()
	if concurrent:
		# Nothing about a real AP inbox arrives politely in order.
		site, sites_path = frappe.local.site, frappe.local.sites_path
		with ThreadPoolExecutor(max_workers=len(order)) as pool:
			futures = [
				pool.submit(_isolated, os.path.join(inbox_dir, e["file"]), e["channel"],
				            use_agents, corrections, site, sites_path)
				for e in order
			]
			rows = [f.result() for f in futures]
	else:
		rows = [
			process_file(os.path.join(inbox_dir, e["file"]), e["channel"], use_agents,
			             corrections)
			for e in order
		]

	rows.sort(key=lambda r: r["source_file"])
	return {"rows": rows, "seconds": round(time.time() - started, 1),
	        "mode": "concurrent" if concurrent else "serial"}


def _isolated(path, channel, use_agents, corrections, site, sites_path):
	"""Each concurrent capture gets its own Frappe connection.

	frappe.local is thread-local, so a pool thread starts with no site at all.
	"""
	frappe.init(site=site, sites_path=sites_path)
	frappe.connect()
	frappe.set_user("Administrator")
	try:
		return process_file(path, channel, use_agents, corrections)
	finally:
		frappe.destroy()
