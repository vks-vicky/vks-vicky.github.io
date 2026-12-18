-- 0002: additive index used to trace a document's event history during support
-- ("which events touched terms-01 for Alder?"). Additive only: safe to apply
-- while the previous release is still running.
CREATE INDEX IF NOT EXISTS events_document_idx
    ON events (company_id, document_id, revision);
