"""Database connection helpers.

Design note: every request uses ONE transaction and no session state
(no SET, no session advisory locks, no temp tables, no LISTEN). That makes the app
safe behind Neon's PgBouncer in transaction-pooling mode. Server-side prepared
statements are disabled (prepare_threshold=None) for the same reason.
"""
from __future__ import annotations

import psycopg
from psycopg_pool import ConnectionPool

# autocommit=True makes transaction boundaries explicit: each `with conn.transaction():`
# block is exactly one BEGIN/COMMIT. Without it, the auth SELECT would open an implicit
# transaction, the ingest block would become a SAVEPOINT, and the real COMMIT would only
# happen when the pool returns the connection. That works, but it is harder to reason
# about and keeps the transaction open for longer than needed.
CONNECT_KWARGS = {"prepare_threshold": None, "connect_timeout": 10, "autocommit": True}


def make_pool(url: str, min_size: int = 1, max_size: int = 10) -> ConnectionPool:
    pool = ConnectionPool(
        url,
        min_size=min_size,
        max_size=max_size,
        kwargs=CONNECT_KWARGS,
        check=ConnectionPool.check_connection,  # drop dead connections (e.g. Neon scale-to-zero)
        open=False,
    )
    pool.open(wait=False)
    return pool


def connect(url: str, **extra) -> psycopg.Connection:
    return psycopg.connect(url, **{**CONNECT_KWARGS, **extra})
