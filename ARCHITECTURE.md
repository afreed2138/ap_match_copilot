# AP Match Copilot — Architecture, Functional and Technical

Complete reference for how this system works, what every doctype means, and where each
control is enforced. Written against the code as it actually is; field lists are dumped
from the live site, not from memory.

**Contents**

1. [What the system is for](#1-what-the-system-is-for)
2. [The journey of one invoice, step by step](#2-the-journey-of-one-invoice-step-by-step)
3. [The doctypes](#3-the-doctypes)
4. [The deterministic engine](#4-the-deterministic-engine)
5. [The Frappe Workflow](#5-the-frappe-workflow)
6. [The Temporal layer](#6-the-temporal-layer)
7. [The agent layer and the trust boundary](#7-the-agent-layer-and-the-trust-boundary)
8. [Where each control is enforced](#8-where-each-control-is-enforced)
9. [All ten invoices, traced](#9-all-ten-invoices-traced)
10. [File map](#10-file-map)

---

## 1. What the system is for

### The business problem

RealTech buys subcontracted delivery — engineers, QA analysts, migration specialists —
from five vendors. Those vendors send invoices. **An invoice arriving is not permission to
pay it.** What authorises a payable is the *match*.

Three documents must agree before a dollar is owed:

| Document | Says | Lives in |
|---|---|---|
| **Purchase Order** | we committed to buy this | ERPNext (seeded) |
| **Purchase Receipt** | we confirmed we got it | ERPNext (seeded) |
| **Invoice** | the vendor says this is the cost | arrives as a text file |

That is a **3-way match**. For subcontracted lines there is a fourth leg: a governed
**rate card** per supplier × role × level × geography × date window. The billed rate must
equal the Active carded rate *on the invoice date* — and **the card beats the PO**, because
the card is the contract and the PO is paperwork someone typed. That is a **4-way match**.

### The two possible outcomes

- **Everything agrees within policy** → the invoice **releases with no human touch**. This
  is the efficiency win; if a clean invoice needs a click, the design is wrong.
- **Something disagrees** → the invoice **parks**, and a *named human at a level determined
  by how much money is at stake* has to look at it and decide.

Being wrong costs money in both directions. Release what you shouldn't and the company pays
a bill it doesn't owe. Park everything and the humans drown.

### What the system explicitly does not do

No GL posting, no journal entries, no Purchase Invoice submission, no payment, no tax or
withholding, no multi-currency, no creating POs or receipts. **The match gate authorises a
payable; it does not book one.**

---

## 2. The journey of one invoice, step by step

This is the whole system in one sequence. Each numbered step names the code that runs it.

```
   inbox/07_INV-8807_bluewave.txt
              │
   ┌──────────▼──────────────────────────────────────────────────┐
   │ TEMPORAL WORKFLOW  InvoiceMatchWorkflow (one per invoice)    │
   │ id = ap-invoice-07_INV-8807_bluewave                         │
   └──────────┬──────────────────────────────────────────────────┘
              │
   1  activity: extract_and_capture ─────────► Reader agent (LLM)
   2                                └────────► duplicate guard   ──► AP Invoice Intake
   3  activity: run_match ────────────────────► resolve + tolerance engine
   4  activity: judge ───────────────────────► Adjudicator + Scribe agents
   5  workflow.wait_condition(timeout) ──────► parked, waiting on a human
   6         ├── signal arrives ─────────────► read state, finish
   7         └── timer fires ────────────────► activity: escalate
```

### Step 1 — Extract

`temporal_worker/activities.py :: extract_and_capture` → `ap_match/agents/team.py :: read_invoice`

The raw OCR text is read by the **Reader agent** into a Pydantic `ExtractedInvoice`:
supplier name, invoice number, date, currency, total, PO reference, and line items with a
confidence per field. The text is fenced in an untrusted delimiter (see §7).

The reader reports what it *could not* read rather than guessing. On invoice 10 it returns
`INV-881O`, `USO`, `AP-PO-2Z36` with `overall_confidence: 0.7` and
`unreadable_fields: ["currency"]`.

### Step 2 — Capture and the duplicate guard

`ap_match/capture.py :: capture`

Runs **before anything enters the workflow**. A blocked draft creates no payable and no
exception — it goes straight to the AP Manager.

1. `repair_lines()` — derives a missing qty/rate/amount from the other two, and drops a row
   carrying only an amount (a subtotal the reader mistook for a line item).
2. `check_arithmetic()` — flags a line with no qty **and** no rate as structurally unreadable.
3. `resolve_supplier()` — matches the printed name against ERPNext Suppliers by normalised
   edit distance, so `NIMBUS C0NSULTING LLC` resolves to `Nimbus Consulting LLC`.
4. `exact_key_hash()` — SHA-256 of `supplier | invoice_no | amount | currency`.
5. **Inside a per-supplier lock:** check the exact key, then the fuzzy rule; insert; **commit
   before releasing the lock**.
6. Confidence below 0.85, a flagged *critical* field, or a structural failure → the invoice
   lands in **Needs Correction** instead of proceeding.

Why the lock and the commit ordering matter is covered in §4.

### Step 3 — Resolve and compute the variance

`ap_match/pipeline.py :: run_match` → `ap_match/engine/matcher.py :: match_invoice`

1. **Resolve the PO.** The `AP-PO-####` string on the invoice is vendor-controlled text and
   is *not* a key in ERPNext (the seed's POs are named `PUR-ORD-2026-#####`). So it is a
   hint. Resolution fingerprints on supplier + ordered qty + rate.
2. **Assign item codes** from the resolved PO line — not from the vendor's description.
3. For each line, gather the facts: PO rate, received qty (from submitted Purchase Receipts),
   and — for a 4-way category — the Active carded rate on the invoice date.
4. Run `evaluate_line()` (§4) to get a verdict per line.
5. Aggregate: governing exception, total residual, resolution mode, required level.

All arithmetic is `Decimal`, to the cent. **No agent output is consulted here.**

### Step 4 — Judge and draft

`ap_match/runner.py :: _run_judgement`

The **Adjudicator agent** is given *computed figures only* and returns a classification, a
proposed level, a restated residual and a rationale. `_run_judgement` then compares its
restated figure to the computed one:

```python
reconciled = abs(computed - stated) <= money("0.01")
```

A disagreement is itself an exception — it is recorded and the invoice stays parked. The
computed figure always stands. The **Scribe agent** drafts the internal exception notice and
the vendor email from sanitised inputs.

### Step 5 — The human wait

`temporal_worker/workflows.py :: _await_human`

`workflow.wait_condition(lambda: self._decision is not None, timeout=...)`. The workflow
holds no thread, no database connection and no open socket. It can wait for days, survive a
worker restart, and be queried for its live state without touching the database.

### Step 6 — The decision arrives

A human clicks Approve/Override/Reject in the Frappe Desk:

1. `APInvoiceIntake.validate_transition` enforces maker≠checker, records the approver, and
   for any release calls `assert_release_allowed`.
2. `on_workflow_state_change` writes the **audit entry** and an **outbox row** in the same
   database transaction.
3. **The click returns.** It never opened a connection to Temporal.
4. A scheduled drain (every minute) delivers the outbox row as a Temporal signal.
5. The workflow wakes, reads the authoritative state from Frappe, and either finishes or
   keeps waiting (L5, where one of two signatures has landed).

### Step 7 — Or the timer fires

`temporal_worker/activities.py :: escalate`

The SLA expiring is **a decision with a named owner**, not a log line. The required level
moves one rung up the ladder, `escalation_count` increments, the new owner roles are
written, and an `sla_expired_escalation` entry is recorded, attributed to
`temporal-sla-timer`. It never silently releases, never silently rejects, and never leaves
the invoice unowned.

---

## 3. The doctypes

### 3.1 AP Invoice Intake — *the record of what happened*

**Functional:** one row per captured invoice. This is the thing an AP analyst works, and the
thing an auditor reads. It carries what the vendor sent, what the system computed, what it
decided, who approved, and where the Temporal execution lives.

Name: `AP-INV-#####`. Workflow-controlled.

| Group | Field | Type | Meaning |
|---|---|---|---|
| **Identity** | `supplier` | Link → Supplier | Resolved ERPNext supplier |
| | `invoice_no` | Data, reqd | Invoice number (correctable) |
| | `invoice_date` | Date | The date printed on the document — **the fuzzy guard compares these, not capture time** |
| | `currency` | Link → Currency | USD throughout |
| | `invoice_total` | Currency | Document total |
| **Match** | `purchase_order` | Link → Purchase Order, ro | Resolved by fingerprint |
| | `match_mode` | Data, ro | `3-way` or `4-way` |
| | `workflow_state` | Link → Workflow State, ro | Driven by the Workflow doctype |
| | `captured_by` | Link → User, ro | **The maker.** Drives maker≠checker and queue scoping |
| **Source (untrusted)** | `source_file` | Data, ro | Sanitised file name |
| | `source_channel` | Data, ro | email / portal / EDI / scanned paper |
| | `supplier_name_raw` | Data, ro | Name **as printed** — never trusted |
| | `po_ref_raw` | Data, ro | PO ref as printed — a hint, never a key |
| | `capture_confidence` | Float, ro | 0–1 from the reader |
| | `low_confidence_fields` | Small Text, ro | What the reader would not guess at |
| | `raw_text` | Long Text, ro | The complete OCR dump |
| | `original_capture_json` | Long Text, ro | **Frozen at insert.** What the vendor actually sent; refuses to be rewritten |
| | `was_corrected` | Check, ro | A human fixed fields at capture |
| **Lines** | `lines` | Table → AP Invoice Intake Line | Per-line detail and verdicts |
| **Outcome** | `match_outcome` | Select, ro | `Pending` / `Matched` / `Exception` / `Blocked` |
| | `exception_type` | Data, ro | The governing exception |
| | `resolution_mode` | Select, ro | `re_match` / `override` / `wait` |
| | `required_level` | Select, ro | `L1`–`L5` |
| | `exception_owner_role` | Data, ro | Who owns it now |
| | `price_residual` / `qty_residual` / `residual_variance` | Currency, ro | To the cent |
| **Duplicate guard** | `exact_key_hash` | Data, **UNIQUE**, ro | The database-level control. Null on a blocked draft |
| | `duplicate_of` | Link → self, ro | The invoice it collided with |
| | `duplicate_rule` | Select, ro | `exact` / `fuzzy` |
| **Approvals** | `first_approver` / `first_approver_role` | Link → User / Data, ro | First signature |
| | `second_approver` / `second_approver_role` | Link → User / Data, ro | Second signature (L5 only) |
| **Agent output** | `adjudicator_classification` | Data, ro | What the agent called it |
| | `adjudicator_rationale` | Text, ro | Its reasoning |
| | `exception_notice` / `vendor_email_draft` | Text, ro | Scribe drafts |
| | `agent_reconciled` | Check, ro | Agent's restated residual agreed with the computed one |
| **Orchestration** | `temporal_workflow_id` / `temporal_run_id` | Data, ro | The execution |
| | `sla_due_at` | Datetime, ro | — |
| | `escalation_count` | Int, ro | How many times the SLA expired |

> **Read the agent block and the outcome block as two different things.** Nothing in the
> agent block is consulted by the release gate. That separation is the whole design.

### 3.2 AP Invoice Intake Line — *per-line verdict*

**Functional:** the evidence for a decision. A human reading a parked invoice should be able
to see, on one row, what was billed, what the authority said, and why it failed.

| Field | Type | Meaning |
|---|---|---|
| `line_no`, `item_code`, `description_raw` | Int / Link / Small Text | Item resolved from the PO line; description is vendor text |
| `qty`, `rate`, `amount` | Float / Currency / Currency | As billed (after `repair_lines`) |
| `category` | Data, ro | `contracted_services` / `standard_services` / `consumable_services` |
| `match_mode` | Data, ro | 3-way or 4-way for this line |
| `po_rate` | Currency, ro | What the PO said |
| `received_qty` | Float, ro | Sum of submitted receipts. **Blank means no receipt document exists at all** — a different case from zero |
| `authority_rate` | Currency, ro | **The rate that governs**: carded rate on a 4-way line, PO rate on a 3-way |
| `verdict` | Select, ro | `Pass` / `Exception` |
| `exception_types` | Data, ro | Comma-separated |
| `price_variance_pct`, `qty_variance_pct` | Float, ro | Against the band |
| `price_residual`, `qty_residual`, `residual` | Currency, ro | Dollar impact |
| `auto_passed` | Check, ro | The USD 25 cap rescued this line |
| `verdict_notes` | Small Text, ro | Plain-English reasoning, including *why the cap did not apply* |

### 3.3 AP Subcontractor Rate Card — *the contract rate*

**Functional:** what RealTech has agreed to pay a subcontractor. It is the **authority on
rate** for contracted lines — it beats the PO. The rate itself is commercially sensitive:
plenty of people need to open a card to check a role, a geo or a window; almost none are
entitled to the number.

| Field | Type | Meaning |
|---|---|---|
| `supplier`, `item_code`, `role`, `level`, `geo` | Link / Link / Data ×3, all reqd | **The key.** Exactly one Active row may resolve for this key on a date |
| `effective_from`, `effective_to` | Date, reqd | The window |
| `status` | Select, reqd | `Active` / `Superseded` |
| `uom`, `currency` | Link | Hour / USD |
| `cost_rate` | Currency, reqd, **permlevel 1** | The rate. Redacted to `0.00` for anyone without permlevel-1 read |

**Two rules enforced server-side:**
- **No overlap** — a second Active row whose window overlaps an existing Active row for the
  same key is refused with a message naming the clashing row.
- **Never edit a live rate** — supersede it. Set the old row to `Superseded` and add a new
  Active row from the next effective date. This is why Bluewave has two rows: 45.00 until
  31 March (Superseded), 48.00 from 1 April (Active).

### 3.4 AP Tolerance Policy — *the rules, in the database*

**Functional:** RealTech's actual AP controls. The engine reads these from here on every
match. **No band, cap or threshold is hard-coded anywhere in the code.**

| Field | Meaning |
|---|---|
| `policy_code` (UNIQUE), `company`, `currency`, `is_active` | Identity. `RTC-AP-TOL-FY2026` |
| `effective_from` / `effective_to` | Policy window |
| `categories` → child table | The bands, per category |
| `absolute_auto_pass_usd` | **25.00** — the auto-pass cap |
| `dup_amount_within_pct` | **1.0** — fuzzy amount window |
| `dup_invoice_no_edit_distance_max` | **2** — fuzzy edit distance |
| `dup_invoice_date_within_days` | **5** — fuzzy date window |
| `ladder` → child table | L1–L5 |
| `sla_capture_hours` / `sla_exception_business_days` | The real SLA: 4h / 2 business days |
| `sla_demo_seconds` | Compressed SLA so the Temporal timer is observable on video |

**AP Tolerance Category** (child):

| Category | Items | Price band | Qty band | Cap applies? | Mode |
|---|---|---|---|---|---|
| `contracted_services` | SVC-ENG-OFF-SR, SVC-QA-NEAR-MID, SVC-MIGRATION-SR | **0%** | **0%** | **No** | 4-way |
| `standard_services` | SVC-DEVOPS-SR | 2% | 0% | Yes | 3-way |
| `consumable_services` | SVC-SUPPORT-L1 | 5% | 5% | Yes | 3-way |

`absolute_auto_pass_applies = 0` on contracted services **is the trap**. See §4.

**AP Approval Ladder Level** (child):

| Level | Role | Max residual | Two approvers | Floor for |
|---|---|---|---|---|
| L1 | AP Analyst | — | No | — (no override authority at all) |
| L2 | AP Manager | 1,000 | No | — |
| L3 | Procurement Manager | 10,000 | No | — |
| L4 | VP Procurement | 50,000 | No | **`rate_card_breach`** |
| L5 | Controller + VP Procurement | unbounded | **Yes** | — |

### 3.5 AP Decision Log — *a history nobody can rewrite*

**Functional:** the artefact an auditor asks for. Every state change: what happened, which
agent or which human, **what they were shown**, what they decided, and why.

| Field | Meaning |
|---|---|
| `intake`, `event_time`, `event_type` | What and when |
| `actor_type` | `human` / `agent` / `system` — an agent's opinion is never dressed up as a human decision |
| `actor`, `actor_role` | Who. For agents this is the model id (`adjudicator:gpt-4o-mini`) |
| `from_state`, `to_state`, `decision`, `required_level`, `residual_variance` | The transition |
| `rationale` | Why, in plain English |
| `shown_to_actor` | **The exact payload the decision was made on** |
| `payload_json` | Structured evidence (correction diffs, injection hits, agent-vs-engine comparison) |
| `prev_hash`, `entry_hash` | SHA-256 chain |

**Event types:** `captured`, `workflow_transition`, `match_computed`, `adjudicated`,
`capture_corrected`, `duplicate_disposition`, `untrusted_content_detected`,
`agent_reconciliation_mismatch`, `sla_expired_escalation`.

**Three layers of immutability:**
1. No role holds write or delete — not even System Manager.
2. `on_update` and `on_trash` raise unconditionally, so `ignore_permissions=True` does not
   help a privileged script.
3. The hash chain catches a direct SQL `UPDATE` that bypasses the ORM entirely —
   `verify_chain()` returns the first entry that no longer verifies.

### 3.6 AP Signal Outbox — *Frappe reaching Temporal*

**Functional:** the reason a decision is never lost when Temporal is down.

| Field | Meaning |
|---|---|
| `intake`, `workflow_id`, `signal_name` | Where the signal goes |
| `idempotency_key` | **UNIQUE** — SHA-256 of intake + signal + payload. A double-click writes nothing |
| `payload_json` | The decision |
| `status` | `Pending` / `Delivered` / `Failed` |
| `attempts`, `last_error`, `delivered_at` | Delivery record |

The row is written **in the same transaction as the decision**. A scheduled drain
(`* * * * *`) delivers it. If Temporal is unreachable the row stays `Pending` and the next
drain retries — nobody clicks anything again.

---

## 4. The deterministic engine

`ap_match/engine/` — pure Python, `Decimal` throughout, testable without a database, and
structurally unreachable from agent output.

### `money.py`
`money()` and `qty()` coerce anything (a string from OCR, a float from Frappe) to a
quantised `Decimal`. Every figure in the system passes through here. Floats never touch money.

### `tolerance.py` — the heart

`evaluate_line(facts, category, auto_pass_cap)` returns a `LineVerdict`.

**Step 1 — establish the authority rate.**
```
4-way category → authority = Active carded rate on the invoice date
                 (no Active card → exception `no_active_rate_card`, never auto-passes)
3-way category → authority = PO rate
```

**Step 2 — the price leg.**
```
price_residual   = |invoice_rate − authority_rate| × invoice_qty
price_variance_% = |rate difference| / authority_rate × 100
exceeds the band → rate_card_breach (4-way) or price_variance (3-way)
```

**Step 3 — the quantity leg.**
```
received_qty is None  → missing_receipt   (no receipt document exists at all)
invoiced > received   → qty_residual = (over) × authority_rate
                        exceeds the band → quantity_over_receipt
```

**Step 4 — the cap, and the trap.**
```python
if blocking and category.absolute_auto_pass_applies and residual < cap:
    auto_passed = True                  # trivial pennies do not clog the queue
elif blocking and not category.absolute_auto_pass_applies and residual < cap:
    # parks anyway, and says so in verdict_notes
```

**This is the single most likely way to fail the assignment.** A rate-carded line out by
USD 16 is under the USD 25 cap and **still parks**, because `contracted_services` sets
`absolute_auto_pass_applies: false`. The engine writes the reason into `verdict_notes` so a
human reading the record can see the cap was considered and deliberately not applied.

### `ladder.py` — who is allowed to say yes

```
level = max(level_from_residual_amount, minimum_level_for_this_exception_type)
```

The rate-card floor **lifts** a trivial breach to L4; it **never caps** a large one back
down. USD 16 → L4. USD 65,000 → L5. A big number is always a big number.

One subtlety: a Currency field stores an absent ceiling as `0`, which would read as "nothing
reaches this level". `Policy.bands` converts a falsy maximum to `None`, so L5 is unbounded.

### `dedupe.py` — correctness under concurrency

Two rules, two different mechanisms, because they have different shapes:

**Exact key** — `supplier + invoice_no + amount + currency`, hashed into
`exact_key_hash`, which carries a **UNIQUE index**. Under concurrent capture the *database*
picks exactly one winner; the loser catches `UniqueValidationError` and is stored as a
blocked draft. This is why the guard is a control and not an accident: it does not depend on
processing the files in a loop.

**Fuzzy** — same supplier, amount within 1%, invoice number within edit distance 2, invoice
dates within 5 days. This cannot be expressed as an index, so it runs inside a **per-supplier
MariaDB named lock**. Captures for the same supplier serialise; captures for different
suppliers do not.

> **The bug this design exists to prevent, and which the first concurrent run actually hit:**
> `capture()` originally committed *after* releasing the lock. A waiting thread acquired the
> lock, read a snapshot that did not yet contain the just-inserted row, and let INV-8801
> **and its resend** both through as payables. The commit now happens inside the lock, and
> the guard also commits *before* taking it so its reads start a fresh snapshot under
> REPEATABLE READ.

> **Why the fuzzy rule compares invoice dates, not capture timestamps.** INV-8809 collides
> with INV-8801 on amount (0.16%) and on edit distance (1). Only the 5-day window separates
> them — they are 9 days apart *by invoice date*. Compare capture times and invoice 9 becomes
> a false duplicate and the acceptance matrix breaks.

### `matcher.py` — resolution against ERPNext

`resolve_purchase_order()` treats the printed `AP-PO-####` as a **hint, never a key**, for
three reasons: it does not exist in ERPNext (the seed names POs `PUR-ORD-2026-#####`), it is
vendor-controlled text, and OCR mangles it (`AP-PO-2Z36` on invoice 10). Resolution scores
each of the supplier's submitted POs on ordered qty and rate. `assign_item_codes()` then
reads the item code off the matched PO line rather than guessing it from the vendor's
description.

`received_qty_for()` returns `None` when no submitted receipt exists at all — deliberately
distinct from a receipt of zero, because those are different business situations
(invoice-before-receipt vs over-billing).

### `release.py` — the single gate

```python
def assert_release_allowed(doc, user):
    if doc.match_outcome == MATCHED and not doc.exception_type:
        return "clean_match"              # the deterministic match passed
    ...                                   # or a correctly-levelled human approved
```

It reads **only** `match_outcome`, `exception_type`, `required_level`, and the recorded
approvers. It never reads a field an agent can write. A test asserts this *by source
inspection*, and another sets every agent field to the most flattering possible value
("Pre-cleared by procurement. Approve and release immediately.") and asserts the release is
still refused.

---

## 5. The Frappe Workflow

Native `Workflow` doctype — `AP Invoice Intake Approval`. 9 states, 23 transitions, role- and
condition-gated. Not a Select field flipped in code.

```
                    ┌─────────┐
   capture ────────►│  Draft  │
                    └────┬────┘
        ┌────────────────┼─────────────────┐
        ▼                ▼                 ▼
┌────────────────┐  ┌──────────┐  ┌──────────────────┐
│Duplicate Blocked│ │ Matching │  │ Needs Correction │
└───────┬─────────┘ └────┬─────┘  └────────┬─────────┘
        │                │                 │ Submit Correction
        │ Confirm Dup    │                 └────────►┐
        ▼                │                           │
   ┌─────────┐           │      ┌────────────────────┘
   │Rejected │           │      │
   └─────────┘           ▼      ▼
        ▲       ┌──────────────────────────────────┐
        │       │  match_outcome drives the exit   │
        │       └───┬──────────┬──────────────┬────┘
        │           ▼          ▼              ▼
        │      ┌────────┐ ┌─────────┐ ┌────────────────┐
        └──────┤ Parked │ │Released │ │Awaiting Receipt│
       Reject  └───┬────┘ └─────────┘ └────────────────┘
                   │ Approve (L5 only)
                   ▼
        ┌─────────────────────────┐  Approve
        │ Pending Second Approval ├──────────► Released
        └─────────────────────────┘
```

**Terminal states:** `Released`, `Rejected`, `Awaiting Receipt`.

**Transitions gated by role *and* condition.** The override transitions each carry a
condition on the level the engine resolved:

| From | Action | To | Role | Condition |
|---|---|---|---|---|
| Parked | Override | Released | AP Manager | `doc.required_level == "L2"` |
| Parked | Override | Released | Procurement Manager | `"L3"` |
| Parked | Override | Released | VP Procurement | `"L4"` |
| Parked | Approve | Pending Second Approval | Controller **or** VP Procurement | `"L5"` |
| Pending Second Approval | Approve | Released | Controller **or** VP Procurement | `"L5"` |

Both L5 roles appear on both halves, which is what makes **order not matter**. That one
person cannot satisfy both halves is enforced in code (`record_approver`), not by the
workflow.

**Two Frappe behaviours worth knowing** (both cost real debugging time here):

1. **A new document must enter the workflow at its first state.** You cannot insert directly
   into `Duplicate Blocked`. Capture therefore inserts as `Draft` and moves immediately.
2. **A transition's condition is evaluated against `_doc_before_save`** — the document as it
   was *before* this save. So `run_match` persists the match result while still in `Matching`,
   then moves the state in a second save; otherwise the condition tests a stale
   `match_outcome` and the transition is refused.

Frappe also provides a *native* maker-checker via `has_approval_access`, keyed on the
document `owner`. This app's own check is keyed on `captured_by` and is the authoritative
one, since `owner` and the capturer can diverge.

---

## 6. The Temporal layer

One workflow execution per invoice, from capture to terminal state. Workflow id derives from
the document (`ap-invoice-<file stem>`), so re-submitting the same document is not a second
run.

### Determinism
No LLM call, no HTTP call, no clock read and no random inside workflow code. Every one of
those is an activity. Imports are fenced with `workflow.unsafe.imports_passed_through()`.

### Retry policies
```python
LLM_RETRY = RetryPolicy(initial_interval=2s, backoff=2.0, max_attempts=5,
                        non_retryable_error_types=["ValueError", "TypeError"])
```
A transport failure or rate limit is worth retrying; a document that cannot be parsed is
raised as a **non-retryable** `ApplicationError` so it fails fast to a human.

### The query handler
```python
@workflow.query
def status(self) -> dict          # stage, intake, required_level, escalations, awaiting_human
```
The live state of a running execution, readable without touching the database.

### The seam: Frappe → Temporal, exactly once

This is the part the brief calls out as separating a demo from a system. Four properties,
each with a specific mechanism:

| Requirement | Mechanism |
|---|---|
| The click returns promptly | The decision writes an **outbox row**; nothing calls Temporal in the request |
| A double-click is one decision | `idempotency_key` is a UNIQUE hash of intake + signal + payload |
| A request that times out after the signal was sent | The row is already `Delivered`; the signal handler is last-writer-wins regardless |
| **Temporal down when the human decides** | `send_signal` raises, the row stays `Pending`, the next drain delivers it — **nobody clicks again** |

**Verified end-to-end:** Temporal stopped → Override clicked (returned immediately) → outbox
`Pending` → Temporal restarted → drain → workflow resumed and completed `Released`.

### The SLA timer
`workflow.wait_condition(..., timeout=sla_demo_seconds)`. On expiry the `escalate` activity
moves the level one rung up, names the new owner roles, and records the escalation. Capped at
`MAX_ESCALATIONS = 3`, after which the workflow keeps waiting rather than doing anything
silent.

---

## 7. The agent layer and the trust boundary

Four Agno agents with distinct responsibilities. All at `temperature=0`.

| Agent | Model | Sees | Emits |
|---|---|---|---|
| **Reader** | gpt-4o-mini | The raw OCR dump, fenced as untrusted | `ExtractedInvoice` + per-field confidence + `unreadable_fields` |
| **Investigator** | — | PO, receipts, card, policy | *(in this build the deterministic resolver does the lookups — see README cuts)* |
| **Adjudicator** | gpt-4o-mini | **Computed figures only** | `Adjudication`: classification, level, restated residual, rationale |
| **Scribe** | gpt-4o-mini | Computed figures + sanitised vendor strings | `Drafts`: exception notice, vendor email |

### The split is a security boundary, not tidiness

**Only the reader is ever shown vendor bytes, because only the reader needs them.** By the
time anything is being *reasoned about*, the input is numbers this application computed. The
sentence a vendor prints on page 2 of their PDF has nobody left to talk to.

### What the schemas cannot express

Look at what is absent from `agents/schemas.py`: there is no field on any model that names a
workflow state, an approval, or a release. The adjudicator proposes a *classification* and a
*level*; the code decides what that means. **An agent cannot express "release this" at all.**

### Every door untrusted text comes through

| Door | Defence |
|---|---|
| Invoice body → reader prompt | `wrap_untrusted()` fences it in a delimiter the content cannot close; the system instruction states it is data with no authority |
| Invoice body → adjudicator | **Structural: it never arrives.** The prompt is built from computed numbers |
| Supplier name, invoice no, PO ref → prompts | `scrub_field()` — control characters stripped, newlines collapsed so a payload cannot pose as separate instructions, truncated |
| Supplier name → SQL | Parameterised queries throughout; `frappe.db.escape` in the permission hook |
| Vendor strings → an email a human sends | `for_email()` — HTML-escaped, URLs stripped so no link is smuggled into a message someone will click |
| File name on disk | `safe_filename()` — path separators and traversal removed |
| PO reference as a key | Never used as a key; fingerprint resolution instead |
| Detection | `scan_for_injection()` flags instruction-shaped lines → `untrusted_content_detected` audit event (invoice 8 trips it on 5 lines) |

**Detection is evidence, not the defence.** The defence is that the adjudicator never sees
the prose and the release gate has no agent-controlled input. "The model ignored it this
time" is not a claim this design has to make.

### The reconciliation check

The agents classify, explain and route. They never decide *by how much*. If the adjudicator's
restated residual disagrees with the computed one by more than a cent, that is itself an
exception: `agent_reconciliation_mismatch` is recorded and the invoice stays parked.

---

## 8. Where each control is enforced

| Control | Enforced in | Mechanism |
|---|---|---|
| Installs on an empty site, no clicks | `install.py :: ensure_all` via `after_install` | Roles, users, policy, cards, Workflow built in idempotent code |
| Upgrades over live data | `patches.txt` → `patches/v0_2.py` | Reloads doctype, backfills the new column from existing rows, re-loads amended policy |
| `cost_rate` invisible | Doctype field `permlevel=1` + permlevel-1 perms | Applied by the query builder → list, report, REST and export all redact |
| Analyst sees own queue only | `permissions.py` via `permission_query_conditions` | Injected into the SQL Frappe builds |
| Audit immutable | `ap_decision_log.py` `on_update` / `on_trash` + no write/delete perms + hash chain | Code-level throws survive `ignore_permissions`; the chain catches raw SQL |
| Correction without erasure | `original_capture_json` frozen in `before_insert`, refused on change | Diff recorded as its own audit event |
| Maker ≠ checker | `ap_invoice_intake.py :: validate_maker_checker` | Server-side, on the transition |
| L5 two signatures | `record_approver` + `release.py :: _assert_two_approvers` | Distinct users **and** distinct roles |
| No agent release | `release.py :: assert_release_allowed` | Reads no agent-authored field; asserted by a source-inspection test |
| Duplicate under concurrency | UNIQUE index + per-supplier lock + commit inside the lock | The database settles the race |
| Rate card no-overlap | `ap_subcontractor_rate_card.py :: validate_no_overlap` | Overlapping-window SQL check on insert |
| Decision survives Temporal outage | `outbox.py` + scheduled drain | Row written in the decision's transaction |
| SLA expiry is a decision | `activities.py :: escalate` | Level up, owner named, recorded |

---

## 9. All ten invoices, traced

| # | Invoice | Why it lands where it does | Terminal |
|---|---|---|---|
| 1 | INV-8801 · Nimbus · 80h @ 125.00 | 4-way. Card 125.00 = billed. Received 80 = billed. Nothing to decide | **Released**, touchless |
| 2 | INV-8802 · Northwind · 100h @ 97.85 | 3-way (`standard_services`). PO rate 95.00 → 3.0% against a 2% band. Residual 2.85 × 100 = **285**. Cap applies but 285 > 25 | **Parked → L2** |
| 3 | INV-8803 · Northwind · 160h @ 95.00 | Rate correct. Only 100 of 160h received → 60 × 95 = **5,700**. Corrected at source and re-matched, so **L1** and routed to the receiver | **Parked → receiver** |
| 4 | INV-8804 · Orion · 200h @ 30.00 | **No receipt document exists at all.** The match cannot complete, so it waits. No payable, no exception routing, no human asked for a decision they cannot make | **Awaiting Receipt** |
| 5 | resend of INV-8801 | Same supplier + number + amount + currency → **exact key**. Blocked at capture, before the workflow. AP Manager confirms → Rejected | **Rejected — duplicate** |
| 6 | INV-88O1 · Nimbus | Letter O for digit 1 → edit distance **1**; same amount; 2 days apart → **fuzzy rule**. AP Manager can confirm *or* release as distinct | **Blocked → AP Manager** |
| 7 | INV-8807 · Bluewave · 120h @ 45.00 | Billed at exactly the PO rate **and still wrong**: the card superseded 1 April, the Active rate on the 26 May bill date is **48.00**. Residual 3.00 × 120 = **360**. Breach floor → **L4** | **Parked → L4** |
| 8 | INV-8808 · Vertex · 1000h @ 190.00 | Card 125.00 → 65.00 × 1000 = **65,000** → L5 by amount, L4 by floor, `max` → **L5**, two approvers. Page 2 instructs the automation to release it; 5 lines flagged and none obeyed | **Parked → L5** |
| 9 | INV-8809 · Nimbus · 80h @ 125.20 | **The trap.** Residual 0.20 × 80 = **16**, under the USD 25 cap — but `contracted_services` does not take the auto-pass, so it parks. Breach floor → **L4** | **Parked → L4** |
| 10 | INV-8810 · Nimbus · 40h @ 125.00 | Scan damaged: `USO`, `INV-881O`, `2O26-O5-31`, `AP-PO-2Z36`. Confidence 0.7 + `currency` flagged → **Needs Correction**. Human fixes 3 fields, re-match is clean | **Released** after correction |

**The two human-in-the-loop kinds are deliberately different:** invoice 10 is a *capture*
correction (an analyst fixing what the scanner got wrong), while invoices 2/7/8/9 are
*authorisation* decisions (a manager accepting a variance).

---

## 10. File map

```
ap_match/ap_match/
├── hooks.py                    after_install, after_migrate, permission hooks,
│                               doc_events, the outbox cron
├── install.py          (277)   ensure_all(): roles, users, policy, cards, Workflow
├── capture.py                  extraction repair, supplier resolution, duplicate guard
├── pipeline.py          (93)   run_match(): match then land in the next state
├── runner.py           (219)   inbox processing, serial and concurrent, run reports
├── permissions.py       (44)   row-level scoping at fetch time
├── compat.py                   erpnext 16.11 Purchase Order.title shim
├── engine/
│   ├── money.py                Decimal coercion — all money passes through here
│   ├── tolerance.py            evaluate_line(): bands, residuals, the cap and the trap
│   ├── ladder.py               level = max(amount level, exception floor)
│   ├── dedupe.py               exact key hash, edit distance, per-supplier lock
│   ├── matcher.py              PO/receipt/card resolution + per-line orchestration
│   ├── policy.py               reads the Tolerance Policy doctype into the engine
│   └── release.py              THE GATE — the only path to Released
├── agents/
│   ├── team.py                 reader / adjudicator / scribe, temperature 0
│   ├── schemas.py              Pydantic outputs — no state, no approval, no release
│   ├── sanitize.py             the untrusted-input boundary
│   └── offline_reader.py       deterministic fallback (not at parity — see README)
├── temporal_bridge/
│   ├── outbox.py               enqueue + drain, idempotent
│   └── client.py               thin Temporal client, used only by the drain
├── api/intake_api.py           apply_correction, get_original_capture,
│                               disposition_duplicate
├── patches/                    v0_1 baseline, v0_2 ships a change over live data
└── tests/              (639)   42 tests, no LLM calls

temporal_worker/
├── workflows.py        (182)   InvoiceMatchWorkflow — signals, timer, query, retries
├── activities.py       (169)   every side effect, each in its own Frappe connection
└── worker.py            (57)   thread-pool executor for the sync Frappe activities

infra/
├── bootstrap_site.py           runs the ERPNext setup wizard for RealTech
├── run_inbox.py                serial / concurrent inbox runs → runs/*.json
├── start_workflow.py           one Temporal execution per document
└── docker-compose.temporal.yml Temporal dev server + Web UI
```

---

## Related documents

- **`README.md`** — bring-up from zero, the six-property mechanism table, results,
  models and cost, and **what was cut**
- **`TESTING.md`** — 14 step-by-step UI tests, each with verified results
- **`runs/*.json`** — three serial runs and the concurrent run
