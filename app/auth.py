"""Bearer-token authentication. Company scope comes from the credential, never the body."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    identity: str
    company_id: str
    role: str                   # 'feed' | 'reader'
    reader_scope: str | None    # 'operations' | 'finance' for readers

    def visible_levels(self) -> list[str]:
        if self.role != "reader":
            return []
        return ["operations", "finance"] if self.reader_scope == "finance" else ["operations"]


def token_sha256(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def bearer_token(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if not hmac.compare_digest(scheme.lower().encode(), b"bearer") or not token.strip():
        return None
    return token.strip()


def lookup(conn, token: str) -> Principal | None:
    row = conn.execute(
        "SELECT identity, company_id, role, reader_scope FROM credentials WHERE token_sha256 = %s",
        (token_sha256(token),),
    ).fetchone()
    return Principal(*row) if row else None
