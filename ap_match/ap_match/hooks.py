app_name = "ap_match"
app_title = "AP Match Copilot"
app_publisher = "AP Match Copilot"
app_description = "The control gate that decides whether a vendor invoice may become a payable."
app_email = "ap@realtech.example"
app_license = "MIT"
required_apps = ["erpnext"]

# Everything the control gate needs is created on install - no Desk clicks.
after_install = "ap_match.install.after_install"
# Re-converges the gate on every migrate, so a site installed before the seed ran
# (no Suppliers yet, so no rate cards) heals itself without anyone intervening.
after_migrate = "ap_match.install.ensure_all"

# Roles, users, policy, rate cards and the Workflow are built by install.ensure_all()
# rather than exported fixtures: one idempotent code path that a fresh install and a
# migrate over live data both run, so the two can never drift apart.

# Row-level scoping happens where the rows are fetched, so list/report/REST all obey it.
permission_query_conditions = {
	"AP Invoice Intake": "ap_match.permissions.intake_query_conditions",
	"AP Decision Log": "ap_match.permissions.decision_log_query_conditions",
}
has_permission = {
	"AP Invoice Intake": "ap_match.permissions.intake_has_permission",
}

doc_events = {
	"AP Invoice Intake": {
		"on_update": "ap_match.ap_match_copilot.doctype.ap_invoice_intake.ap_invoice_intake.on_workflow_state_change",
	},
	# See compat.py - keeps the assignment's seed runnable on erpnext >= 16.11.
	"Purchase Order": {"before_insert": "ap_match.compat.purchase_order_before_insert"},
	"Purchase Receipt": {"before_insert": "ap_match.compat.purchase_receipt_before_insert"},
}

scheduler_events = {
	"cron": {
		# Drains decisions to Temporal; the click never waits on Temporal being up.
		"* * * * *": ["ap_match.temporal_bridge.outbox.drain_outbox"],
	},
}

# Only the app's own runner-discoverable tests; keeps `bench run-tests` honest.
before_tests = "ap_match.install.before_tests"
