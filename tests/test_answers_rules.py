"""Answer extraction rules."""
import pytest

from app.answers import supporting_lines
from tests.conftest import ev


@pytest.mark.parametrize("excerpt,expected", [
    ("Payment terms: net 30 days.", [30]),
    ("intro\nPayment terms: net 7 days.\noutro", [7]),
    ("intro\r\nPayment terms: net 7 days.\r\n", [7]),
    ("A review was requested 10 days ago. Payment terms will be confirmed later.", []),
    ("Payment terms: net 0 days.", []),
    ("Payment terms: net 030 days.", []),
    ("Payment terms: net -5 days.", []),
    ("Payment terms: net 30 days", []),          # missing full stop
    ("payment terms: net 30 days.", []),         # wrong case
    (" Payment terms: net 30 days.", []),        # not the whole line
    ("Note: Payment terms: net 30 days.", []),
    ("Payment terms: net 30 days. Approved.", []),
    ("Payment terms: net ３０ days.", []),        # non-ASCII digits
    ("Payment terms: net 30 days.\nPayment terms: net 45 days.", [30, 45]),
])
def test_supporting_line_parser(excerpt, expected):
    assert [d for _, d in supporting_lines(excerpt)] == expected


def test_conflict_within_one_document(api):
    api.event("alder_feed", ev("e1", excerpt="Payment terms: net 30 days.\nPayment terms: net 60 days."))
    r = api.ask("alder_ops_reader", "Kite Bearings").json()
    assert r["status"] == "conflicting_evidence" and len(r["citations"]) == 2


def test_agreeing_documents_cite_all(api):
    api.event("alder_feed", ev("e1", doc="a"))
    api.event("alder_feed", ev("e2", doc="b", rev=4))
    r = api.ask("alder_ops_reader", "Kite Bearings").json()
    assert r["status"] == "answered" and r["net_days"] == 30
    assert [(c["document_id"], c["revision"]) for c in r["citations"]] == [("a", 1), ("b", 4)]


def test_newer_revision_replaces_only_its_own_document(api):
    api.event("alder_feed", ev("e1", doc="a", rev=1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", ev("e2", doc="b", rev=9, excerpt="Payment terms: net 60 days."))
    r = api.ask("alder_ops_reader", "Kite Bearings").json()
    assert r["status"] == "conflicting_evidence"


def test_question_and_supplier_normalisation(api):
    api.event("alder_feed", ev("e1"))
    assert api.ask("alder_ops_reader", "  kite BEARINGS ", "  WHAT ARE THE PAYMENT TERMS?  ") \
        .json()["net_days"] == 30
    assert api.ask("alder_ops_reader", "Kite").json()["status"] == "insufficient_evidence"


@pytest.mark.parametrize("body,code", [
    ({"supplier": "Kite Bearings", "question": "Who is the CEO?"}, 422),
    ({"supplier": "Kite Bearings"}, 422),
    ({"supplier": "", "question": "What are the payment terms?"}, 422),
    ({"supplier": "K", "question": "What are the payment terms?", "company": "birch"}, 422),
])
def test_out_of_scope_or_bad_questions(client, tokens, body, code):
    r = client.post("/answers", json=body,
                    headers={"Authorization": f"Bearer {tokens['alder_ops_reader']}"})
    assert r.status_code == code
