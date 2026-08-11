"""Thin Temporal client used only by the outbox drain, never by a web request."""

import asyncio
import os

TEMPORAL_ADDRESS = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
TEMPORAL_NAMESPACE = os.environ.get("TEMPORAL_NAMESPACE", "default")
TASK_QUEUE = os.environ.get("TEMPORAL_TASK_QUEUE", "ap-match")


async def _send(workflow_id, signal_name, payload):
	from temporalio.client import Client

	client = await Client.connect(TEMPORAL_ADDRESS, namespace=TEMPORAL_NAMESPACE)
	handle = client.get_workflow_handle(workflow_id)
	await handle.signal(signal_name, payload)


def send_signal(workflow_id, signal_name, payload):
	"""Raises if Temporal is unreachable; the caller leaves the row Pending."""
	asyncio.run(_send(workflow_id, signal_name, payload))


async def _start(workflow_id, payload):
	from temporalio.client import Client

	from temporal_worker.workflows import InvoiceMatchWorkflow

	client = await Client.connect(TEMPORAL_ADDRESS, namespace=TEMPORAL_NAMESPACE)
	return await client.start_workflow(
		InvoiceMatchWorkflow.run, payload, id=workflow_id, task_queue=TASK_QUEUE,
	)


def start_workflow(workflow_id, payload):
	return asyncio.run(_start(workflow_id, payload))
