"""Create demo companies and credentials. Only SHA-256 token hashes go into the DB."""
from __future__ import annotations

import secrets

from app.auth import token_sha256

# identity, company, role, reader_scope
DEMO_IDENTITIES = [
    ("alder_feed",           "alder", "feed",   None),
    ("birch_feed",           "birch", "feed",   None),
    ("alder_ops_reader",     "alder", "reader", "operations"),
    ("alder_finance_reader", "alder", "reader", "finance"),
    ("birch_ops_reader",     "birch", "reader", "operations"),
    ("birch_finance_reader", "birch", "reader", "finance"),
]


def provision(conn, identities=DEMO_IDENTITIES) -> dict[str, str]:
    """(Re)issue a fresh token for each identity. Returns {identity: token}.

    Re-running rotates tokens: the old hash is replaced, so old tokens stop working.
    """
    tokens: dict[str, str] = {}
    with conn.transaction():
        for identity, company, role, scope in identities:
            conn.execute("INSERT INTO companies (company_id) VALUES (%s) ON CONFLICT DO NOTHING",
                         (company,))
            token = secrets.token_urlsafe(32)
            conn.execute("DELETE FROM credentials WHERE identity = %s", (identity,))
            conn.execute(
                """INSERT INTO credentials (token_sha256, identity, company_id, role, reader_scope)
                   VALUES (%s, %s, %s, %s, %s)""",
                (token_sha256(token), identity, company, role, scope),
            )
            tokens[identity] = token
    return tokens
