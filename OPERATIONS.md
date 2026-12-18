# Operations note

## Readiness
- `GET /healthz`: the process is up. It does not touch the DB, so the platform doesn't
  restart healthy pods while Neon is waking up.
- `GET /readyz`: 200 only when the app can query Neon through its pooled connection
  **and** `schema_migrations` matches the latest migration bundled in the image.
  `503 migrations_pending` means the image is newer than the schema: run
  `python -m app.migrate` on the direct URL and don't route traffic yet.
- After every deploy, `python -m scripts.smoke --base-url …` checks readyz, makes a real
  `/answers` read and confirms a reader token is refused on `/events`.

## Diagnosing repeated errors after a deploy
Every request logs one JSON line containing `request_id`, `path`, `status`, `identity`,
`company`, `event_id`/`document_id`/`revision`, and `outcome` or `db_error`. Excerpts,
supplier names, answers and tokens are never logged.
1. **Group by `status` and `outcome`/`rejected`/`db_error`.** A spike of one value is the lead.
2. `503 database_unavailable` + `db_error=OperationalError` → check Neon status, the
   compute's suspend state, pooled URL and SSL params, and pool size versus Neon limits.
   Nothing was committed, so feed retries are safe.
3. `409 revision_conflict` from one feed → an upstream data problem, not a service bug.
   Use `events_document_idx` to list the history of that document:
   `SELECT event_id, revision, outcome, received_at FROM events WHERE company_id=… AND document_id=… ORDER BY revision;`
4. `422 unknown_fields`/`invalid_field` starting right after a deploy → the feed contract
   changed, or validation got stricter. Compare with the previous image and roll back
   by redeploying the previous tag (see README §5).
5. `readyz` 503 with `UndefinedTable` → migrations not applied on this Neon branch.

## Helping the customer verify an answer
Send them the response and explain it in plain words. For example: *"For Kite Bearings
(Alder, Finance view), there are two current documents that disagree. terms-01 revision 3
says net 45 days and terms-02 revision 1 says net 30 days. We don't choose between them.
Please check which schedule is in force."* Each citation gives the document ID, its
revision and the exact line, so they can open the source document and find the same
sentence. If they expect a value that isn't shown, the usual reasons are: the document's
latest revision is withdrawn, it is Finance-only, or its line doesn't follow the
`Payment terms: net N days.` format. Support can confirm which one from the `documents`
row without exposing it to the wrong reader.

## Known gaps and next priority
- **Rejected events (409/4xx) are not stored.** Their transaction rolls back, so the only
  trace is the log line. **Next priority:** a separate `rejected_events` table written in
  its own transaction, giving the customer an auditable "what we refused and why" view.
- Token rotation is all-or-nothing (re-provision). Per-identity revoke/expiry is not built.
- No rate limiting. Body size is capped at 64 KB.
- Strict line grammar: `Payment terms: Net 30 days.` (capital N) or extra spaces are
  ignored on purpose. That is safe (insufficient evidence rather than a guess), but it may
  surprise users. The grammar should be agreed with the customer.
- The Neon deployment evidence must be captured from the live sandbox (README §6).

## One implementation decision
**I store every (document, revision) ever seen in `document_revisions`, including stale
ones.** Without it, `evt-010` (a stale r2 with a different excerpt) can't be detected as a
conflict, because the `documents` table only keeps r3. The primary key also makes the check
race-safe without locks. The cost is one extra small row per event.

## One test that would catch my own mistake
`tests/test_concurrency.py::test_same_event_id_concurrently_applies_exactly_once` sends
the same event from 24 separate Postgres connections at once. When I swapped the
`INSERT … ON CONFLICT DO NOTHING` for the natural-looking "SELECT, and insert if missing",
this test failed with `UniqueViolation` (which would surface as a 503 to the feed). A
mock-based test would not have caught it.
Also: `test_fixture_answers` asserts on **citations**, not just `net_days`, for Alder ops
+ Kite. A bug that fell back to terms-01 r1 would still produce "30" and pass a
value-only check.

## Coding-assistant disclosure (fill in honestly before submitting)
- Where an assistant helped: _…_
- Behaviour I personally checked and can explain: _…_
