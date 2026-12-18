"""Test fixtures. Every test runs against a REAL Postgres server, with no mocks.

Server selection:
  * TEST_DATABASE_URL set -> use that server (e.g. docker compose `db`).
    A throwaway database `synq_test_<pid>` is created on it and dropped afterwards.
  * otherwise -> start an embedded Postgres via the optional `pgserver` package.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from app import ingest
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.migrate import migrate
from app.provisioning import provision

ROOT = Path(__file__).resolve().parent.parent
QUESTION = "What are the payment terms?"


@pytest.fixture(scope="session")
def server_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    try:
        import pgserver
    except ImportError:
        pytest.skip("Set TEST_DATABASE_URL or `pip install pgserver` to run DB tests")
    datadir = tempfile.mkdtemp(prefix="synq-pg-")
    srv = pgserver.get_server(datadir, cleanup_mode="stop")
    yield srv.get_uri()
    srv.cleanup()
    shutil.rmtree(datadir, ignore_errors=True)


@pytest.fixture(scope="session")
def db_url(server_url):
    name = f"synq_test_{os.getpid()}"
    with psycopg.connect(server_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        admin.execute(f'CREATE DATABASE "{name}"')
    url = make_conninfo(server_url, dbname=name)
    migrate(url, verbose=False)
    yield url
    with psycopg.connect(server_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture()
def tokens(db_url):
    """Fresh data for every test, plus newly issued credentials."""
    with connect(db_url) as conn:
        conn.execute("TRUNCATE documents, document_revisions, events, credentials, companies CASCADE")
        return provision(conn)


@pytest.fixture()
def client(db_url, tokens):
    app = create_app(Settings(database_url=db_url, pool_min_size=1, pool_max_size=20))
    with TestClient(app) as c:
        yield c
    ingest.fault_hook = None


@pytest.fixture()
def api(client, tokens):
    """Small helper: api.event('alder_feed', {...}) / api.ask('alder_ops_reader', 'Kite')."""

    class Api:
        def event(self, identity, event):
            return client.post("/events", json=event,
                               headers={"Authorization": f"Bearer {tokens[identity]}"})

        def ask(self, identity, supplier, question=QUESTION):
            return client.post("/answers", json={"supplier": supplier, "question": question},
                               headers={"Authorization": f"Bearer {tokens[identity]}"})

        def replay_fixture(self):
            out = []
            for raw in (ROOT / "fixtures" / "events.jsonl").read_text().splitlines():
                line = json.loads(raw)
                r = self.event(line["feed"], line["event"])
                out.append((line["event"]["event_id"], r.status_code,
                            r.json().get("status") or r.json().get("error")))
            return out

    return Api()


def doc_state(db_url, company, document_id):
    """Read state through a SEPARATE connection, so only committed data is visible."""
    with connect(db_url) as conn:
        return conn.execute(
            """SELECT revision, state, visibility, excerpt FROM documents
               WHERE company_id = %s AND document_id = %s""",
            (company, document_id),
        ).fetchone()


def count(db_url, sql, *params):
    with connect(db_url) as conn:
        return conn.execute(sql, params).fetchone()[0]


def ev(event_id, doc="d1", rev=1, op="upsert", supplier="Kite Bearings",
       visibility="operations", excerpt="Payment terms: net 30 days."):
    e = {"event_id": event_id, "document_id": doc, "revision": rev, "operation": op}
    if op == "upsert":
        e.update(supplier=supplier, visibility=visibility, excerpt=excerpt)
    return e
