"""One workflow execution per invoice, capture to terminal state.

Determinism: there is no LLM call, no HTTP call, no clock read and no random in here.
Every one of those is an activity. The only time source is workflow.now / the timer
inside workflow.wait_condition, both of which Temporal replays deterministically.
"""

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
	from temporal_worker.activities import (
		CaptureInput,
		CaptureResult,
		escalate,
		extract_and_capture,
		get_state,
		judge,
		record_workflow_id,
		run_match,
		sla_seconds,
	)

TERMINAL = {"Released", "Rejected", "Awaiting Receipt"}

# The LLM call is worth retrying; a document we cannot parse is not.
LLM_RETRY = RetryPolicy(
	initial_interval=timedelta(seconds=2),
	backoff_coefficient=2.0,
	maximum_interval=timedelta(seconds=30),
	maximum_attempts=5,
	non_retryable_error_types=["ValueError", "TypeError"],
)
DB_RETRY = RetryPolicy(
	initial_interval=timedelta(seconds=1),
	maximum_attempts=10,
	non_retryable_error_types=["ValidationError"],
)

MAX_ESCALATIONS = 3


@dataclass
class InvoiceParams:
	path: str
	channel: str
	use_agents: bool = True


@workflow.defn
class InvoiceMatchWorkflow:
	def __init__(self) -> None:
		self._decision: dict | None = None
		self._stage = "starting"
		self._intake: str | None = None
		self._level: str | None = None
		self._escalations = 0

	# ---------------------------------------------------------------- signals
	@workflow.signal
	async def human_decision(self, payload: dict) -> None:
		"""Arrives from Frappe via the outbox drain. Last writer wins, delivery is at-least-once."""
		self._decision = payload

	# ---------------------------------------------------------------- queries
	@workflow.query
	def status(self) -> dict:
		"""Read the live state of a running execution without touching the database."""
		return {
			"stage": self._stage,
			"intake": self._intake,
			"required_level": self._level,
			"escalations": self._escalations,
			"awaiting_human": self._decision is None and self._stage == "awaiting_decision",
		}

	# ---------------------------------------------------------------- run
	@workflow.run
	async def run(self, params: InvoiceParams) -> dict:
		self._stage = "extracting"
		captured: CaptureResult = await workflow.execute_activity(
			extract_and_capture,
			CaptureInput(path=params.path, channel=params.channel,
			             use_agents=params.use_agents),
			start_to_close_timeout=timedelta(minutes=3),
			retry_policy=LLM_RETRY,
		)
		self._intake = captured.intake

		await workflow.execute_activity(
			record_workflow_id,
			{"intake": captured.intake, "workflow_id": workflow.info().workflow_id,
			 "run_id": workflow.info().run_id},
			start_to_close_timeout=timedelta(seconds=30), retry_policy=DB_RETRY,
		)

		# The duplicate guard ran at capture. A block waits on the AP Manager and
		# creates no payable in the meantime.
		if captured.blocked_rule:
			self._stage = "awaiting_duplicate_disposition"
			state = await self._await_human(captured.intake, allow_escalation=False)
			return {"intake": captured.intake, "terminal_state": state}

		if captured.state == "Needs Correction":
			self._stage = "awaiting_correction"
			state = await self._await_human(captured.intake, allow_escalation=False)
			if state in TERMINAL:
				return {"intake": captured.intake, "terminal_state": state}

		self._stage = "matching"
		state = await workflow.execute_activity(
			run_match, captured.intake,
			start_to_close_timeout=timedelta(minutes=2), retry_policy=DB_RETRY,
		)

		if state in TERMINAL:
			self._stage = "done"
			return {"intake": captured.intake, "terminal_state": state}

		self._stage = "judging"
		self._level = await workflow.execute_activity(
			judge, captured.intake,
			start_to_close_timeout=timedelta(minutes=3), retry_policy=LLM_RETRY,
		)

		self._stage = "awaiting_decision"
		final = await self._await_human(captured.intake, allow_escalation=True)
		self._stage = "done"
		return {"intake": captured.intake, "terminal_state": final}

	# ---------------------------------------------------------------- helpers
	async def _await_human(self, intake: str, allow_escalation: bool) -> str:
		"""Waits on a real signal with a real timer. An expired timer escalates."""
		timeout = await workflow.execute_activity(
			sla_seconds, start_to_close_timeout=timedelta(seconds=30),
			retry_policy=DB_RETRY,
		)

		while True:
			if await self._wait_with_timeout(timeout):
				state = await workflow.execute_activity(
					get_state, intake, start_to_close_timeout=timedelta(seconds=30),
					retry_policy=DB_RETRY,
				)
				self._decision = None
				if state in TERMINAL:
					return state
				if state == "Pending Second Approval":
					# L5: one signature landed, the workflow keeps waiting for the other.
					self._stage = "awaiting_second_approval"
					continue
				if state in ("Matching", "Draft"):
					# A corrected capture or a duplicate released as distinct re-enters.
					return await workflow.execute_activity(
						run_match, intake,
						start_to_close_timeout=timedelta(minutes=2), retry_policy=DB_RETRY,
					)
				continue

			if not allow_escalation or self._escalations >= MAX_ESCALATIONS:
				# Never silently release and never silently reject; keep it parked and owned.
				continue

			self._escalations += 1
			self._level = await workflow.execute_activity(
				escalate, {"intake": intake},
				start_to_close_timeout=timedelta(seconds=60), retry_policy=DB_RETRY,
			)

	async def _wait_with_timeout(self, seconds: int) -> bool:
		"""True if the signal arrived, False if the SLA timer fired first."""
		try:
			await workflow.wait_condition(
				lambda: self._decision is not None,
				timeout=timedelta(seconds=seconds),
			)
			return True
		except TimeoutError:
			return False
