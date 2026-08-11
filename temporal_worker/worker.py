#!/usr/bin/env python3
"""The Temporal worker.

    cd <bench> && ./env/bin/python -m temporal_worker.worker

Frappe activities are synchronous, so they run on a thread pool executor; the workflow
itself stays on the sandboxed event loop.
"""

import asyncio
import concurrent.futures
import logging
import os

from temporalio.client import Client
from temporalio.worker import Worker

from temporal_worker.activities import (
	escalate,
	extract_and_capture,
	get_state,
	judge,
	record_workflow_id,
	run_match,
	sla_seconds,
)
from temporal_worker.workflows import InvoiceMatchWorkflow

ADDRESS = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
NAMESPACE = os.environ.get("TEMPORAL_NAMESPACE", "default")
TASK_QUEUE = os.environ.get("TEMPORAL_TASK_QUEUE", "ap-match")


async def main():
	logging.basicConfig(level=logging.INFO)
	client = await Client.connect(ADDRESS, namespace=NAMESPACE)
	with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
		worker = Worker(
			client,
			task_queue=TASK_QUEUE,
			workflows=[InvoiceMatchWorkflow],
			activities=[
				extract_and_capture, run_match, judge, get_state,
				record_workflow_id, escalate, sla_seconds,
			],
			activity_executor=pool,
		)
		logging.info("ap-match worker listening on %s / %s", ADDRESS, TASK_QUEUE)
		await worker.run()


if __name__ == "__main__":
	from dotenv import load_dotenv

	load_dotenv(os.path.join(os.path.dirname(os.path.dirname(
		os.path.abspath(__file__))), ".env"))
	asyncio.run(main())
