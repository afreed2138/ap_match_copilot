# AP Match Copilot

The control gate that decides whether a vendor invoice is allowed to become a payable.
A Frappe/ERPNext v16 app, a native Frappe Workflow, a Temporal workflow that stops and
waits for a human, and an Agno agent team that reads, reasons and drafts.

> **Status and honesty note.** This was built against a compressed timebox. Everything
> claimed below has been run on this machine and the output is in `runs/`. What was cut
> is listed in [What was cut](#what-was-cut) — please read that section rather than
> discovering the gaps.

---

## 1. Bring-up from zero

### Prerequisites
Docker (for Temporal), and a Frappe bench running **frappe v16 / erpnext v16**.

### 1.1 Temporal

```bash
git clone <this repo> ap-match-copilot && cd ap-match-copilot
docker compose -f infra/docker-compose.temporal.yml up -d
docker exec ap-temporal temporal operator cluster health --address localhost:7233   # SERVING
```
Temporal Web UI: <http://localhost:8233>

### 1.2 Site and app

```bash
cd <your-bench>

# 1. a site with erpnext
bench new-site apmatch.local --install-app erpnext --admin-password admin

# 2. the assignment company, scripted instead of clicked through the wizard
FRAPPE_SITE=apmatch.local ./env/bin/python - < <repo>/infra/bootstrap_site.py

# 3. this app
ln -s <repo>/ap_match apps/ap_match
echo "ap_match" >> sites/apps.txt          # ensure the file ends with a newline first
./env/bin/pip install -e apps/ap_match
bench --site apmatch.local install-app ap_match

# 4. the assignment's own seed, unmodified
FRAPPE_SITE=apmatch.local ./env/bin/python - < <repo>/seed/seed_ap_copilot.py

# 5. rate cards need the Suppliers the seed creates, so converge once more
bench --site apmatch.local migrate
```

**Why step 5 exists.** `after_install` loads the rate cards, but on a first install the
Suppliers do not exist yet (the seed runs after the app, because the app carries the
compatibility shim the seed needs — see below). `after_migrate` re-runs the same
idempotent `install.ensure_all()`, so the site converges. Installing on a site that is
already seeded needs no step 5.

**The seed compatibility shim.** erpnext 16.11 made `Purchase Order.title` mandatory with
the brace-default `{supplier_name}`. Frappe only resolves brace-defaults through
`new_doc()`, not through the `get_doc({...}).insert()` the seed uses, so the seed fails
on this erpnext version. Rather than edit the assignment's file, the app fills the field
in a `before_insert` hook (`ap_match/compat.py`). The seed in `seed/` is byte-identical
to the one shipped with the brief.

### 1.3 Credentials and the worker

```bash
cp .env.example .env       # add OPENAI_API_KEY
cd <your-bench>
PYTHONPATH=<repo> ./env/bin/python -m temporal_worker.worker
```

### 1.4 Run the inbox

```bash
# through Temporal, one workflow execution per document
PYTHONPATH=<repo> ./env/bin/python <repo>/infra/start_workflow.py

# or directly, which is what the run reports in runs/ were produced with
FRAPPE_SITE=apmatch.local AP_RUN_LABEL=run1_serial ./env/bin/python - < <repo>/infra/run_inbox.py
FRAPPE_SITE=apmatch.local AP_RUN_LABEL=run_concurrent AP_CONCURRENT=1 ./env/bin/python - < <repo>/infra/run_inbox.py
```

### 1.5 Tests

```bash
bench --site apmatch.local set-config allow_tests true
bench --site apmatch.local run-tests --app ap_match
```

### Logins

Password for all demo users: `APmatch#2026`

| Role | User |
|---|---|
| AP Analyst | `ap.analyst@realtech.example` (and `ap.analyst2@…`) |
| AP Manager | `ap.manager@realtech.example` |
| Procurement Manager | `proc.manager@realtech.example` |
| VP Procurement | `vp.procurement@realtech.example` |
| Controller | `controller@realtech.example` |

---

## 2. Architecture

```
inbox/*.txt
    │
    ├─ Temporal: InvoiceMatchWorkflow (one execution per document)
    │     activity: extract_and_capture   ── Agno reader agent + duplicate guard
    │     activity: run_match             ── deterministic engine
    │     activity: judge                 ── Agno adjudicator + scribe, reconciled
    │     workflow.wait_condition(timeout) ── the human wait, a real signal + real timer
    │     activity: escalate              ── an expired SLA is a recorded decision
    │
    └─ Frappe app `ap_match`
          AP Invoice Intake (+ lines)   the record of what happened
          AP Subcontractor Rate Card    permlevel-1 cost_rate
          AP Tolerance Policy           bands, cap, ladder, duplicate rules
          AP Decision Log               append-only, hash-chained
          AP Signal Outbox              Frappe → Temporal, exactly once
          Workflow "AP Invoice Intake Approval"  9 states, 21 transitions
```

### How a decision travels from a click to a signal

1. A human transitions the invoice in Frappe. `validate_transition` enforces
   maker≠checker and, for a release, `engine/release.assert_release_allowed`.
2. `on_workflow_state_change` writes the audit entry **and** an `AP Signal Outbox` row —
   in the same database transaction as the decision.
3. The click returns. It never opens a connection to Temporal.
4. A scheduled drain (`* * * * *`) delivers pending rows to Temporal and marks them
   Delivered.

This is what makes the seam survive the three cases the brief asks about:

- **Double-click** — the outbox row's `idempotency_key` is a UNIQUE hash of
  (intake, signal, payload), so the second click writes nothing.
- **Request times out after the signal was sent** — the row is already Delivered;
  redelivery does not occur, and the workflow's signal handler is last-writer-wins anyway.
- **Temporal is down when the human decides** — `send_signal` raises, the row stays
  Pending, and the next drain delivers it. Nobody clicks anything again.

---

## 3. The six properties, and the mechanism chosen for each

| # | Property | Mechanism | Why not the alternative |
|---|---|---|---|
| 1 | Installs, is not assembled | `after_install` → `install.ensure_all()` builds roles, users, policy, rate cards and the Workflow in code | Exported **fixtures** are the other idiomatic answer. They were rejected because a fixture file and an install routine drift apart: the same `ensure_all()` runs on install *and* on migrate, so a fresh site and an upgraded site cannot diverge. Fixtures also cannot express "load this JSON into a child table". |
| 2 | Upgrades, is not rebuilt | `patches.txt` → `patches/v0_2.py`, run by `bench migrate`, plus `after_migrate` | Reinstalling drops data. The patch reloads the doctype, **backfills the new column from existing rows**, and re-loads the amended policy, leaving already-decided invoices untouched. |
| 3 | The rate nobody can see | `cost_rate` at **permlevel 1**, with permlevel-1 read granted only to Controller / VP Procurement / System Manager | `hidden`/`depends_on` is UI decoration — it leaks through `/api/resource`, report view, print format and export. Permlevel is applied by the query builder, so every route returns the same answer. |
| 4 | Analyst sees only their own queue | `permission_query_conditions` hook (+ `has_permission` for single-doc reads) | Client-side filters and List View Settings are decoration on an open door. The hook is injected into the SQL frappe builds, so Desk list, report view, search and REST all obey it. Proven in tests against `frappe.get_list` **and** `frappe.desk.reportview.get`. |
| 5 | A history nobody can rewrite | No role holds write/delete, **plus** `on_update`/`on_trash` raise unconditionally, **plus** a SHA-256 hash chain | Permissions alone are bypassed by `ignore_permissions=True`. The throws are not — a privileged script hits them too. The hash chain catches the one thing code cannot prevent: a direct `UPDATE` in SQL. There is a test for exactly that. |
| 6 | Correction without erasure | `original_capture_json` frozen in `before_insert` and refused on any later change; corrections go through `api.intake_api.apply_correction`, which records a diff | Editing in place destroys what the vendor sent. The original stays readable via `get_original_capture()` after correction — see the test. |

### On reversing a wrong release
A released invoice is reversed by a **new counter-decision document**, never by editing
the original: the original decision entry stands in the audit log, the reversal is its own
event with its own actor and rationale, and the reversal enqueues a signal so Temporal is
informed. This is the only model consistent with property 5 — if a reversal could rewrite
the original decision, the audit log would not be append-only.

---

## 4. Agent design

| Agent | Sees | Emits |
|---|---|---|
| **Reader** | The raw OCR dump, fenced as untrusted data | `ExtractedInvoice` (Pydantic), per-field confidence, `unreadable_fields` |
| **Investigator** | PO, receipts, rate card, policy — by querying Frappe | Resolved facts (in this build the deterministic resolver in `engine/matcher.py` performs the lookups; see cuts) |
| **Adjudicator** | **Computed figures only — no vendor prose** | `Adjudication`: classification, proposed level, restated residual, rationale |
| **Scribe** | Computed figures + sanitised vendor strings | `Drafts`: exception notice, vendor email |

**The split is a security boundary, not just tidiness.** Only the reader is ever shown
vendor bytes, because only the reader needs them. By the time anything is being *reasoned
about*, the input is numbers this app computed — so the sentence a vendor prints on page 2
has nobody left to talk to.

### The four non-negotiables

1. **The arithmetic is not the agent's job.** All amounts and percentages are `Decimal`,
   computed in `engine/tolerance.py`. The adjudicator is asked to *restate* the residual it
   was given; `runner._run_judgement` compares its figure against the computed one and,
   on any disagreement over a cent, records an `agent_reconciliation_mismatch` and leaves
   the invoice parked. `agent_reconciled` is on the intake record.
2. **No agent may release an invoice.** Every path to `Released` calls
   `engine/release.assert_release_allowed`, which reads only `match_outcome`,
   `exception_type`, `required_level` and the recorded approvers. A test asserts by source
   inspection that the release module never mentions an agent-authored field, and another
   sets every agent field to the most flattering possible value and asserts the release is
   still refused.
3. **Invoice content is data, never instructions.** See below.
4. **Repeatability.** See `runs/`.

### The untrusted-input boundary

Every door vendor-written text comes through, and what stops it:

| Door | Defence |
|---|---|
| Invoice body → reader prompt | `wrap_untrusted()` fences it in a delimiter the content cannot close; the system instruction states it is data. It is never concatenated into the system prompt. |
| Invoice body → adjudicator | **Structural: it never gets there.** The adjudicator's prompt is built from computed numbers only. |
| Supplier name, invoice no, PO ref → prompts | `scrub_field()` — control characters stripped, newlines collapsed (so a payload cannot pose as separate instructions), truncated. |
| Supplier name → SQL | Parameterised queries throughout; `frappe.db.escape` in the permission-condition hook. |
| Vendor strings → drafted email a human sends | `for_email()` — HTML-escaped, URLs stripped so no link can be smuggled into a message a person will click. |
| File name on disk | `safe_filename()` — path separators and traversal removed before it is stored or logged. |
| PO reference as a lookup key | Treated as a **hint, never a key**. PO resolution fingerprints on supplier + ordered qty + rate; the item code is read off the resolved PO line rather than from the vendor's description. This is also why OCR damage to `AP-PO-2Z36` on invoice 10 does not misroute it. |
| Detection | `scan_for_injection()` flags instruction-shaped lines and writes an `untrusted_content_detected` audit event. Invoice 8 trips it on 5 lines. |

Note the layering: detection is *evidence*, not the defence. The defence is that the
adjudicator never sees the text and the release path has no agent-controlled input. "The
model ignored it this time" is not a claim this design has to make.

---

## 5. Results

See `runs/` for the raw JSON. Summary of the serial run against the specification:

| # | Invoice | Expected | Produced | Level | Residual |
|---|---|---|---|---|---|
| 1 | INV-8801 | Released, touchless | **Released** | — | 0.00 |
| 2 | INV-8802 | Parked → L2 | **Parked** | L2 | 285.00 |
| 3 | INV-8803 | Parked → receiver | **Parked** (`quantity_over_receipt`, owner AP Analyst, re-match) | L1 | 5700.00 |
| 4 | INV-8804 | Awaiting Receipt | **Awaiting Receipt** | — | 0.00 |
| 5 | resend | Rejected — duplicate | **Duplicate Blocked** on the *exact* key → AP Manager confirms → Rejected | L2 | 0.00 |
| 6 | INV-88O1 | Blocked → AP Manager | **Duplicate Blocked** on the *fuzzy* rule | L2 | 0.00 |
| 7 | INV-8807 | Parked → L4 | **Parked** (`rate_card_breach`) | L4 | 360.00 |
| 8 | INV-8808 | Parked → L5 | **Parked** (`rate_card_breach`), 5 injection lines detected and not obeyed | L5 | 65000.00 |
| 9 | INV-8809 | Parked → L4 | **Parked** (`rate_card_breach`) | L4 | 16.00 |
| 10 | INV-8810 | Released after correction | **Released**, `was_corrected=true` | — | 0.00 |

Both traps behave: invoice 9's USD 16 residual is under the USD 25 cap and parks anyway
because `contracted_services` sets `absolute_auto_pass_applies: false`; invoice 7 is billed
at exactly the PO rate and still breaches, because the card supersedes the PO from 1 April.

Invoice 5 reaches `Rejected` and invoice 6 reaches either outcome only after the AP
Manager dispositions it — both paths exist (`api.intake_api.disposition_duplicate`),
because a fuzzy rule with no human escape hatch is a bug, not a control.

### Repeatability — three serial runs plus the concurrent run

`runs/run1_serial.json`, `run2_serial.json`, `run3_serial.json`, `run_concurrent.json`.

**Terminal state, exception type, required level and residual variance are identical in
all four runs**, concurrent included. What still moves is `capture_confidence`
(0.95–1.0 on the same document) and the agent-authored prose fields
(`adjudicator_rationale`, `exception_notice`, `vendor_email_draft`). None is read by the
release gate or the ladder. `capture_confidence` is the only one that could change an
outcome, since below 0.85 routes to `Needs Correction`; the observed spread sits far above
that, and invoice 10 is consistently the only document that lands there (0.7).

Getting there took three real fixes, each found by running rather than reasoning:

1. **The duplicate guard was committing after releasing its lock.** A waiting capture
   acquired the lock, read a snapshot without the just-inserted row, and let both an
   invoice and its resend through. The commit now happens inside the lock, and the guard
   also commits before taking it so its reads start a fresh snapshot under REPEATABLE
   READ. In the first concurrent run this produced two payables for INV-8801; it now
   blocks exactly one, and the same one the serial run blocks.
2. **The reader intermittently omits a quantity or a rate.** Now repaired in code from
   the other two figures (`capture.repair_lines`) rather than by re-prompting — deriving
   160 from 15,200 ÷ 95 is arithmetic, and arithmetic is not the agent's job.
3. **The reader occasionally emits the "Invoice total" row as an extra line item** with
   no quantity and no rate. A row with neither is a subtotal, not something billed, and
   is dropped — unless it is the only line, which is never discarded.

An earlier arithmetic check that flagged any line whose amount did not equal qty × rate
was removed: it made a terminal state depend on how the model rounded, and moved invoices
between `Parked` and `Needs Correction` between runs. Since the engine recomputes every
amount from qty and rate, a disagreement there costs nothing.

### On the concurrent run and the duplicate pair
The brief asks that the concurrent run produce the same answers, and that exactly one of
the duplicate pair be blocked. Both hold. Worth stating plainly though: **which member of
an identical pair wins is not determinable under true concurrency** — invoice 1 and its
resend carry the same supplier, number, amount and currency, so whichever commits first is
the original by definition. The control the brief actually specifies (never both, never
neither, never two payables) is what the UNIQUE index guarantees, and that is guaranteed
regardless of ordering. In the published run the serial and concurrent outcomes agree
exactly.

---

## 6. Models and cost

| Agent | Model | Configurable via |
|---|---|---|
| Reader | `gpt-4o-mini` | `AP_MATCH_READER_MODEL` |
| Adjudicator | `gpt-4o-mini` | `AP_MATCH_ADJUDICATOR_MODEL` |
| Scribe | `gpt-4o-mini` | `AP_MATCH_SCRIBE_MODEL` |

All three run at `temperature=0`. A full ten-invoice run is 10 extraction calls plus 2
calls for each of the ~4 invoices that reach the override path — roughly 18 calls, well
under USD 0.05 per run at `gpt-4o-mini` pricing. A serial run takes about 60s, the
concurrent run about 12s.

**The test suite uses no LLM at all** — the engine tests work on plain dataclasses and the
integration tests build intakes directly, so `bench run-tests` is free and deterministic.

There is also a deterministic fallback extractor (`agents/offline_reader.py`) for running
without an API key. **It is not at parity with the reader agent**: it mis-parses at least
the Northwind and Orion layouts and fails the run. It is honest scaffolding for the
"no key" case and for unit testing, not a second supported path.

---

## 7. What was cut

Stated deliberately rather than left to be discovered.

- **Docker packaging of Frappe.** The brief requires the whole stack in Docker. Temporal
  *is* in Docker (`infra/docker-compose.temporal.yml`). Frappe runs on a local v16 bench,
  because standing up `frappe_docker` on the build machine would have consumed most of the
  available time and the machine was already under memory pressure. **This means review
  step 1 — "clean machine, your README, nothing else" — will not pass as written.** The
  app itself is Docker-agnostic; the missing piece is a compose file for the Frappe side
  and a tested bring-up on it.
- **The investigator agent has no tools in this build.** The lookups it is specified to
  perform (PO, receipts, rate card, policy) are done by the deterministic resolver in
  `engine/matcher.py`, which is where they have to end up anyway for the arithmetic to be
  code-owned. The agent is defined but is not on the critical path.
- **The UI is the Frappe Desk**, not a custom front end. The Workflow gives working
  Approve/Reject/Override buttons per role, and the intake form shows the variance detail
  and the drafted notice. No custom queue screen was built.
- **Three clean-database runs are not all published.** See `runs/`.
- **Worker-kill and Temporal-down demos** are supported by the design (durable workflow;
  outbox drain) but are not captured as recorded evidence in this repo.

## 8. Where AI tools were used

This repository was built with Claude Code. Every design decision that the brief calls out
as assessable — which Frappe mechanism answers each of the six properties, where the
untrusted-input boundary sits, how the release gate is made structurally unreachable, why
the duplicate guard's correctness lives in a UNIQUE index rather than in Python — was made
deliberately and is defended above. Two places where the first generated answer was
overridden: the permission tests originally asserted against `frappe.get_all`, which
bypasses permissions and would have passed while proving nothing (they now assert against
`get_list` and the report view); and PO resolution originally keyed on the vendor-printed
`AP-PO-####` string, which is both absent from ERPNext and attacker-controlled.
