"""Approval-ladder resolution.

The whole rule: level = max(level from residual amount, minimum level for the exception type).
The rate-card floor lifts a trivial breach to L4; it never caps a large one back down.
"""

from decimal import Decimal

from ap_match.engine.money import money

LEVEL_ORDER = ["L1", "L2", "L3", "L4", "L5"]


def _rank(level: str) -> int:
	try:
		return LEVEL_ORDER.index(level)
	except ValueError:
		raise ValueError(f"unknown approval level: {level!r}")


def level_from_amount(residual, bands) -> str:
	"""bands: ordered [(level, max_usd_or_None)] ascending, read from the Tolerance Policy."""
	amount = abs(money(residual))
	for level, upper in bands:
		if upper is None or amount <= money(upper):
			return level
	return bands[-1][0]


def resolve_level(residual, exception_type: str, bands, floors: dict) -> str:
	"""floors: {exception_type: minimum_level}, e.g. {"rate_card_breach": "L4"}."""
	by_amount = level_from_amount(residual, bands)
	floor = floors.get(exception_type)
	if not floor:
		return by_amount
	return by_amount if _rank(by_amount) >= _rank(floor) else floor


def requires_two_approvers(level: str, policy_levels: dict) -> bool:
	return bool(policy_levels.get(level, {}).get("requires_two_approvers"))


def roles_for_level(level: str, policy_levels: dict) -> list:
	"""L5 carries two roles; every other level carries one."""
	raw = policy_levels.get(level, {}).get("role", "")
	return [r.strip() for r in raw.split("+") if r.strip()]
