"""Deterministic answer for 'What are the payment terms?' with citations.

Rules:
- Only the current row of each document is read (the `documents` table holds only
  the latest revision). If that row is withdrawn or not visible to the reader, the
  document contributes nothing. There is no fallback to older revisions because they
  are never queried.
- A line supports a term only if the whole line is exactly
  'Payment terms: net N days.' with N a positive integer written without leading zeros.
- All supporting lines agree   -> answered (net_days + citations)
  No supporting line           -> insufficient_evidence
  Supporting lines disagree    -> conflicting_evidence (citations, net_days = null)
- An absent supplier and a supplier with only restricted evidence return the
  same status and response shape, so a reader cannot detect hidden documents.
"""
from __future__ import annotations

import re

from app.auth import Principal
from app.validation import Question

TERM_LINE = re.compile(r"Payment terms: net ([1-9][0-9]*) days\.")
LINE_SPLIT = re.compile(r"\r\n|\n|\r")


def supporting_lines(excerpt: str) -> list[tuple[str, int]]:
    found = []
    for line in LINE_SPLIT.split(excerpt):
        match = TERM_LINE.fullmatch(line)
        if match:
            found.append((line, int(match.group(1))))
    return found


def answer(conn, principal: Principal, q: Question) -> dict:
    rows = conn.execute(
        """SELECT document_id, revision, excerpt
             FROM documents
            WHERE company_id = %s
              AND state = 'active'
              AND supplier_key = %s
              AND visibility = ANY(%s)
            ORDER BY document_id""",
        (principal.company_id, q.supplier_key, principal.visible_levels()),
    ).fetchall()

    citations, values = [], set()
    for document_id, revision, excerpt in rows:
        for line, days in supporting_lines(excerpt):
            citations.append({"document_id": document_id, "revision": revision, "line": line})
            values.add(days)

    if not values:
        return {"status": "insufficient_evidence", "net_days": None, "citations": []}
    if len(values) == 1:
        return {"status": "answered", "net_days": values.pop(), "citations": citations}
    return {"status": "conflicting_evidence", "net_days": None, "citations": citations}
