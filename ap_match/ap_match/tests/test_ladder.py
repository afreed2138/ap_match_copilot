"""Ladder resolution, including the rate-card floor that lifts but never caps."""

from frappe.tests import IntegrationTestCase, UnitTestCase

from ap_match.engine.ladder import level_from_amount, resolve_level

BANDS = [("L2", 1000), ("L3", 10000), ("L4", 50000), ("L5", None)]
FLOORS = {"rate_card_breach": "L4"}


class TestLadderResolution(UnitTestCase):
	def test_level_from_amount_bands(self):
		self.assertEqual(level_from_amount(285, BANDS), "L2")
		self.assertEqual(level_from_amount(1000, BANDS), "L2")
		self.assertEqual(level_from_amount(5700, BANDS), "L3")
		self.assertEqual(level_from_amount(25000, BANDS), "L4")
		self.assertEqual(level_from_amount(65000, BANDS), "L5")

	def test_floor_lifts_a_trivial_breach(self):
		"""Invoice 9: amount says L2, the rate-card floor says L4."""
		self.assertEqual(resolve_level(16, "rate_card_breach", BANDS, FLOORS), "L4")

	def test_floor_lifts_a_moderate_breach(self):
		"""Invoice 7: residual 360 is L2 by amount, L4 by floor."""
		self.assertEqual(resolve_level(360, "rate_card_breach", BANDS, FLOORS), "L4")

	def test_floor_never_caps_a_large_breach_back_down(self):
		"""Invoice 8: a big number is always a big number."""
		self.assertEqual(resolve_level(65000, "rate_card_breach", BANDS, FLOORS), "L5")

	def test_price_variance_has_no_floor(self):
		"""Invoice 2: residual 285 with no floor resolves to L2."""
		self.assertEqual(resolve_level(285, "price_variance", BANDS, FLOORS), "L2")


class TestLadderFromPolicyDoctype(IntegrationTestCase):
	"""The engine must read the ladder from the database, not a constant."""

	def test_policy_drives_resolution(self):
		from ap_match.engine.policy import load_policy

		policy = load_policy()
		self.assertEqual(policy.floors.get("rate_card_breach"), "L4")
		self.assertEqual(policy.resolve_level(16, "rate_card_breach"), "L4")
		self.assertEqual(policy.resolve_level(65000, "rate_card_breach"), "L5")
		self.assertEqual(policy.resolve_level(285, "price_variance"), "L2")
		self.assertTrue(policy.requires_two_approvers("L5"))
		self.assertEqual(policy.roles_for("L5"), ["Controller", "VP Procurement"])
		self.assertEqual(float(policy.auto_pass_cap), 25.0)
