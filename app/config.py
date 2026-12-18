"""Runtime configuration. All secrets come from environment variables only."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    # App traffic. On Neon this is the *pooled* connection string (-pooler host).
    database_url: str
    pool_min_size: int = 1
    pool_max_size: int = 10
    max_body_bytes: int = 64 * 1024

    @classmethod
    def from_env(cls) -> "Settings":
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set")
        return cls(
            database_url=url,
            pool_min_size=int(os.environ.get("DB_POOL_MIN", "1")),
            pool_max_size=int(os.environ.get("DB_POOL_MAX", "10")),
        )


def migrations_database_url() -> str:
    """Migrations use the *direct* (non-pooled) connection when one is provided."""
    url = os.environ.get("MIGRATIONS_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Set MIGRATIONS_DATABASE_URL (preferred) or DATABASE_URL")
    return url
