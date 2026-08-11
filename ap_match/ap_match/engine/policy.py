"""Reads the Tolerance Policy out of the database into engine dataclasses.

Nothing in the engine carries a hard-coded band, cap or ladder threshold.
"""

from decimal import Decimal

import frappe

from ap_match.engine.ladder import resolve_level
from ap_match.engine.money import money
from ap_match.engine.tolerance import Category


class Policy:
	def __init__(self, doc):
		self.doc = doc
		self.code = doc.policy_code
		self.auto_pass_cap = money(doc.absolute_auto_pass_usd)
		self._by_item = {}
		self._categories = {}
		for row in doc.categories:
			cat = Category(
				category=row.category,
				price_tolerance_pct=Decimal(str(row.price_tolerance_pct or 0)),
				qty_tolerance_pct=Decimal(str(row.qty_tolerance_pct or 0)),
				absolute_auto_pass_applies=bool(row.absolute_auto_pass_applies),
				match_mode=row.match_mode,
			)
			self._categories[row.category] = cat
			for item in (row.items or "").split(","):
				item = item.strip()
				if item:
					self._by_item[item] = cat
		self._levels = {
			row.level: {
				"role": row.role,
				"residual_usd_min": row.residual_usd_min,
				"residual_usd_max": row.residual_usd_max,
				"requires_two_approvers": bool(row.requires_two_approvers),
				"minimum_level_for": [
					x.strip() for x in (row.minimum_level_for or "").split(",") if x.strip()
				],
			}
			for row in doc.ladder
		}

	def category_for_item(self, item_code):
		return self._by_item.get(item_code)

	@property
	def bands(self):
		"""Ascending [(level, upper_usd_or_None)] for level-from-amount resolution.

		A Currency field stores an absent ceiling as 0, which would otherwise read as
		"nothing reaches this level"; the top of the ladder is unbounded.
		"""
		out = []
		for level in sorted(self._levels):
			if level == "L1":
				continue
			upper = self._levels[level].get("residual_usd_max")
			out.append((level, upper if upper else None))
		return out

	@property
	def floors(self):
		"""{exception_type: minimum_level} - the rate-card floor lives here."""
		out = {}
		for level, meta in self._levels.items():
			for kind in meta["minimum_level_for"]:
				out[kind] = level
		return out

	def resolve_level(self, residual, exception_type):
		return resolve_level(residual, exception_type, self.bands, self.floors)

	def roles_for(self, level):
		raw = self._levels.get(level, {}).get("role", "")
		return [r.strip() for r in raw.split("+") if r.strip()]

	def requires_two_approvers(self, level):
		return bool(self._levels.get(level, {}).get("requires_two_approvers"))

	@property
	def dup(self):
		return {
			"amount_within_pct": Decimal(str(self.doc.dup_amount_within_pct or 0)),
			"edit_distance_max": int(self.doc.dup_invoice_no_edit_distance_max or 0),
			"date_within_days": int(self.doc.dup_invoice_date_within_days or 0),
		}


def load_policy(company=None):
	"""The single active policy. Raises rather than guessing if none is loaded."""
	filters = {"is_active": 1}
	if company:
		filters["company"] = company
	name = frappe.db.get_value("AP Tolerance Policy", filters, "name")
	if not name:
		frappe.throw("No Active AP Tolerance Policy on this site. Install/migrate loads it.")
	return Policy(frappe.get_doc("AP Tolerance Policy", name))
