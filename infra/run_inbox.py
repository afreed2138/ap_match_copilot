#!/usr/bin/env python3
"""Processes seed/data/inbox through the pipeline and writes a run report.

    cd <bench> && FRAPPE_SITE=apmatch.local ./env/bin/python - < infra/run_inbox.py
Env: AP_RUN_LABEL, AP_CONCURRENT=1, AP_USE_AGENTS=0
"""

import json
import os
import sys

import frappe

REPO = "/home/afreed/Documents/Entries/ap-match-copilot"


def main():
    from ap_match.runner import process_inbox

    label = os.environ.get("AP_RUN_LABEL", "run")
    concurrent = os.environ.get("AP_CONCURRENT") == "1"
    use_agents = os.environ.get("AP_USE_AGENTS", "1") == "1"

    result = process_inbox(
        os.path.join(REPO, "seed", "data", "inbox"),
        use_agents=use_agents,
        concurrent=concurrent,
        corrections_file=os.path.join(REPO, "seed", "human_corrections.json"),
    )
    out = os.path.join(REPO, "runs", f"{label}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as fh:
        json.dump(result, fh, indent=1)

    print(f"\n=== {label} ({result['mode']}, {result['seconds']}s) ===")
    hdr = f"{'file':32s} {'inv':10s} {'outcome':10s} {'exception':22s} {'lvl':4s} {'residual':>10s}  state"
    print(hdr); print("-" * len(hdr))
    for r in result["rows"]:
        print(f"{r['source_file']:32s} {(r['invoice_no'] or '')[:10]:10s} "
              f"{(r['match_outcome'] or ''):10s} {(r['exception_type'] or ''):22s} "
              f"{(r['required_level'] or ''):4s} {r['residual_variance']:10.2f}  "
              f"{r['terminal_state']}")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(os.path.join(REPO, ".env"))
    sites_path = os.path.abspath("sites" if os.path.isdir("sites") else ".")
    site = os.environ.get("FRAPPE_SITE")
    os.chdir(sites_path)
    frappe.init(site=site, sites_path=sites_path)
    frappe.connect()
    frappe.set_user("Administrator")
    try:
        main()
    except Exception:
        import traceback; traceback.print_exc(); frappe.db.rollback(); sys.exit(1)
    finally:
        frappe.destroy()
