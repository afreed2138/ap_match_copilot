// Line amount is derived, never typed. The same rule is enforced server-side in
// validate() - this file is only so the grid updates while a human is still typing.

frappe.ui.form.on("AP Invoice Intake", {
	refresh(frm) {
		set_billed_total_indicator(frm);
	},
});

frappe.ui.form.on("AP Invoice Intake Line", {
	qty(frm, cdt, cdn) {
		set_amount(frm, cdt, cdn);
	},
	rate(frm, cdt, cdn) {
		set_amount(frm, cdt, cdn);
	},
	amount(frm, cdt, cdn) {
		// Typing straight into amount back-solves the rate, so the row stays consistent.
		const row = locals[cdt][cdn];
		if (flt(row.qty) > 0 && flt(row.amount) !== flt(row.qty) * flt(row.rate)) {
			frappe.model.set_value(cdt, cdn, "rate", flt(row.amount) / flt(row.qty));
		}
	},
	lines_remove(frm) {
		set_billed_total_indicator(frm);
	},
});

function set_amount(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	frappe.model.set_value(cdt, cdn, "amount", flt(row.qty) * flt(row.rate));
	set_billed_total_indicator(frm);
}

function set_billed_total_indicator(frm) {
	// The invoice total is what the vendor printed; the lines are what they billed.
	// Surface a disagreement rather than quietly overwriting either one.
	const billed = (frm.doc.lines || []).reduce((sum, r) => sum + flt(r.amount), 0);
	const stated = flt(frm.doc.invoice_total);
	if (!frm.doc.lines || !frm.doc.lines.length) return;

	if (Math.abs(billed - stated) > 0.05) {
		frm.dashboard.clear_headline();
		frm.dashboard.set_headline(
			__("Lines total {0} but the invoice states {1} - a difference of {2}.", [
				format_currency(billed, frm.doc.currency),
				format_currency(stated, frm.doc.currency),
				format_currency(billed - stated, frm.doc.currency),
			]),
			"orange"
		);
	} else {
		frm.dashboard.clear_headline();
	}
}
