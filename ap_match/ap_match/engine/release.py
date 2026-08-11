"""The single gate into a Released state.

Every path to Released runs through assert_release_allowed. It reads only fields the
deterministic engine wrote (match_outcome, exception_type, required_level) and the
approval fields the workflow wrote. Nothing an agent produces is consulted here, so
there is no prompt, tool or instruction that can reach a release - the function simply
has no input an agent controls.
"""

import frappe
from frappe import _

MATCHED = "Matched"


class ReleaseNotPermitted(frappe.PermissionError):
	pass


def assert_release_allowed(doc, user):
	"""Raises unless this is a clean deterministic match or a correctly-levelled override."""
	if doc.match_outcome == MATCHED and not doc.exception_type:
		return "clean_match"

	if doc.match_outcome != "Exception":
		raise ReleaseNotPermitted(
			_("Invoice {0} is in match outcome {1}; only a clean match or an approved override "
			  "may release.").format(doc.name, doc.match_outcome or "unset")
		)

	level = doc.required_level
	if not level:
		raise ReleaseNotPermitted(
			_("Invoice {0} has an exception with no resolved approval level; refusing to release."
			  ).format(doc.name)
		)

	from ap_match.engine.policy import load_policy

	policy = load_policy()
	required_roles = policy.roles_for(level)
	if not required_roles:
		raise ReleaseNotPermitted(_("No roles configured for approval level {0}.").format(level))

	if policy.requires_two_approvers(level):
		_assert_two_approvers(doc, required_roles)
	else:
		_assert_one_approver(doc, required_roles)

	if doc.captured_by in (doc.first_approver, doc.second_approver):
		raise ReleaseNotPermitted(
			_("Maker-checker: {0} captured this invoice and appears among its approvers."
			  ).format(doc.captured_by)
		)
	return "approved_override"


def _assert_one_approver(doc, required_roles):
	if not doc.first_approver:
		raise ReleaseNotPermitted(
			_("Invoice {0} needs an approval at {1} before it can release.").format(
				doc.name, doc.required_level)
		)
	if not _holds_any(doc.first_approver, required_roles):
		raise ReleaseNotPermitted(
			_("{0} does not hold any of the roles required at {1}: {2}.").format(
				doc.first_approver, doc.required_level, ", ".join(required_roles))
		)


def _assert_two_approvers(doc, required_roles):
	if not (doc.first_approver and doc.second_approver):
		raise ReleaseNotPermitted(
			_("Level {0} requires two approvers. Held so far: {1}.").format(
				doc.required_level, doc.first_approver or "none")
		)
	if doc.first_approver == doc.second_approver:
		raise ReleaseNotPermitted(
			_("Level {0} requires two different people; {1} cannot satisfy both halves, even "
			  "holding both roles.").format(doc.required_level, doc.first_approver)
		)
	covered = {doc.first_approver_role, doc.second_approver_role}
	missing = [r for r in required_roles if r not in covered]
	if missing:
		raise ReleaseNotPermitted(
			_("Level {0} still needs an approval from: {1}.").format(
				doc.required_level, ", ".join(missing))
		)


def _holds_any(user, roles):
	return bool(set(frappe.get_roles(user)) & set(roles))
