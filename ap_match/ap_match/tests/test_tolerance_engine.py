"""The tolerance engine, including the trap: the auto-pass cap must not rescue a carded line."""

from decimal import Decimal

from frappe.tests import UnitTestCase

from ap_match.engine.tolerance import (
	MISSING_RECEIPT,
	PRICE_VARIANCE,
	QUANTITY_OVER_RECEIPT,
	RATE_CARD_BREACH,
	Category,
	LineFacts,
	evaluate_line,
)

CAP = Decimal("25.00")

CONTRACTED = Category("contracted_services", Decimal("0"), Decimal("0"), False, "4-way")
STANDARD = Category("standard_services", Decimal("2"), Decimal("0"), True, "3-way")
CONSUMABLE = Category("consumable_services", Decimal("5"), Decimal("5"), True, "3-way")


class TestToleranceEngine(UnitTestCase):
	def test_clean_four_way_passes_touchless(self):
		"""Invoice 1: PO, receipt, invoice and card all agree."""
		v = evaluate_line(LineFacts("SVC-ENG-OFF-SR", Decimal("80"), Decimal("125.00"),
		                            Decimal("10000.00"), po_rate=Decimal("125.00"),
		                            received_qty=Decimal("80"),
		                            carded_rate=Decimal("125.00")), CONTRACTED, CAP)
		self.assertTrue(v.passed)
		self.assertEqual(v.exceptions, [])
		self.assertEqual(v.residual, Decimal("0.00"))

	def test_price_variance_over_band_parks_with_exact_residual(self):
		"""Invoice 2: 97.85 against a PO rate of 95.00 is 3% on a 2% band; residual 285."""
		v = evaluate_line(LineFacts("SVC-DEVOPS-SR", Decimal("100"), Decimal("97.85"),
		                            Decimal("9785.00"), po_rate=Decimal("95.00"),
		                            received_qty=Decimal("100")), STANDARD, CAP)
		self.assertFalse(v.passed)
		self.assertIn(PRICE_VARIANCE, v.exceptions)
		self.assertEqual(v.residual, Decimal("285.00"))
		self.assertEqual(v.price_variance_pct, Decimal("3.0000"))
		self.assertFalse(v.auto_passed)

	def test_quantity_over_receipt_parks(self):
		"""Invoice 3: rate is right, but only 100 of 160 hours were received."""
		v = evaluate_line(LineFacts("SVC-DEVOPS-SR", Decimal("160"), Decimal("95.00"),
		                            Decimal("15200.00"), po_rate=Decimal("95.00"),
		                            received_qty=Decimal("100")), STANDARD, CAP)
		self.assertFalse(v.passed)
		self.assertIn(QUANTITY_OVER_RECEIPT, v.exceptions)
		self.assertEqual(v.qty_residual, Decimal("5700.00"))

	def test_no_receipt_at_all_is_not_a_quantity_exception(self):
		"""Invoice 4: a bill cannot match against a receipt that does not exist."""
		v = evaluate_line(LineFacts("SVC-SUPPORT-L1", Decimal("200"), Decimal("30.00"),
		                            Decimal("6000.00"), po_rate=Decimal("30.00"),
		                            received_qty=None), CONSUMABLE, CAP)
		self.assertIn(MISSING_RECEIPT, v.exceptions)
		self.assertNotIn(QUANTITY_OVER_RECEIPT, v.exceptions)

	def test_cap_rescues_a_trivial_variance_where_the_category_allows_it(self):
		"""The cap exists so trivial pennies do not clog the queue."""
		v = evaluate_line(LineFacts("SVC-DEVOPS-SR", Decimal("10"), Decimal("96.90"),
		                            Decimal("969.00"), po_rate=Decimal("95.00"),
		                            received_qty=Decimal("10")), STANDARD, CAP)
		self.assertTrue(v.auto_passed)
		self.assertTrue(v.passed)
		self.assertLess(v.residual, CAP)

	def test_cap_does_not_rescue_a_carded_line(self):
		"""Invoice 9, the trap. Residual USD 16 is under the cap and still parks."""
		v = evaluate_line(LineFacts("SVC-ENG-OFF-SR", Decimal("80"), Decimal("125.20"),
		                            Decimal("10016.00"), po_rate=Decimal("125.00"),
		                            received_qty=Decimal("80"),
		                            carded_rate=Decimal("125.00")), CONTRACTED, CAP)
		self.assertEqual(v.residual, Decimal("16.00"))
		self.assertLess(v.residual, CAP, "precondition: the residual is under the cap")
		self.assertFalse(v.auto_passed, "the cap must not apply to a 0%-tolerance carded line")
		self.assertFalse(v.passed)
		self.assertIn(RATE_CARD_BREACH, v.exceptions)

	def test_card_beats_the_po_even_when_billed_at_the_po_rate(self):
		"""Invoice 7: billed at exactly the PO rate of 45.00, carded rate is 48.00."""
		v = evaluate_line(LineFacts("SVC-QA-NEAR-MID", Decimal("120"), Decimal("45.00"),
		                            Decimal("5400.00"), po_rate=Decimal("45.00"),
		                            received_qty=Decimal("120"),
		                            carded_rate=Decimal("48.00")), CONTRACTED, CAP)
		self.assertFalse(v.passed)
		self.assertIn(RATE_CARD_BREACH, v.exceptions)
		self.assertEqual(v.authority_rate, Decimal("48.00"))
		self.assertEqual(v.residual, Decimal("360.00"))

	def test_contracted_line_with_no_active_card_never_auto_passes(self):
		v = evaluate_line(LineFacts("SVC-ENG-OFF-SR", Decimal("1"), Decimal("125.00"),
		                            Decimal("125.00"), po_rate=Decimal("125.00"),
		                            received_qty=Decimal("1"), carded_rate=None),
		                  CONTRACTED, CAP)
		self.assertFalse(v.passed)
		self.assertFalse(v.auto_passed)
