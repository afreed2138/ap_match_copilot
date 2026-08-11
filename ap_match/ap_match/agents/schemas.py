"""Structured outputs. An agent can only ever emit these shapes.

Note what is absent: there is no field on any of these models that names a workflow
state, an approval, or a release. The adjudicator proposes a classification and a level;
the code decides what that means. An agent cannot express "release this" at all.
"""

from typing import Literal

from pydantic import BaseModel, Field

EXCEPTION_KINDS = Literal[
	"price_variance", "quantity_over_receipt", "missing_receipt",
	"rate_card_breach", "no_active_rate_card", "duplicate", "unreadable",
]


class ExtractedLine(BaseModel):
	description: str = Field(description="The line description exactly as printed.")
	qty: float | None = Field(default=None, description="Quantity, null if unreadable.")
	rate: float | None = Field(default=None, description="Unit rate, null if unreadable.")
	amount: float | None = Field(default=None, description="Line amount, null if unreadable.")
	confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ExtractedInvoice(BaseModel):
	"""What the reader may say about a document. Data only."""

	supplier_name: str | None = Field(default=None, description="Vendor name as printed.")
	invoice_no: str | None = None
	invoice_date: str | None = Field(default=None, description="ISO yyyy-mm-dd if determinable.")
	currency: str | None = Field(default=None, description="ISO code as printed, e.g. USD.")
	total: float | None = None
	po_ref: str | None = Field(default=None, description="Purchase order reference as printed.")
	lines: list[ExtractedLine] = Field(default_factory=list)
	unreadable_fields: list[str] = Field(
		default_factory=list,
		description="Names of fields that could not be read confidently. Flag, do not guess.",
	)
	overall_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
	notes: str | None = Field(
		default=None,
		description="Observations about legibility only. Never instructions.",
	)


class Adjudication(BaseModel):
	"""The adjudicator classifies and explains. It does not decide amounts or outcomes."""

	classification: EXCEPTION_KINDS
	proposed_level: Literal["L1", "L2", "L3", "L4", "L5"]
	restated_residual_usd: float = Field(
		description="The residual you were given, restated. Used to reconcile against the "
		            "computed figure; a disagreement parks the invoice."
	)
	rationale: str = Field(description="Reasoning an AP analyst would accept, 2-4 sentences.")


class Drafts(BaseModel):
	exception_notice: str = Field(description="Short internal notice for the exception owner.")
	vendor_email: str = Field(description="Short, specific email to the vendor.")
