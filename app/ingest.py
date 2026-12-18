"""Event ingestion: one atomic transaction per event.

Decision order (all inside a single transaction):
  1. Record the event under (company_id, event_id).
     - Key already exists with the same canonical payload  -> 'retry' (nothing reapplied)
     - Key already exists with a different payload          -> 409 event_id_conflict
  2. Record (company_id, document_id, revision) with a hash of the business fields.
     - Already exists with the same business hash  -> 'duplicate_revision'
     - Already exists with a different hash        -> 409 revision_conflict
       (this applies even when the revision is stale)
  3. A first-seen revision is written to `documents` only if it is higher than the
     current revision (applied). Otherwise it is recorded as 'stale'.

Concurrency: there are no read-then-write gaps. Steps 1 and 2 use
INSERT ... ON CONFLICT DO NOTHING against unique keys, so a concurrent inserter of the
same key waits for the other transaction to finish and then sees its committed row.
Step 3 is a single upsert whose `WHERE documents.revision < EXCLUDED.revision` is
re-checked against the latest row version under READ COMMITTED, so the highest
revision always wins. On any error the whole transaction rolls back, so the caller can
retry the same event safely.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.auth import Principal
from app.validation import Event, supplier_key


class Conflict(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason, self.detail = reason, detail


@dataclass(frozen=True)
class IngestResult:
    status: str                       # applied | stale | retry | duplicate_revision
    original_status: str | None = None


# Test hook: lets a test inject a failure mid-transaction to prove atomicity.
fault_hook: Callable[[str], None] | None = None


def _fault(point: str) -> None:
    if fault_hook is not None:
        fault_hook(point)


def ingest_event(conn, principal: Principal, ev: Event) -> IngestResult:
    company = principal.company_id
    with conn.transaction():
        inserted = conn.execute(
            """INSERT INTO events (company_id, event_id, document_id, revision, operation,
                                   supplier, visibility, excerpt, payload_sha256, received_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (company_id, event_id) DO NOTHING
               RETURNING event_id""",
            (company, ev.event_id, ev.document_id, ev.revision, ev.operation,
             ev.supplier, ev.visibility, ev.excerpt, ev.payload_sha256, principal.identity),
        ).fetchone()

        if inserted is None:
            existing_hash, outcome = conn.execute(
                "SELECT payload_sha256, outcome FROM events WHERE company_id = %s AND event_id = %s",
                (company, ev.event_id),
            ).fetchone()
            if bytes(existing_hash) == ev.payload_sha256:
                return IngestResult("retry", original_status=outcome)
            raise Conflict("event_id_conflict",
                           "event_id was already used with different contents")

        _fault("after_event_insert")

        new_revision = conn.execute(
            """INSERT INTO document_revisions
                   (company_id, document_id, revision, business_sha256, first_event_id)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (company_id, document_id, revision) DO NOTHING
               RETURNING revision""",
            (company, ev.document_id, ev.revision, ev.business_sha256, ev.event_id),
        ).fetchone()

        if new_revision is None:
            (existing_business,) = conn.execute(
                """SELECT business_sha256 FROM document_revisions
                   WHERE company_id = %s AND document_id = %s AND revision = %s""",
                (company, ev.document_id, ev.revision),
            ).fetchone()
            if bytes(existing_business) != ev.business_sha256:
                # Raising inside the transaction block rolls back the event insert too.
                raise Conflict("revision_conflict",
                               "this document revision was already received with different contents")
            outcome = "duplicate_revision"
        else:
            _fault("before_document_upsert")
            active = ev.operation == "upsert"
            changed = conn.execute(
                """INSERT INTO documents AS d
                       (company_id, document_id, revision, state, supplier, supplier_key,
                        visibility, excerpt, source_event_id, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                   ON CONFLICT (company_id, document_id) DO UPDATE SET
                       revision = EXCLUDED.revision, state = EXCLUDED.state,
                       supplier = EXCLUDED.supplier, supplier_key = EXCLUDED.supplier_key,
                       visibility = EXCLUDED.visibility, excerpt = EXCLUDED.excerpt,
                       source_event_id = EXCLUDED.source_event_id, updated_at = now()
                   WHERE d.revision < EXCLUDED.revision
                   RETURNING d.revision""",
                (company, ev.document_id, ev.revision,
                 "active" if active else "withdrawn",
                 ev.supplier, supplier_key(ev.supplier) if active else None,
                 ev.visibility, ev.excerpt, ev.event_id),
            ).fetchone()
            outcome = "applied" if changed else "stale"

        _fault("before_commit")
        conn.execute(
            "UPDATE events SET outcome = %s WHERE company_id = %s AND event_id = %s",
            (outcome, company, ev.event_id),
        )
    return IngestResult(outcome)
