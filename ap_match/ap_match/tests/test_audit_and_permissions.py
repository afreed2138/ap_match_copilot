"""An audit history nobody can rewrite, and a queue an analyst cannot read sideways."""

import frappe
from frappe.tests import IntegrationTestCase

from ap_match.ap_match_copilot.doctype.ap_decision_log.ap_decision_log import record, verify_chain
from ap_match.tests.fixtures import capture_one

ANALYST = "ap.analyst@realtech.example"
ANALYST2 = "ap.analyst2@realtech.example"
MANAGER = "ap.manager@realtech.example"


class TestAuditImmutability(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.delete("AP Decision Log")
		frappe.db.commit()
		self.doc, _ = capture_one(invoice_no=f"INV-AU-{frappe.generate_hash(length=6)}")
		self.entry = record(intake=self.doc.name, event_type="test_event",
		                    actor_type="human", actor=ANALYST, decision="approved",
		                    rationale="original reason")

	def test_entry_cannot_be_edited_by_its_author(self):
		frappe.set_user(ANALYST)
		entry = frappe.get_doc("AP Decision Log", self.entry.name)
		entry.rationale = "rewritten"
		with self.assertRaises(frappe.PermissionError):
			entry.save(ignore_permissions=True)
		frappe.set_user("Administrator")

	def test_entry_cannot_be_edited_by_administrator(self):
		"""Privilege is not the point; the refusal is in code, not in permissions."""
		entry = frappe.get_doc("AP Decision Log", self.entry.name)
		entry.rationale = "rewritten by admin"
		with self.assertRaises(frappe.PermissionError):
			entry.save(ignore_permissions=True)

	def test_entry_cannot_be_deleted_even_ignoring_permissions(self):
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("AP Decision Log", self.entry.name, ignore_permissions=True,
			                  force=True)

	def test_no_role_is_granted_write_or_delete(self):
		meta = frappe.get_meta("AP Decision Log")
		for perm in meta.permissions:
			self.assertFalse(perm.write, f"{perm.role} must not have write")
			self.assertFalse(perm.delete, f"{perm.role} must not have delete")

	def test_hash_chain_verifies(self):
		record(intake=self.doc.name, event_type="second", actor_type="system",
		       actor="Administrator", decision="x")
		self.assertIsNone(verify_chain(self.doc.name))

	def test_hash_chain_detects_a_direct_database_edit(self):
		"""Even a write that bypasses the ORM leaves the chain provably inconsistent."""
		frappe.db.set_value("AP Decision Log", self.entry.name, "rationale",
		                    "tampered directly in sql", update_modified=False)
		frappe.db.commit()
		self.assertEqual(verify_chain(self.doc.name), self.entry.name)


class TestOriginalCaptureSurvivesCorrection(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.commit()

	def test_correction_does_not_erase_what_the_vendor_sent(self):
		from ap_match.api.intake_api import apply_correction, get_original_capture

		doc, _ = capture_one(invoice_no="INV-881O")
		doc.db_set("workflow_state", "Needs Correction")
		doc.reload()

		apply_correction(doc.name, {"invoice_no": "INV-8810"}, reason="OCR fix")

		doc.reload()
		self.assertEqual(doc.invoice_no, "INV-8810")
		self.assertTrue(doc.was_corrected)

		original = get_original_capture(doc.name)
		self.assertEqual(original["invoice_no"], "INV-881O",
		                 "the original captured value must still be readable")

		changes = frappe.get_all(
			"AP Decision Log", filters={"intake": doc.name, "event_type": "capture_corrected"},
			fields=["payload_json"])
		self.assertTrue(changes, "the correction is recorded as its own event")
		self.assertIn("INV-881O", changes[0].payload_json)

	def test_original_capture_cannot_be_rewritten(self):
		doc, _ = capture_one(invoice_no="INV-ORIG-1")
		doc.original_capture_json = '{"invoice_no": "forged"}'
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)


class TestAnalystQueueScoping(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.commit()
		mine, _ = capture_one(invoice_no="INV-MINE-1")
		mine.db_set("captured_by", ANALYST)
		theirs, _ = capture_one(invoice_no="INV-THEIRS-1")
		theirs.db_set("captured_by", ANALYST2)
		frappe.db.commit()
		self.mine, self.theirs = mine.name, theirs.name

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_analyst_list_returns_only_their_own(self):
		"""frappe.get_list is the permission-applying query behind Desk list and REST.

		(frappe.get_all deliberately bypasses permissions - it is the internal helper,
		not a route a logged-in analyst can reach, so asserting on it would prove
		nothing either way.)
		"""
		frappe.set_user(ANALYST)
		names = frappe.get_list("AP Invoice Intake", pluck="name")
		self.assertIn(self.mine, names)
		self.assertNotIn(self.theirs, names)

	def test_analyst_cannot_reach_another_analysts_row_by_filtering_for_it(self):
		frappe.set_user(ANALYST)
		names = frappe.get_list("AP Invoice Intake", filters={"name": self.theirs},
		                        pluck="name")
		self.assertEqual(names, [])

	def test_report_view_is_scoped_too(self):
		"""The route a reviewer reaches for when the list view looks filtered."""
		import json

		from frappe.desk.reportview import get

		frappe.set_user(ANALYST)
		frappe.local.form_dict = frappe._dict({
			"doctype": "AP Invoice Intake",
			"fields": json.dumps(["name", "captured_by"]),
			"limit_page_length": 100,
		})
		result = get()
		values = [row[0] for row in result["values"]]
		self.assertIn(self.mine, values)
		self.assertNotIn(self.theirs, values)

	def test_single_document_read_is_refused(self):
		frappe.set_user(ANALYST)
		doc = frappe.get_doc("AP Invoice Intake", self.theirs)
		self.assertFalse(doc.has_permission("read"))

	def test_manager_sees_the_whole_queue(self):
		frappe.set_user(MANAGER)
		names = frappe.get_list("AP Invoice Intake", pluck="name")
		self.assertIn(self.mine, names)
		self.assertIn(self.theirs, names)


class TestRatePermlevel(IntegrationTestCase):
	def test_cost_rate_sits_at_permlevel_one(self):
		meta = frappe.get_meta("AP Subcontractor Rate Card")
		self.assertEqual(meta.get_field("cost_rate").permlevel, 1)

	def test_only_entitled_roles_hold_permlevel_one_read(self):
		meta = frappe.get_meta("AP Subcontractor Rate Card")
		entitled = {p.role for p in meta.permissions if p.permlevel == 1 and p.read}
		self.assertIn("Controller", entitled)
		self.assertIn("VP Procurement", entitled)
		self.assertNotIn("AP Analyst", entitled)
		self.assertNotIn("AP Manager", entitled)
		self.assertNotIn("Procurement Manager", entitled)
