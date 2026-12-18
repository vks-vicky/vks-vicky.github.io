"""Wrong-company and wrong-role isolation."""
from tests.conftest import QUESTION, doc_state, ev


def test_unauthenticated_and_unknown_tokens(client):
    body = ev("e1")
    assert client.post("/events", json=body).status_code == 401
    assert client.post("/events", json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/answers", json={"supplier": "x", "question": QUESTION}).status_code == 401


def test_reader_cannot_ingest_and_feed_cannot_read(client, tokens, db_url):
    for reader in ("alder_ops_reader", "alder_finance_reader"):
        r = client.post("/events", json=ev("e1"),
                        headers={"Authorization": f"Bearer {tokens[reader]}"})
        assert r.status_code == 403
    assert doc_state(db_url, "alder", "d1") is None
    r = client.post("/answers", json={"supplier": "Kite Bearings", "question": QUESTION},
                    headers={"Authorization": f"Bearer {tokens['alder_feed']}"})
    assert r.status_code == 403


def test_same_ids_in_two_companies_are_independent(api, db_url):
    a = ev("e1", doc="shared", rev=5, excerpt="Payment terms: net 10 days.")
    b = ev("e1", doc="shared", rev=1, excerpt="Payment terms: net 20 days.")
    assert api.event("alder_feed", a).json()["status"] == "applied"
    # Same event_id and doc in Birch: neither a retry, a conflict nor stale.
    assert api.event("birch_feed", b).json()["status"] == "applied"
    assert doc_state(db_url, "alder", "shared")[0] == 5
    assert doc_state(db_url, "birch", "shared")[0] == 1


def test_reader_never_sees_other_company(api):
    api.event("birch_feed", ev("b1", supplier="Only Birch", excerpt="Payment terms: net 12 days."))
    api.event("birch_feed", ev("b2", doc="d2", supplier="Kite Bearings",
                               visibility="operations", excerpt="Payment terms: net 77 days."))
    api.event("alder_feed", ev("a1", supplier="Kite Bearings", excerpt="Payment terms: net 30 days."))
    for who in ("alder_ops_reader", "alder_finance_reader"):
        assert api.ask(who, "Only Birch").json()["status"] == "insufficient_evidence"
        r = api.ask(who, "Kite Bearings").json()
        assert r["net_days"] == 30 and all(c["document_id"] == "d1" for c in r["citations"])


def test_ops_reader_gets_no_restricted_evidence_and_no_fallback(api):
    api.event("alder_feed", ev("e1", rev=1, visibility="operations",
                               excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", ev("e2", rev=2, visibility="finance",
                               excerpt="Payment terms: net 45 days."))
    ops = api.ask("alder_ops_reader", "Kite Bearings").json()
    missing = api.ask("alder_ops_reader", "Nobody").json()
    assert ops == missing == {"status": "insufficient_evidence", "net_days": None, "citations": []}
    assert api.ask("alder_finance_reader", "Kite Bearings").json()["net_days"] == 45


def test_logs_do_not_contain_tokens_or_evidence(api, tokens, caplog):
    import logging
    logging.getLogger("synq").propagate = True   # let caplog see the app's JSON lines
    caplog.set_level(logging.INFO, logger="synq")
    api.event("alder_feed", ev("e1", visibility="finance",
                               excerpt="Secret line.\nPayment terms: net 45 days."))
    api.ask("alder_finance_reader", "Kite Bearings")
    api.ask("alder_ops_reader", "Kite Bearings")
    logging.getLogger("synq").propagate = False
    out = caplog.text
    assert '"outcome":"applied"' in out and '"answer_status":"answered"' in out
    for secret in (*tokens.values(), "Secret line", "net 45", "Kite Bearings"):
        assert secret not in out
