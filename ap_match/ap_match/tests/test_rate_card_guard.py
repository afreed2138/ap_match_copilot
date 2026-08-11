"""The no-overlap rate-card guard, using the assignment's own _overlap_test row."""

import json
import os

import frappe
from frappe.tests import IntegrationTestCase

from ap_match.ap_match_copilot.doctype.ap_subcontractor_rate_card.ap_subcontractor_rate_card import (
	resolve_active_rate,
)


def _overlap_row():
	path = os.path.join(os.path.dirname(os.path.dirname(__file__)),
	                    "fixtures", "data", "rate_cards.json")
	row = dict(json.load(open(path))["_overlap_test"])
	row.pop("_doc", None)
	row["doctype"] = "AP Subcontractor Rate Card"
	return row


class TestRateCardGuard(IntegrationTestCase):
	def test_overlap_test_row_is_rejected(self):
		"""Inserted after the seeded rows, it must be refused with a clear error."""
		with self.assertRaises(frappe.ValidationError) as ctx:
			frappe.get_doc(_overlap_row()).insert(ignore_permissions=True)
		self.assertIn("Overlap", frappe.utils.strip_html(str(ctx.exception)))

	def test_a_superseded_overlapping_row_is_allowed(self):
		"""Superseding is how a rate changes; only Active rows may not overlap."""
		row = _overlap_row()
		row["status"] = "Superseded"
		doc = frappe.get_doc(row)
		doc.insert(ignore_permissions=True)
		self.assertTrue(doc.name)
		doc.delete(ignore_permissions=True)

	def test_exactly_one_active_rate_resolves_on_a_date(self):
		"""The fourth match leg needs a single answer, and the card beats the PO."""
		card = resolve_active_rate("Bluewave Infotech Pvt Ltd", "SVC-QA-NEAR-MID", "2026-05-26")
		self.assertIsNotNone(card)
		self.assertEqual(float(card.cost_rate), 48.00)

	def test_superseded_window_is_not_active(self):
		"""Before 1 April the old 45.00 row governed; it is Superseded now, not Active."""
		card = resolve_active_rate("Bluewave Infotech Pvt Ltd", "SVC-QA-NEAR-MID", "2026-02-15")
		self.assertIsNone(card)
