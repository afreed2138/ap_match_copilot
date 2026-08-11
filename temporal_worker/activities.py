"""Temporal activities. Every side effect lives here - the workflow itself is pure.

Frappe is synchronous and not asyncio-safe, so these are sync activities run on the
worker's thread pool, each inside its own Frappe connection.
"""

import json
import os
from contextlib import contextmanager
from dataclasses import dataclass

import frappe
from temporalio import activity
from temporalio.exceptions import ApplicationError

BENCH = os.environ.get("AP_BENCH_PATH", "/home/afreed/Documents/Entries/frappe-bench-v16")
SITE = os.environ.get("FRAPPE_SITE", "apmatch.local")


@contextmanager
def frappe_site():
	sites_path = os.path.join(BENCH, "sites")
	# Frappe resolves its log and file paths relative to the current directory, which
	# has to be the bench's sites/ folder. Every thread targets the same path.
	if os.path.abspath(os.getcwd()) != os.path.abspath(sites_path):
		os.chdir(sites_path)
	frappe.init(site=SITE, sites_path=sites_path)
	frappe.connect()
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.destroy()


@dataclass
class CaptureInput:
	path: str
	channel: str
	use_agents: bool = True


@dataclass
class CaptureResult:
	intake: str
	state: str
	blocked_rule: str | None


@activity.defn
def extract_and_capture(params: CaptureInput) -> CaptureResult:
	"""Reader agent plus the duplicate guard. The LLM call is retried; a parse is not."""
	from ap_match.agents.sanitize import safe_filename, scan_for_injection
	from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record
	from ap_match.capture import capture

	with frappe_site():
		raw = open(params.path, encoding="utf-8").read()
		try:
			if params.use_agents:
				from ap_match.agents.team import read_invoice

				extracted = json.loads(read_invoice(raw).model_dump_json())
			else:
				from ap_match.agents.offline_reader import read_invoice_offline

				extracted = read_invoice_offline(raw)
		except Exception as exc:
			# Transport and rate-limit failures are worth retrying; a schema failure is not.
			if "validation" in str(exc).lower() or "schema" in str(exc).lower():
				raise ApplicationError(f"unreadable document: {exc}",
				                       non_retryable=True) from exc
			raise

		hits = scan_for_injection(raw)
		doc, blocked = capture(
			extracted, source_file=safe_filename(os.path.basename(params.path)),
			source_channel=params.channel, raw_text=raw, user="Administrator",
		)
		if hits:
			record(intake=doc.name, event_type="untrusted_content_detected",
			       actor_type="system", actor="Administrator",
			       decision="quarantined_as_data",
			       rationale=f"{len(hits)} line(s) read as instructions to an automation; "
			                 "transcribed as content and withheld from the adjudicator.",
			       payload_json=json.dumps(hits, indent=1))
			frappe.db.commit()
		return CaptureResult(intake=doc.name, state=doc.workflow_state,
		                     blocked_rule=blocked)


@activity.defn
def run_match(intake: str) -> str:
	from ap_match.pipeline import run_match as _run

	with frappe_site():
		return _run(intake)


@activity.defn
def judge(intake: str) -> str:
	"""Agents classify and draft; the reconciliation check lives inside."""
	from ap_match.runner import _run_judgement

	with frappe_site():
		doc = frappe.get_doc("AP Invoice Intake", intake)
		if doc.match_outcome == "Exception" and doc.resolution_mode == "override":
			_run_judgement(doc, use_agents=True)
		doc.reload()
		return doc.required_level or ""


@activity.defn
def get_state(intake: str) -> str:
	with frappe_site():
		return frappe.db.get_value("AP Invoice Intake", intake, "workflow_state")


@activity.defn
def record_workflow_id(params: dict) -> None:
	with frappe_site():
		frappe.db.set_value("AP Invoice Intake", params["intake"], {
			"temporal_workflow_id": params["workflow_id"],
			"temporal_run_id": params.get("run_id"),
		}, update_modified=False)
		frappe.db.commit()


@activity.defn
def escalate(params: dict) -> str:
	"""An expired SLA is a decision with a named owner, not a log line.

	It never silently releases, never silently rejects, and never leaves the invoice
	sitting there: the required level moves one rung up the ladder and that is recorded.
	"""
	from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record
	from ap_match.engine.ladder import LEVEL_ORDER
	from ap_match.engine.policy import load_policy

	with frappe_site():
		doc = frappe.get_doc("AP Invoice Intake", params["intake"])
		policy = load_policy()
		current = doc.required_level or "L2"
		idx = min(LEVEL_ORDER.index(current) + 1, len(LEVEL_ORDER) - 1)
		new_level = LEVEL_ORDER[idx]
		owners = policy.roles_for(new_level)

		doc.db_set("required_level", new_level, update_modified=False)
		doc.db_set("escalation_count", (doc.escalation_count or 0) + 1,
		           update_modified=False)
		doc.db_set("exception_owner_role", ", ".join(owners), update_modified=False)

		record(intake=doc.name, event_type="sla_expired_escalation", actor_type="system",
		       actor="temporal-sla-timer", decision=f"escalated_to_{new_level}",
		       required_level=new_level, residual_variance=doc.residual_variance,
		       actor_role=", ".join(owners),
		       rationale=(
			       f"The exception SLA expired at {current} with no decision. Escalated to "
			       f"{new_level}, owned by {', '.join(owners)}. The invoice remains parked."
		       ))
		frappe.db.commit()
		return new_level


@activity.defn
def sla_seconds() -> int:
	with frappe_site():
		name = frappe.db.get_value("AP Tolerance Policy", {"is_active": 1}, "name")
		return int(frappe.db.get_value("AP Tolerance Policy", name, "sla_demo_seconds") or 120)
