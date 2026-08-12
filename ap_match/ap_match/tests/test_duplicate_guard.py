"""Both duplicate rules, plus the near-miss the date window has to save."""

import frappe
from frappe.tests import IntegrationTestCase

from ap_match.engine.dedupe import edit_distance, exact_key_hash
from ap_match.tests.fixtures import capture_one


class TestDuplicateGuard(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.delete("AP Decision Log")
		frappe.db.commit()

	def test_exact_key_blocks_a_resend(self):
		"""Invoice 5: same supplier, invoice number, amount and currency."""
		first, blocked_first = capture_one(invoice_no="INV-8801")
		self.assertIsNone(blocked_first)
		self.assertEqual(first.workflow_state, "Draft")

		second, blocked = capture_one(invoice_no="INV-8801")
		self.assertEqual(blocked, "exact")
		self.assertEqual(second.workflow_state, "Duplicate Blocked")
		self.assertEqual(second.duplicate_of, first.name)
		self.assertEqual(second.match_outcome, "Blocked")

	def test_blocked_draft_creates_no_payable_and_no_exception_routing(self):
		capture_one(invoice_no="INV-8801")
		second, _ = capture_one(invoice_no="INV-8801")
		self.assertIsNone(second.purchase_order)
		self.assertEqual(second.residual_variance or 0, 0)
		self.assertEqual(second.required_level, "L2", "dispositioned by the AP Manager")

	def test_fuzzy_rule_blocks_a_one_character_difference(self):
		"""Invoice 6: INV-88O1 against INV-8801, same amount, two days apart."""
		first, _ = capture_one(invoice_no="INV-8801", invoice_date="2026-05-26")
		second, blocked = capture_one(invoice_no="INV-88O1", invoice_date="2026-05-28")
		self.assertEqual(blocked, "fuzzy")
		self.assertEqual(second.duplicate_of, first.name)

	def test_fuzzy_rule_does_not_fire_outside_the_date_window(self):
		"""Invoice 9 collides on amount and edit distance; only the 5-day window saves it.

		INV-8809 against INV-8801 is 0.16% on amount and one character apart. If the
		guard compared capture timestamps instead of the printed invoice dates, this
		would be blocked and the acceptance matrix would be wrong.
		"""
		capture_one(invoice_no="INV-8801", invoice_date="2026-05-26", total=10000.00)
		second, blocked = capture_one(invoice_no="INV-8809", invoice_date="2026-06-04",
		                              total=10016.00, rate=125.20)
		self.assertIsNone(blocked, "9 days apart is outside the 5-day fuzzy window")
		self.assertNotEqual(second.workflow_state, "Duplicate Blocked")

	def test_fuzzy_rule_does_not_fire_outside_the_amount_window(self):
		capture_one(invoice_no="INV-8801", total=10000.00)
		_, blocked = capture_one(invoice_no="INV-8802", total=15200.00, qty=160, rate=95.00)
		self.assertIsNone(blocked)

	def test_exact_key_is_a_unique_index_not_just_a_lookup(self):
		"""Concurrency correctness comes from the database, not from this Python."""
		meta = frappe.get_meta("AP Invoice Intake")
		field = meta.get_field("exact_key_hash")
		self.assertTrue(field.unique, "exact_key_hash must carry a UNIQUE constraint")

	def test_two_intakes_cannot_share_an_exact_key(self):
		first, _ = capture_one(invoice_no="INV-8801")
		key = exact_key_hash("Nimbus Consulting LLC", "INV-8801", 10000.00, "USD")
		self.assertEqual(first.exact_key_hash, key)
		clash = frappe.get_doc({
			"doctype": "AP Invoice Intake", "supplier": "Nimbus Consulting LLC",
			"invoice_no": "INV-8801", "invoice_total": 10000.00, "currency": "USD",
			"exact_key_hash": key, "workflow_state": "Draft",
		})
		with self.assertRaises(frappe.UniqueValidationError):
			clash.insert(ignore_permissions=True)


class TestEditDistance(IntegrationTestCase):
	def test_digit_one_versus_letter_o(self):
		self.assertEqual(edit_distance("INV-8801", "INV-88O1"), 1)

	def test_within_threshold_of_two(self):
		self.assertEqual(edit_distance("INV-8809", "INV-88O1"), 2)

	def test_identical_is_zero(self):
		self.assertEqual(edit_distance("INV-8801", "inv-8801"), 0)


class TestLineAmountIsDerived(IntegrationTestCase):
	"""Line amount is qty x rate, enforced server-side rather than by the grid script.

	The client script keeps the form live while a human types, but REST, a data import
	and the capture pipeline never run it - so the rule has to hold without a browser.
	"""

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("AP Invoice Intake")
		frappe.db.commit()

	def test_wrong_amount_is_recomputed_on_save(self):
		doc, _ = capture_one(invoice_no="INV-AMT-1", qty=7, rate=11)
		doc.lines[0].amount = 99999
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.lines[0].amount, 77)

	def test_missing_amount_is_filled_in(self):
		doc, _ = capture_one(invoice_no="INV-AMT-2", qty=80, rate=125)
		doc.lines[0].amount = 0
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.lines[0].amount, 10000)

	def test_amount_follows_an_edited_qty(self):
		doc, _ = capture_one(invoice_no="INV-AMT-3", qty=80, rate=125)
		doc.lines[0].qty = 40
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.lines[0].amount, 5000)
