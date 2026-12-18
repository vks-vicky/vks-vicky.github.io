# Payment-terms evidence service (Synq FDE exercise)

A small Python service for a procurement pilot. It ingests a messy supplier-document feed
(duplicates, out-of-order revisions, withdrawals, two companies sharing IDs, Finance-only
documents). It then answers one question, **"What are the payment terms?"**, with cited
evidence. It also refuses to answer confidently when the evidence is missing or conflicting.

- **Stack:** Python 3.12, FastAPI, psycopg 3 + psycopg-pool, Postgres (Neon in the sandbox).
- **Migrations:** plain versioned SQL in `migrations/`, run by `python -m app.migrate`.
- **Tests:** 65 tests, all against **real Postgres**, including multi-connection
  concurrency tests.

```
app/
  main.py          HTTP layer, auth, JSON access logs (no secrets, no evidence text)
  validation.py    strict event/question parsing + canonical hashing
  ingest.py        the single-transaction ingest algorithm (read this first)
  answers.py       deterministic answer + citation rules
  auth.py          bearer token -> (identity, company, role, scope)
  migrate.py       migration runner (advisory xact lock, checksums)
  provisioning.py  demo companies + credentials (only SHA-256 hashes stored)
migrations/        0001_initial_schema.sql, 0002_events_document_index.sql
scripts/           provision_credentials.py, replay.py, smoke.py, neon_rehearsal.sh
fixtures/          events.jsonl (supplied fixture)
tests/             fixture replay, ingest rules, isolation, answers, concurrency
```

---

## 1. Quick start (local, from a clean checkout)

**Option A: Docker (Postgres + migrate + app)**
```bash
docker compose up --build -d          # db -> migrate job -> app on :8000
export MIGRATIONS_DATABASE_URL=postgresql://synq:local-only-change-me@localhost:5432/synq
pip install -r requirements.txt
python -m scripts.provision_credentials --out .secrets/credentials.json
python -m scripts.replay --base-url http://localhost:8000      # fixture replay
python -m scripts.smoke  --base-url http://localhost:8000
```

**Option B: no Docker**
```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://...  MIGRATIONS_DATABASE_URL=postgresql://...
python -m app.migrate
python -m scripts.provision_credentials --out .secrets/credentials.json
uvicorn --factory app.main:app_factory --port 8000 &
python -m scripts.replay --base-url http://localhost:8000
```

**Tests**
```bash
pytest -s                                  # embedded Postgres via pgserver (no Docker)
TEST_DATABASE_URL=postgresql://... pytest -s   # or any Postgres; a throwaway DB is created
```
For a clean fixture run, use a fresh database. The tests create and drop their own database.

## 2. API

All requests use `Authorization: Bearer <token>`. **The company is derived from the
token.** Request bodies never contain a company, and unknown fields are rejected with 422.

### `POST /events` (feed credentials only; readers get 403)
| Outcome | HTTP | `status` / `error` |
|---|---|---|
| New highest revision (upsert or withdraw) | 200 | `applied` |
| Older than current, recorded only | 200 | `stale` |
| Same `event_id` + same payload (key order ignored) | 200 | `retry` (+ `original_status`) |
| New `event_id`, same doc/revision/business fields | 200 | `duplicate_revision` |
| Same `event_id`, different payload | 409 | `event_id_conflict` |
| Same doc/revision, different business fields (even if stale) | 409 | `revision_conflict` |
| Bad JSON / duplicate JSON keys | 400 | `invalid_json` / `duplicate_key` |
| Schema violation, unknown field | 422 | `invalid_field` / `unknown_fields` |
| Body > 64 KB | 413 | `body_too_large` |
| DB failure (nothing committed) | 503 | `database_unavailable`, `retryable: true` |

