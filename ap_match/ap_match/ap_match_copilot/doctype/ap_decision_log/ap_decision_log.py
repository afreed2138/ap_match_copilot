"""The audit log. Append-only by construction, not by permission alone.

Permissions grant nobody write or delete, but permissions are bypassable with
ignore_permissions=True. The throws below are not - a script with full rights hits
them too, which is what "a history nobody can rewrite" has to mean.
"""

import hashlib
import json

import frappe
from frappe import _
from frappe.model.document import Document


class APDecisionLog(Document):
	def before_insert(self):
		self.event_time = self.event_time or frappe.utils.now_datetime()
		self.prev_hash = _latest_hash()
		self.entry_hash = _compute_hash(self, self.prev_hash)

	def on_update(self):
		# Frappe calls on_update after insert too; only an amendment of an existing row is refused.
		if not self.is_new() and self.get_doc_before_save() is not None:
			frappe.throw(
				_("AP Decision Log entries are immutable. Entry {0} cannot be edited, by any "
				  "user or script.").format(self.name),
				frappe.PermissionError, title=_("Immutable audit record"),
			)

	def on_trash(self):
		frappe.throw(
			_("AP Decision Log entries are permanent. Entry {0} cannot be deleted, by any user "
			  "or script.").format(self.name),
			frappe.PermissionError, title=_("Immutable audit record"),
		)


def _latest_hash():
	row = frappe.get_all("AP Decision Log", fields=["entry_hash"], order_by="creation desc",
	                     limit=1, ignore_permissions=True)
	return row[0].entry_hash if row else "genesis"


def _compute_hash(doc, prev_hash):
	body = json.dumps({
		"intake": doc.intake, "event_type": doc.event_type, "actor": doc.actor,
		"actor_type": doc.actor_type, "from_state": doc.from_state, "to_state": doc.to_state,
		"decision": doc.decision, "residual_variance": str(doc.residual_variance or ""),
		"rationale": doc.rationale, "event_time": str(doc.event_time),
	}, sort_keys=True, separators=(",", ":"))
	return hashlib.sha256((prev_hash + body).encode()).hexdigest()


def record(intake, event_type, actor_type, actor, **kw):
	"""The only way anything gets into the audit log."""
	doc = frappe.get_doc({
		"doctype": "AP Decision Log",
		"intake": intake,
		"event_type": event_type,
		"actor_type": actor_type,
		"actor": actor,
		"event_time": frappe.utils.now_datetime(),
		**kw,
	})
	doc.insert(ignore_permissions=True)
	return doc


def verify_chain(intake=None):
	"""Re-walks the hash chain; returns the first entry whose hash no longer agrees."""
	filters = {"intake": intake} if intake else {}
	rows = frappe.get_all("AP Decision Log", filters=filters, fields=["name"],
	                      order_by="creation asc", ignore_permissions=True)
	prev = "genesis"
	for row in rows:
		doc = frappe.get_doc("AP Decision Log", row.name)
		if doc.prev_hash != prev or doc.entry_hash != _compute_hash(doc, doc.prev_hash):
			return doc.name
		prev = doc.entry_hash
	return None
