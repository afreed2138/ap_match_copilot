#!/usr/bin/env python3
"""Kicks off one Temporal workflow per inbox document.

    cd <bench> && PYTHONPATH=<repo> ./env/bin/python <repo>/infra/start_workflow.py [files...]
"""
import asyncio, json, os, sys
from dotenv import load_dotenv

REPO = "/home/afreed/Documents/Entries/ap-match-copilot"
load_dotenv(os.path.join(REPO, ".env"))

from temporalio.client import Client
from temporal_worker.workflows import InvoiceMatchWorkflow, InvoiceParams

INBOX = os.path.join(REPO, "seed", "data", "inbox")
TASK_QUEUE = os.environ.get("TEMPORAL_TASK_QUEUE", "ap-match")


async def main(files):
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"))
    manifest = json.load(open(os.path.join(INBOX, "MANIFEST.json")))["arrival_order"]
    entries = [e for e in manifest if not files or e["file"] in files]
    handles = []
    for e in entries:
        # Workflow id derives from the document, so a re-submission is not a second run.
        wid = f"ap-invoice-{os.path.splitext(e['file'])[0]}"
        h = await client.start_workflow(
            InvoiceMatchWorkflow.run,
            InvoiceParams(path=os.path.join(INBOX, e["file"]), channel=e["channel"]),
            id=wid, task_queue=TASK_QUEUE,
        )
        handles.append((e["file"], h))
        print(f"started {wid}")
    for fn, h in handles:
        try:
            desc = await h.query(InvoiceMatchWorkflow.status)
            print(f"  {fn:32s} -> {desc}")
        except Exception as exc:
            print(f"  {fn:32s} -> query failed: {exc}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
