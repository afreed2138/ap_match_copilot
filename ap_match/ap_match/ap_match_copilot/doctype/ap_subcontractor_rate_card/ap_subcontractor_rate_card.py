import frappe
from frappe import _
from frappe.model.document import Document

KEY_FIELDS = ("supplier", "item_code", "role", "level", "geo")


class APSubcontractorRateCard(Document):
	def validate(self):
		self.validate_window()
		self.validate_no_overlap()

	def validate_window(self):
		if self.effective_to and self.effective_from and self.effective_to < self.effective_from:
			frappe.throw(_("Effective To cannot be before Effective From."))

	def validate_no_overlap(self):
		"""Exactly one Active row may resolve for a key on any given date."""
		if self.status != "Active":
			return

		key = {f: self.get(f) for f in KEY_FIELDS}
		clash = frappe.db.sql(
			"""
			select name, effective_from, effective_to
			from `tabAP Subcontractor Rate Card`
			where status = 'Active'
			  and supplier = %(supplier)s and item_code = %(item_code)s
			  and role = %(role)s and `level` = %(level)s and geo = %(geo)s
			  and name != %(name)s
			  and effective_from <= %(effective_to)s
			  and effective_to   >= %(effective_from)s
			limit 1
			""",
			{**key, "name": self.name or "", "effective_from": self.effective_from,
			 "effective_to": self.effective_to},
			as_dict=True,
		)
		if clash:
			other = clash[0]
			frappe.throw(
				_(
					"Overlapping Active rate card. {0} / {1} / {2} / {3} / {4} already has an "
					"Active row {5} covering {6} to {7}, which overlaps {8} to {9}. "
					"Supersede the existing row instead of adding a second Active one."
				).format(
					self.supplier, self.item_code, self.role, self.level, self.geo,
					other.name, other.effective_from, other.effective_to,
					self.effective_from, self.effective_to,
				),
				title=_("Rate card overlap"),
			)


def resolve_active_rate(supplier, item_code, on_date, role=None, level=None, geo=None):
	"""The fourth match leg. Returns the single Active carded rate, or None."""
	filters = {
		"supplier": supplier,
		"item_code": item_code,
		"status": "Active",
		"effective_from": ("<=", on_date),
		"effective_to": (">=", on_date),
	}
	for field, value in (("role", role), ("level", level), ("geo", geo)):
		if value:
			filters[field] = value

	rows = frappe.get_all(
		"AP Subcontractor Rate Card", filters=filters,
		fields=["name", "cost_rate", "currency", "uom"], ignore_permissions=True,
	)
	if not rows:
		return None
	if len(rows) > 1:
		# The insert guard should make this unreachable; treat it as a control failure.
		frappe.throw(
			_("{0} Active rate cards resolve for {1} / {2} on {3}. The no-overlap guard has been "
			  "bypassed; refusing to pick one.").format(len(rows), supplier, item_code, on_date)
		)
	return rows[0]
