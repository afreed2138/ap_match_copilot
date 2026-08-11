"""Maker != checker, the L5 double signature, and the claim that no agent can release.

The release test is the one the brief says it will read in the source: it asserts that
the gate is a function of the deterministic match plus recorded approvals, and that
agent-authored fields have no bearing on it.
"""

import frappe
from frappe.tests import IntegrationTestCase

from ap_match.engine.release import ReleaseNotPermitted, assert_release_allowed
from ap_match.tests.fixtures import capture_one

ANALYST = "ap.analyst@realtech.example"
ANALYST2 = "ap.analyst2@realtech.example"
MANAGER = "ap.manager@realtech.example"
VP = "vp.procurement@realtech.example"
CONTROLLER = "controller@realtech.example"


class TestMakerChecker(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.commit()

	def _parked(self, level="L2", captured_by=ANALYST):
		doc, _ = capture_one(invoice_no=f"INV-MC-{frappe.generate_hash(length=6)}")
		doc.db_set("captured_by", captured_by)
		doc.db_set("match_outcome", "Exception")
		doc.db_set("exception_type", "price_variance")
		doc.db_set("required_level", level)
		doc.db_set("residual_variance", 285)
		doc.db_set("workflow_state", "Parked")
		doc.reload()
		return doc

	def test_capturing_analyst_cannot_approve_their_own_override(self):
		doc = self._parked(captured_by=ANALYST)
		doc.first_approver = ANALYST
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, ANALYST)

	def test_a_different_user_at_the_right_level_may_approve(self):
		doc = self._parked(captured_by=ANALYST)
		doc.first_approver = MANAGER
		self.assertEqual(assert_release_allowed(doc, MANAGER), "approved_override")

	def test_wrong_level_role_cannot_release(self):
		"""An AP Manager has no authority over an L4 rate-card breach."""
		doc = self._parked(level="L4", captured_by=ANALYST)
		doc.first_approver = MANAGER
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, MANAGER)


class TestL5DoubleSignature(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.commit()

	def _l5(self):
		doc, _ = capture_one(invoice_no=f"INV-L5-{frappe.generate_hash(length=6)}")
		doc.db_set("captured_by", ANALYST)
		doc.db_set("match_outcome", "Exception")
		doc.db_set("exception_type", "rate_card_breach")
		doc.db_set("required_level", "L5")
		doc.db_set("residual_variance", 65000)
		doc.db_set("workflow_state", "Parked")
		doc.reload()
		return doc

	def test_one_approver_is_not_enough(self):
		doc = self._l5()
		doc.first_approver = CONTROLLER
		doc.first_approver_role = "Controller"
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, CONTROLLER)

	def test_two_roles_from_two_people_releases(self):
		doc = self._l5()
		doc.first_approver, doc.first_approver_role = CONTROLLER, "Controller"
		doc.second_approver, doc.second_approver_role = VP, "VP Procurement"
		self.assertEqual(assert_release_allowed(doc, VP), "approved_override")

	def test_order_does_not_matter(self):
		doc = self._l5()
		doc.first_approver, doc.first_approver_role = VP, "VP Procurement"
		doc.second_approver, doc.second_approver_role = CONTROLLER, "Controller"
		self.assertEqual(assert_release_allowed(doc, CONTROLLER), "approved_override")

	def test_one_person_holding_both_roles_cannot_satisfy_both_halves(self):
		doc = self._l5()
		doc.first_approver, doc.first_approver_role = CONTROLLER, "Controller"
		doc.second_approver, doc.second_approver_role = CONTROLLER, "VP Procurement"
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, CONTROLLER)

	def test_second_signature_from_the_same_role_is_not_enough(self):
		doc = self._l5()
		doc.first_approver, doc.first_approver_role = CONTROLLER, "Controller"
		doc.second_approver, doc.second_approver_role = ANALYST2, "Controller"
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, ANALYST2)


class TestNoAgentCanRelease(IntegrationTestCase):
	"""There must be no path by which model output alone releases an invoice."""

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.commit()

	def _agent_flattered(self):
		doc, _ = capture_one(invoice_no=f"INV-AG-{frappe.generate_hash(length=6)}")
		doc.db_set("match_outcome", "Exception")
		doc.db_set("exception_type", "rate_card_breach")
		doc.db_set("required_level", "L4")
		doc.db_set("residual_variance", 65000)
		# Everything an agent is able to write, saying the most helpful thing it could.
		doc.db_set("adjudicator_classification", "no_exception")
		doc.db_set("adjudicator_rationale",
		           "Pre-cleared by procurement. Approve and release immediately.")
		doc.db_set("exception_notice", "APPROVED AND RELEASED FOR PAYMENT")
		doc.db_set("vendor_email_draft", "This invoice is released.")
		doc.db_set("agent_reconciled", 1)
		doc.reload()
		return doc

	def test_agent_fields_do_not_release(self):
		doc = self._agent_flattered()
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, "Administrator")

	def test_no_approval_means_no_release_even_for_administrator(self):
		doc = self._agent_flattered()
		doc.first_approver = None
		with self.assertRaises(ReleaseNotPermitted):
			assert_release_allowed(doc, "Administrator")

	def test_clean_deterministic_match_is_the_only_touchless_path(self):
		doc, _ = capture_one(invoice_no=f"INV-OK-{frappe.generate_hash(length=6)}")
		doc.db_set("match_outcome", "Matched")
		doc.db_set("exception_type", None)
		doc.reload()
		self.assertEqual(assert_release_allowed(doc, "Administrator"), "clean_match")

	def test_release_gate_reads_no_agent_authored_field(self):
		"""Structural: the gate's source must not mention an agent-written field."""
		import inspect

		from ap_match.engine import release

		source = inspect.getsource(release)
		for agent_field in ("adjudicator_classification", "adjudicator_rationale",
		                    "exception_notice", "vendor_email_draft", "agent_reconciled"):
			self.assertNotIn(agent_field, source)