### `POST /answers` (reader credentials only)
```bash
curl -s -X POST $BASE_URL/answers -H "Authorization: Bearer $READER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"supplier":"Kite Bearings","question":"What are the payment terms?"}'
```
The response always has the same shape and HTTP 200:
`{"status": "answered" | "insufficient_evidence" | "conflicting_evidence", "net_days": int | null, "citations": [{"document_id", "revision", "line"}]}`.
Any other question returns **422 `unsupported_question`**.

### Health
`GET /healthz` checks liveness without touching the DB. `GET /readyz` returns 200 only if
the DB is reachable **and** `schema_migrations` is at the version bundled in the image.

## 3. Fixture replay result (actual output)

```
line  feed         event_id  http  status
   1  alder_feed   evt-001    200  applied
   2  birch_feed   evt-001    200  applied
   3  alder_feed   evt-002    200  applied
   4  alder_feed   evt-003    200  stale
   5  alder_feed   evt-002    200  retry (originally applied)
   6  alder_feed   evt-004    200  duplicate_revision
   7  alder_feed   evt-005    200  applied
   8  alder_feed   evt-006    200  applied
   9  alder_feed   evt-007    200  stale
  10  alder_feed   evt-008    200  applied
  11  alder_feed   evt-009    200  applied
  12  alder_feed   evt-010    409  revision_conflict
```
A second run returns `retry` for lines 1–11 and the same 409 for line 12. The replay
continues past expected errors and exits non-zero only on 5xx or transport errors.

Final answers (asserted in `tests/test_fixture_replay.py`):

| Reader | Supplier | Result |
|---|---|---|
| Alder ops | Kite Bearings | `answered` 30, cites **terms-02 r1 only** (terms-01 r3 is finance-only; no fallback to r1/r2) |
| Alder finance | Kite Bearings | `conflicting_evidence`: terms-01 r3 (45) vs terms-02 r1 (30) |
| Alder any | Finch Metals | `insufficient_evidence` (withdrawn at r4; r3 arrived later and stayed stale) |
| Alder any | Cedar Components | `insufficient_evidence` ("10 days ago" is not a term line) |
| Alder ops | Wren Plastics | `insufficient_evidence`, identical to an unknown supplier |
| Alder finance | Wren Plastics | `answered` 75 |
| Birch any | Kite Bearings | `answered` 90; never sees Alder data |

## 4. How a single event is processed

`POST /events` → authenticate (token hash lookup → company and role) → strict parse →
**one transaction** in `app/ingest.py`:

1. `INSERT INTO events … ON CONFLICT (company_id, event_id) DO NOTHING`.
   If the row already exists: same canonical payload hash → `retry`; different hash → 409.
2. `INSERT INTO document_revisions … ON CONFLICT (company_id, document_id, revision) DO NOTHING`.
   If the row already exists: same business-field hash → `duplicate_revision`; different hash → 409.
   This holds even for stale revisions, because every seen revision is stored.
3. If the revision is first-seen: one upsert into `documents` with
   `WHERE documents.revision < EXCLUDED.revision`. If a row is returned → `applied`,
   otherwise → `stale`. A withdrawal is stored as `state = 'withdrawn'` at its revision, so
   lower revisions arriving later are stale, and only a higher upsert can restore the document.
4. Set `events.outcome`, then COMMIT. Any exception rolls back all of it.

**Why it is race-safe without application locks:** every check relies on a unique key.
In Postgres, a second inserter of the same key waits for the first transaction to finish
and then sees its committed row. The revision comparison is done inside the single
`UPDATE … WHERE` of the upsert, which re-checks the latest row version. A naive
"SELECT first, then INSERT" version fails `test_same_event_id_concurrently_applies_exactly_once`
with `UniqueViolation`. I verified this by mutating the code.

## 5. Neon: connections, secrets, deployment

**Which connection does what**

| Process | Env var | Neon endpoint |
|---|---|---|
| App (`uvicorn`) | `DATABASE_URL` | **Pooled** (`-pooler` host, PgBouncer transaction mode) |
| `app.migrate`, `scripts.provision_credentials` | `MIGRATIONS_DATABASE_URL` | **Direct** |

