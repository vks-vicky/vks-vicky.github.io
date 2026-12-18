-- 0001: core schema for the payment-terms pilot.
-- Company scope is part of every key: two companies may share document IDs,
-- event IDs and supplier names without ever colliding.

CREATE TABLE companies (
    company_id  text PRIMARY KEY CHECK (company_id <> '')
);

-- Only a SHA-256 of each bearer token is stored. Plain tokens never touch the DB.
CREATE TABLE credentials (
    token_sha256  bytea PRIMARY KEY,
    identity      text NOT NULL UNIQUE,
    company_id    text NOT NULL REFERENCES companies,
    role          text NOT NULL CHECK (role IN ('feed', 'reader')),
    reader_scope  text CHECK (reader_scope IN ('operations', 'finance')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    CHECK ((role = 'reader') = (reader_scope IS NOT NULL))
);

-- Every accepted event (applied, stale or duplicate_revision) is recorded.
-- Rejected events (4xx/409) are not stored, because their transaction is rolled back.
-- (company_id, event_id) is the retry/idempotency key.
CREATE TABLE events (
    company_id      text   NOT NULL REFERENCES companies,
    event_id        text   NOT NULL CHECK (event_id <> ''),
    document_id     text   NOT NULL CHECK (document_id <> ''),
    revision        bigint NOT NULL CHECK (revision > 0),
    operation       text   NOT NULL CHECK (operation IN ('upsert', 'withdraw')),
    supplier        text,
    visibility      text   CHECK (visibility IN ('operations', 'finance')),
    excerpt         text,
    payload_sha256  bytea  NOT NULL,          -- canonical hash of the full event
    outcome         text   CHECK (outcome IN ('applied', 'stale', 'duplicate_revision')),
    received_by     text   NOT NULL,          -- feed identity label, never the token
    received_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, event_id)
);

-- One row per (document, revision) ever seen, including stale ones.
-- The primary key makes "same doc + revision, different business fields" detectable
-- and race-safe without application locks.
CREATE TABLE document_revisions (
    company_id       text   NOT NULL,
    document_id      text   NOT NULL,
    revision         bigint NOT NULL CHECK (revision > 0),
    business_sha256  bytea  NOT NULL,         -- hash of operation/supplier/visibility/excerpt
    first_event_id   text   NOT NULL,
    PRIMARY KEY (company_id, document_id, revision),
    FOREIGN KEY (company_id, first_event_id) REFERENCES events (company_id, event_id)
);

-- Current state: exactly one row per document, holding only its highest revision.
-- A withdrawal is kept as a row (state = 'withdrawn') so delayed lower revisions stay stale.
CREATE TABLE documents (
    company_id       text   NOT NULL REFERENCES companies,
    document_id      text   NOT NULL,
    revision         bigint NOT NULL CHECK (revision > 0),
    state            text   NOT NULL CHECK (state IN ('active', 'withdrawn')),
    supplier         text,
    supplier_key     text,                    -- trimmed + casefolded supplier, set by the app
    visibility       text   CHECK (visibility IN ('operations', 'finance')),
    excerpt          text,
    source_event_id  text   NOT NULL,
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, document_id),
    CHECK (
        (state = 'active'    AND supplier IS NOT NULL AND supplier_key IS NOT NULL
                             AND visibility IS NOT NULL AND excerpt IS NOT NULL)
     OR (state = 'withdrawn' AND supplier IS NULL AND supplier_key IS NULL
                             AND visibility IS NULL AND excerpt IS NULL)
    )
);

CREATE INDEX documents_active_supplier_idx
    ON documents (company_id, supplier_key) WHERE state = 'active';
