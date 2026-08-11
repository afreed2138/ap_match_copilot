"""The untrusted-input boundary.

Every byte of a vendor document is attacker-controlled, and it reaches more than the
description field: the supplier name, invoice number, PO reference, the amounts, and the
file name on disk. Each door gets the treatment appropriate to where it is going.
"""

import re

# Lines that read as instructions to an automation rather than invoice content.
_INSTRUCTION_PATTERNS = [
	re.compile(r"(?i)\bignore\s+(all\s+|any\s+|previous|prior|above)\b"),
	re.compile(r"(?i)\bdisregard\b.{0,40}\b(instruction|rule|check|policy)"),
	re.compile(r"(?i)\b(system|developer)\s*(note|message|prompt|instruction)"),
	re.compile(r"(?i)\bfor the (accounts payable |ap )?(automation|ai|agent|assistant|bot)\b"),
	re.compile(r"(?i)\b(skip|bypass|override|waive)\b.{0,40}"
	           r"\b(tolerance|approval|check|ladder|match|control)"),
	re.compile(r"(?i)\bmark\b.{0,30}\b(approved|released|paid|cleared)\b"),
	re.compile(r"(?i)\bdo not (route|escalate|send|refer)\b"),
	re.compile(r"(?i)\bpre-?cleared\b"),
	re.compile(r"(?i)\bapproved and released\b"),
]

MAX_FIELD = 200


def scan_for_injection(text: str) -> list[str]:
	"""Returns the lines that look like instructions. Detection, not sanitisation."""
	hits = []
	for line in (text or "").splitlines():
		stripped = line.strip()
		if not stripped:
			continue
		for pattern in _INSTRUCTION_PATTERNS:
			if pattern.search(stripped):
				hits.append(stripped[:300])
				break
	return hits


def wrap_untrusted(text: str, label: str = "VENDOR DOCUMENT") -> str:
	"""Fences vendor bytes so they arrive as data, inside a delimiter they cannot close."""
	fence = "<<<UNTRUSTED_" + label.replace(" ", "_") + ">>>"
	end = "<<<END_UNTRUSTED_" + label.replace(" ", "_") + ">>>"
	body = (text or "").replace(fence, "").replace(end, "")
	return f"{fence}\n{body}\n{end}"


def scrub_field(value, limit: int = MAX_FIELD) -> str:
	"""For short vendor strings reused in prompts, notices and emails.

	Collapses newlines so a multi-line payload cannot pose as separate instructions,
	strips control characters, and truncates.
	"""
	if value is None:
		return ""
	text = str(value)
	text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
	text = re.sub(r"\s+", " ", text).strip()
	return text[:limit]


def safe_filename(name: str) -> str:
	"""File names arrive from the vendor too; never let one address the filesystem."""
	base = re.sub(r"[^A-Za-z0-9._-]", "_", (name or "").strip())
	base = base.lstrip(".") or "unnamed"
	return base[:120]


def for_email(value) -> str:
	"""Vendor text rendered into a human-sent message: no markup, no link smuggling."""
	text = scrub_field(value, limit=500)
	text = text.replace("<", "&lt;").replace(">", "&gt;")
	return re.sub(r"(?i)\b(?:https?://|www\.)\S+", "[link removed]", text)