**Why pooled for the app:** short, frequent requests. The pooler absorbs many client
connections and reconnects after Neon scales to zero. **The transaction design does not
depend on session state:** each request is one explicit transaction, there are no `SET`
commands, no session advisory locks, no temp tables and no `LISTEN`, and server-side
prepared statements are disabled (`prepare_threshold=None`). The only advisory lock is
`pg_advisory_xact_lock` in the migration runner. It is transaction-scoped, and migrations
use the direct endpoint anyway because DDL and long transactions belong there.

**Secrets:** come only from environment variables or the hosting platform's secret store
(`.env` is git-ignored, and `.env.example` contains placeholders). Bearer tokens are
generated by `scripts/provision_credentials.py`. Only their SHA-256 hashes are stored, and
the plaintext tokens are written to `.secrets/credentials.json` (mode 600, git-ignored)
to be shared privately. Logs record the identity label, never the token. Re-running
provisioning rotates all tokens.

**Deploy to a sandbox (any container host)**
```bash
docker build -t synq-terms:$(git rev-parse --short HEAD) .
# push the image to the host's registry, then set the secrets DATABASE_URL (pooled)
# and PORT in the host's secret store
MIGRATIONS_DATABASE_URL=<direct> ./scripts/neon_rehearsal.sh       # rehearse on a branch
MIGRATIONS_DATABASE_URL=<direct> python -m app.migrate             # then main branch
MIGRATIONS_DATABASE_URL=<direct> python -m scripts.provision_credentials
# roll out the image, wait for /readyz == 200, then:
python -m scripts.smoke  --base-url https://<sandbox-host>
python -m scripts.replay --base-url https://<sandbox-host>
```

**Stopping a bad release without losing new records:** migrations are additive only
(expand/contract). The previous image therefore still runs against the new schema, so
rollback means **redeploying the previous image tag**, with no database restore. Events
committed by the bad release stay in place, because each one is a fully committed and
idempotent transaction. If the bad release wrote wrong state, pause the feed and use a
Neon branch at a point in time just before the deploy to *compare* data. Never restore it
over main, because that would drop newly ingested records. Fix forward, then replay the
affected events (replays are safe).

### Offline demo fallback
If the sandbox is unavailable: `docker compose up --build -d`, then run provisioning,
replay and smoke against `localhost:8000`. `pytest -s` alone also reproduces every
behaviour, including concurrency, on an embedded Postgres.

## 6. Evidence checklist (to be filled from the real sandbox run)

> These need a live Neon project and host, so they are not pre-filled.
> Paste the real outputs, with no tokens or connection strings in them.

- [ ] `./scripts/neon_rehearsal.sh` output (branch created → pending → applied → no-op → deleted)
- [ ] `python -m app.migrate --status` on the main branch
- [ ] `python -m scripts.smoke --base-url https://<sandbox>` showing `SMOKE PASS` (readyz proves the Neon read)
- [ ] `python -m scripts.replay` output against the sandbox
- [ ] `pytest -s` output, including the `[revisions]`, `[same event_id]`, `[same revision, two contents]`, `[http]` lines

Local reference output from `pytest -s`:
```
[revisions] statuses: {'applied': 1, 'stale': 23} final: (24, 'active')
[same event_id] statuses: {'retry': 23, 'applied': 1}
[same revision, two contents] statuses: {'409:revision_conflict': 12, 'duplicate_revision': 11, 'applied': 1}
[event_id reuse] statuses: {'409:event_id_conflict': 23, 'applied': 1}
[http] statuses: {(200, 'applied'): 6, (200, 'retry'): 6, (200, 'stale'): 18} final: (24, 'active')
65 passed
```
(The split between applied and stale depends on timing. The final state is always
revision 24.)

See **OPERATIONS.md** for readiness, diagnosis, customer verification, known gaps,
the implementation decision and the "test that catches my own mistake".
