"""Concurrency against real Postgres. Run with `-s` to see statuses and final state.

Part A uses N separate psycopg connections (one per thread), released together by a
barrier so the transactions really overlap inside Postgres.
Part B sends concurrent HTTP requests to a live uvicorn server.
"""
from __future__ import annotations

import socket
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uvicorn

from app.auth import Principal
from app.config import Settings
from app.db import connect
from app.ingest import Conflict, ingest_event
from app.main import create_app
from app.validation import parse_event
from tests.conftest import count, doc_state, ev

ALDER_FEED = Principal("alder_feed", "alder", "feed", None)
N = 24


def run_concurrently(db_url, events):
    """One connection per event; every thread waits at the barrier, then ingests."""
    conns = [connect(db_url) for _ in events]
    barrier = threading.Barrier(len(events))

    def work(i):
        barrier.wait()
        try:
            return ingest_event(conns[i], ALDER_FEED, parse_event(events[i])).status
        except Conflict as exc:
            return f"409:{exc.reason}"

    try:
        with ThreadPoolExecutor(max_workers=len(events)) as pool:
            return list(pool.map(work, range(len(events))))
    finally:
        for c in conns:
            c.close()


def test_highest_revision_wins_under_contention(db_url, tokens):
    revisions = list(range(1, N + 1))
    events = [ev(f"r{r}", doc="race", rev=r, excerpt=f"Payment terms: net {r} days.")
              for r in reversed(revisions)]
    statuses = run_concurrently(db_url, events)
    final = doc_state(db_url, "alder", "race")
    print("\n[revisions] statuses:", dict(Counter(statuses)), "final:", final[:2])
    assert final[0] == N and final[3] == f"Payment terms: net {N} days."
    assert set(statuses) <= {"applied", "stale"} and "applied" in statuses
    assert count(db_url, "SELECT count(*) FROM events WHERE document_id='race'") == N


def test_same_event_id_concurrently_applies_exactly_once(db_url, tokens):
    statuses = run_concurrently(db_url, [ev("same", doc="once", rev=1)] * N)
    print("\n[same event_id] statuses:", dict(Counter(statuses)))
    assert Counter(statuses) == {"applied": 1, "retry": N - 1}
    assert count(db_url, "SELECT count(*) FROM events WHERE event_id='same'") == 1


def test_competing_contents_for_one_revision_only_one_wins(db_url, tokens):
    a = [ev(f"a{i}", doc="fight", rev=7, excerpt="Payment terms: net 30 days.") for i in range(N // 2)]
    b = [ev(f"b{i}", doc="fight", rev=7, excerpt="Payment terms: net 31 days.") for i in range(N // 2)]
    mixed = [x for pair in zip(a, b) for x in pair]
    statuses = run_concurrently(db_url, mixed)
    final = doc_state(db_url, "alder", "fight")
    print("\n[same revision, two contents] statuses:", dict(Counter(statuses)),
          "final excerpt:", final[3])
    c = Counter(statuses)
    assert c["applied"] == 1
    assert c["duplicate_revision"] == N // 2 - 1
    assert c["409:revision_conflict"] == N // 2
    winner_prefix = "a" if "30" in final[3] else "b"
    with connect(db_url) as conn:
        recorded = [r[0] for r in conn.execute(
            "SELECT event_id FROM events WHERE document_id='fight'").fetchall()]
    assert len(recorded) == N // 2 and all(e.startswith(winner_prefix) for e in recorded)


def test_same_event_id_with_different_payloads(db_url, tokens):
    events = [ev("dup", doc="p", rev=r) for r in range(1, N + 1)]
    statuses = run_concurrently(db_url, events)
    print("\n[event_id reuse] statuses:", dict(Counter(statuses)))
    assert Counter(statuses) == {"applied": 1, "409:event_id_conflict": N - 1}


# ---------------- Part B: real HTTP server, concurrent clients ------------------------
@pytest.fixture()
def live_server(db_url, tokens):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_app(Settings(database_url=db_url, pool_min_size=2, pool_max_size=N))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{base}/healthz").status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    yield base
    server.should_exit = True
    thread.join(timeout=10)


def test_http_concurrent_revisions_and_retries(live_server, tokens, db_url):
    headers = {"Authorization": f"Bearer {tokens['alder_feed']}"}
    events = [ev(f"h{r}", doc="http", rev=r, excerpt=f"Payment terms: net {r} days.")
              for r in range(1, N + 1)]
    events += events[:6]   # concurrent retries of some of the same events
    barrier = threading.Barrier(len(events))

    def send(e):
        with httpx.Client(base_url=live_server, timeout=30) as c:
            barrier.wait()
            r = c.post("/events", json=e, headers=headers)
            return r.status_code, r.json()["status"]

    with ThreadPoolExecutor(max_workers=len(events)) as pool:
        results = list(pool.map(send, events))
    final = doc_state(db_url, "alder", "http")
    print("\n[http] statuses:", dict(Counter(results)), "final:", final[:2])
    assert all(code == 200 for code, _ in results)
    assert Counter(s for _, s in results)["retry"] == 6
    assert final[0] == N
    assert count(db_url, "SELECT count(*) FROM events WHERE document_id='http'") == N
