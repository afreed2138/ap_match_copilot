"""Frappe -> Temporal, without the click ever waiting on Temporal.

An approval writes a row here in the same transaction as the decision. A scheduled
drain delivers it. That is what makes the seam survive the three cases the brief asks
for: a double-click (the idempotency key is unique), a request that times out after the
signal was sent (redelivery is idempotent on Temporal's side too), and Temporal being
down at the moment a human decides (the row simply stays Pending until it is up).
"""

import hashlib
import json

import frappe

MAX_ATTEMPTS = 60


def enqueue_signal(intake, workflow_id, signal_name, payload):
	"""Idempotent by construction - the same decision enqueued twice is one row."""
	if not workflow_id:
		workflow_id = f"ap-invoice-{intake}"

	key_src = json.dumps(
		{"intake": intake, "signal": signal_name, "payload": payload},
		sort_keys=True, separators=(",", ":"),
	)
	idempotency_key = hashlib.sha256(key_src.encode()).hexdigest()

	if frappe.db.exists("AP Signal Outbox", {"idempotency_key": idempotency_key}):
		return None

	doc = frappe.get_doc({
		"doctype": "AP Signal Outbox",
		"intake": intake,
		"workflow_id": workflow_id,
		"signal_name": signal_name,
		"idempotency_key": idempotency_key,
		"payload_json": json.dumps(payload),
		"status": "Pending",
		"attempts": 0,
	})
	doc.insert(ignore_permissions=True)
	return doc.name


def drain_outbox():
	"""Scheduled every minute; also safe to call by hand."""
	from ap_match.temporal_bridge.client import send_signal

	pending = frappe.get_all(
		"AP Signal Outbox", filters={"status": "Pending"},
		fields=["name"], order_by="creation asc", limit=50, ignore_permissions=True,
	)
	delivered = 0
	for row in pending:
		doc = frappe.get_doc("AP Signal Outbox", row.name)
		try:
			send_signal(doc.workflow_id, doc.signal_name, json.loads(doc.payload_json or "{}"))
		except Exception as exc:  # Temporal down or unreachable - stay Pending, try again.
			doc.attempts = (doc.attempts or 0) + 1
			doc.last_error = str(exc)[:500]
			if doc.attempts >= MAX_ATTEMPTS:
				doc.status = "Failed"
			doc.save(ignore_permissions=True)
			frappe.db.commit()
			continue
		doc.status = "Delivered"
		doc.delivered_at = frappe.utils.now_datetime()
		doc.attempts = (doc.attempts or 0) + 1
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		delivered += 1
	return delivered
