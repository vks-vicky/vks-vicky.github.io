"""Revision ordering, withdrawals, retries, conflicts, malformed input, atomicity."""
import pytest

from app import ingest
from tests.conftest import count, doc_state, ev


def st(r):
    return r.status_code, r.json().get("status") or r.json().get("error")


# --- required case: higher-revision withdrawal followed by a stale update ----------
def test_withdraw_then_stale_upsert_cannot_resurrect(api, db_url):
    assert st(api.event("alder_feed", ev("e1", rev=1))) == (200, "applied")
    assert st(api.event("alder_feed", ev("e2", rev=5, op="withdraw"))) == (200, "applied")
    assert st(api.event("alder_feed", ev("e3", rev=4, excerpt="Payment terms: net 99 days."))) \
        == (200, "stale")
    assert doc_state(db_url, "alder", "d1") == (5, "withdrawn", None, None)
    assert api.ask("alder_ops_reader", "Kite Bearings").json()["status"] == "insufficient_evidence"
    # The stale event is still recorded for audit.
    assert count(db_url, "SELECT count(*) FROM events WHERE outcome='stale'") == 1


def test_higher_upsert_after_withdrawal_restores(api, db_url):
    api.event("alder_feed", ev("e1", rev=2, op="withdraw"))
    assert st(api.event("alder_feed", ev("e2", rev=3))) == (200, "applied")
    assert doc_state(db_url, "alder", "d1")[:2] == (3, "active")


def test_withdraw_at_lower_revision_is_stale(api, db_url):
    api.event("alder_feed", ev("e1", rev=5))
    assert st(api.event("alder_feed", ev("e2", rev=4, op="withdraw"))) == (200, "stale")
    assert doc_state(db_url, "alder", "d1")[:2] == (5, "active")


# --- retries and conflicts --------------------------------------------------------
def test_retry_ignores_key_order_and_does_not_reapply(api, db_url):
    e = ev("e1", rev=1)
    assert st(api.event("alder_feed", e)) == (200, "applied")
    reordered = dict(reversed(list(e.items())))
    r = api.event("alder_feed", reordered)
    assert st(r) == (200, "retry") and r.json()["original_status"] == "applied"
    assert count(db_url, "SELECT count(*) FROM events") == 1


def test_retry_of_stale_event_reports_original_status(api):
    api.event("alder_feed", ev("e1", rev=2))
    api.event("alder_feed", ev("e2", rev=1))
    r = api.event("alder_feed", ev("e2", rev=1))
    assert st(r) == (200, "retry") and r.json()["original_status"] == "stale"


def test_same_event_id_changed_payload_is_409(api, db_url):
    api.event("alder_feed", ev("e1", rev=1))
    assert st(api.event("alder_feed", ev("e1", rev=2))) == (409, "event_id_conflict")
    assert st(api.event("alder_feed", ev("e1", rev=1, excerpt="x"))) == (409, "event_id_conflict")
    assert doc_state(db_url, "alder", "d1")[0] == 1


def test_duplicate_revision_new_id_same_fields(api, db_url):
    api.event("alder_feed", ev("e1", rev=1))
    assert st(api.event("alder_feed", ev("e2", rev=1))) == (200, "duplicate_revision")
    assert doc_state(db_url, "alder", "d1")[0] == 1


def test_conflicting_revision_409_even_when_stale(api, db_url):
    api.event("alder_feed", ev("e1", rev=1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", ev("e2", rev=2))
    # r1 is stale now, but a different r1 is still a conflict.
    assert st(api.event("alder_feed", ev("e3", rev=1, excerpt="Payment terms: net 31 days."))) \
        == (409, "revision_conflict")
    # Visibility is a business field too.
    assert st(api.event("alder_feed", ev("e4", rev=2, visibility="finance"))) \
        == (409, "revision_conflict")
    # A 409 records nothing.
    assert count(db_url, "SELECT count(*) FROM events WHERE event_id IN ('e3','e4')") == 0


def test_withdraw_vs_upsert_same_revision_conflicts(api):
    api.event("alder_feed", ev("e1", rev=3, op="withdraw"))
    assert st(api.event("alder_feed", ev("e2", rev=3))) == (409, "revision_conflict")


# --- malformed input -----------------------------------------------------------------
@pytest.mark.parametrize("body", [
    ev("", rev=1),
    ev("   ", rev=1),
    ev("x", doc="", rev=1),
    ev("x", rev=0),
    ev("x", rev=-1),
    ev("x", rev=True),
    {**ev("x"), "revision": 1.0},
    {**ev("x"), "revision": "1"},
    {**ev("x"), "operation": "delete"},
    {**ev("x"), "visibility": "public"},
    {**ev("x"), "supplier": ""},
    {k: v for k, v in ev("x").items() if k != "excerpt"},
    {**ev("x", op="withdraw"), "supplier": "Kite Bearings"},
    {**ev("x"), "company_id": "birch"},           # company comes from the credential only
    {**ev("x"), "unexpected": 1},
    [ev("x")],
])
def test_malformed_events_are_4xx_and_change_nothing(api, db_url, body):
    resp = api.event("alder_feed", body)
    assert 400 <= resp.status_code < 500
    assert count(db_url, "SELECT count(*) FROM events") == 0
    assert count(db_url, "SELECT count(*) FROM documents") == 0


def test_invalid_json_and_duplicate_keys(client, tokens, db_url):
    h = {"Authorization": f"Bearer {tokens['alder_feed']}", "Content-Type": "application/json"}
    assert client.post("/events", content=b"{not json", headers=h).status_code == 400
    dup = b'{"event_id":"a","event_id":"b","document_id":"d","revision":1,"operation":"withdraw"}'
    assert client.post("/events", content=dup, headers=h).status_code == 400
    assert client.post("/events", content=b"x" * 70000, headers=h).status_code == 413
    assert count(db_url, "SELECT count(*) FROM events") == 0


# --- atomicity after a database error -----------------------------------------------
@pytest.mark.parametrize("point", ["after_event_insert", "before_document_upsert", "before_commit"])
def test_db_error_mid_transaction_rolls_back_and_retry_succeeds(api, db_url, point):
    import psycopg

    def boom(where):
        if where == point:
            raise psycopg.OperationalError("simulated connection loss")

    ingest.fault_hook = boom
    r = api.event("alder_feed", ev("e1", rev=1))
    assert r.status_code == 503 and r.json()["retryable"] is True
    assert count(db_url, "SELECT count(*) FROM events") == 0
    assert count(db_url, "SELECT count(*) FROM document_revisions") == 0
    assert doc_state(db_url, "alder", "d1") is None

    ingest.fault_hook = None
    assert st(api.event("alder_feed", ev("e1", rev=1))) == (200, "applied")
