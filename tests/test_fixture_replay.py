"""End-to-end replay of the supplied fixture, with the exact expected statuses."""
from tests.conftest import doc_state

EXPECTED_FIRST_RUN = [
    ("evt-001", 200, "applied"),             # alder terms-01 r1
    ("evt-001", 200, "applied"),             # birch: same ids, different company
    ("evt-002", 200, "applied"),             # alder terms-01 r3 (finance)
    ("evt-003", 200, "stale"),               # r2 < r3
    ("evt-002", 200, "retry"),               # same id + same payload
    ("evt-004", 200, "duplicate_revision"),  # new id, same r2 business fields
    ("evt-005", 200, "applied"),             # terms-02
    ("evt-006", 200, "applied"),             # withdraw terms-03 at r4 (marker, no prior doc)
    ("evt-007", 200, "stale"),               # r3 < withdrawn r4: must not resurrect
    ("evt-008", 200, "applied"),             # Cedar, no term line
    ("evt-009", 200, "applied"),             # Wren, finance only
    ("evt-010", 409, "revision_conflict"),   # r2 again, different excerpt (even though stale)
]


def test_fixture_first_run_statuses_and_final_state(api, db_url):
    assert api.replay_fixture() == EXPECTED_FIRST_RUN

    assert doc_state(db_url, "alder", "terms-01")[:3] == (3, "active", "finance")
    assert doc_state(db_url, "alder", "terms-02")[:3] == (1, "active", "operations")
    assert doc_state(db_url, "alder", "terms-03") == (4, "withdrawn", None, None)
    assert doc_state(db_url, "birch", "terms-01")[:3] == (1, "active", "operations")
    assert "net 90" in doc_state(db_url, "birch", "terms-01")[3]


def test_fixture_second_run_is_all_retries_except_conflict(api):
    api.replay_fixture()
    second = api.replay_fixture()
    assert [s for _, _, s in second[:-1]] == ["retry"] * 11
    assert second[-1] == ("evt-010", 409, "revision_conflict")


def test_fixture_answers(api):
    api.replay_fixture()

    def ask(who, supplier):
        r = api.ask(who, supplier)
        assert r.status_code == 200
        return r.json()

    # Alder ops: terms-01 latest is finance-only -> invisible, NO fallback to r1/r2.
    a = ask("alder_ops_reader", "Kite Bearings")
    assert a == {"status": "answered", "net_days": 30, "citations": [
        {"document_id": "terms-02", "revision": 1, "line": "Payment terms: net 30 days."}]}

    # Alder finance: terms-01 r3 (45) vs terms-02 r1 (30). Different documents, no overruling.
    a = ask("alder_finance_reader", "Kite Bearings")
    assert a["status"] == "conflicting_evidence" and a["net_days"] is None
    assert a["citations"] == [
        {"document_id": "terms-01", "revision": 3, "line": "Payment terms: net 45 days."},
        {"document_id": "terms-02", "revision": 1, "line": "Payment terms: net 30 days."}]

    empty = {"status": "insufficient_evidence", "net_days": None, "citations": []}
    assert ask("alder_finance_reader", "Finch Metals") == empty      # withdrawn
    assert ask("alder_finance_reader", "Cedar Components") == empty  # no term line
    assert ask("alder_ops_reader", "Wren Plastics") == empty         # restricted
    assert ask("alder_ops_reader", "No Such Supplier") == empty      # same shape as restricted
    assert ask("alder_finance_reader", "  wren PLASTICS ")["net_days"] == 75

    for who in ("birch_ops_reader", "birch_finance_reader"):
        b = ask(who, "Kite Bearings")
        assert b == {"status": "answered", "net_days": 90, "citations": [
            {"document_id": "terms-01", "revision": 1, "line": "Payment terms: net 90 days."}]}
        for supplier in ("Wren Plastics", "Finch Metals", "Cedar Components"):
            assert ask(who, supplier) == empty
