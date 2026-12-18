"""Strict request parsing. Anything malformed is rejected before the DB is touched."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

VISIBILITIES = ("operations", "finance")
OPERATIONS = ("upsert", "withdraw")
UPSERT_ONLY = ("supplier", "visibility", "excerpt")
EVENT_FIELDS = {"event_id", "document_id", "revision", "operation", *UPSERT_ONLY}


class BadRequest(Exception):
    """Client error. `code` is machine readable; `http_status` is 400 or 422."""

    def __init__(self, code: str, detail: str, http_status: int = 422):
        super().__init__(detail)
        self.code, self.detail, self.http_status = code, detail, http_status


def _reject_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise BadRequest("duplicate_key", f"duplicate JSON key: {key!r}", 400)
        obj[key] = value
    return obj


def _reject_constant(name):
    raise BadRequest("invalid_json", f"non-standard JSON constant {name}", 400)


def parse_json_object(raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise BadRequest("invalid_encoding", "body must be UTF-8", 400)
    try:
        obj = json.loads(text, object_pairs_hook=_reject_duplicate_keys,
                         parse_constant=_reject_constant)
    except BadRequest:
        raise
    except (json.JSONDecodeError, ValueError):
        raise BadRequest("invalid_json", "body is not valid JSON", 400)
    if not isinstance(obj, dict):
        raise BadRequest("invalid_body", "body must be a JSON object", 400)
    return obj


def _non_empty_str(obj: dict, key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or value.strip() == "":
        raise BadRequest("invalid_field", f"{key} must be a non-empty string")
    return value


def canonical_sha256(data: dict[str, Any]) -> bytes:
    """Order-independent hash: key order in the incoming JSON does not matter."""
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).digest()


@dataclass(frozen=True)
class Event:
    event_id: str
    document_id: str
    revision: int
    operation: str
    supplier: str | None
    visibility: str | None
    excerpt: str | None
    payload_sha256: bytes   # whole event -> retry vs event_id reuse
    business_sha256: bytes  # business fields only -> duplicate_revision vs revision conflict


def parse_event(obj: dict[str, Any]) -> Event:
    unknown = set(obj) - EVENT_FIELDS
    if unknown:
        raise BadRequest("unknown_fields", f"unknown fields: {sorted(unknown)}")

    event_id = _non_empty_str(obj, "event_id")
    document_id = _non_empty_str(obj, "document_id")

    revision = obj.get("revision")
    # bool is a subclass of int in Python; floats like 3.0 are rejected too.
    if type(revision) is not int or revision <= 0:
        raise BadRequest("invalid_field", "revision must be a positive integer")
    if revision > 2**63 - 1:
        raise BadRequest("invalid_field", "revision is too large")

    operation = obj.get("operation")
    if operation not in OPERATIONS:
        raise BadRequest("invalid_field", "operation must be 'upsert' or 'withdraw'")

    if operation == "upsert":
        supplier = _non_empty_str(obj, "supplier")
        visibility = obj.get("visibility")
        if visibility not in VISIBILITIES:
            raise BadRequest("invalid_field", "visibility must be 'operations' or 'finance'")
        excerpt = obj.get("excerpt")
        if not isinstance(excerpt, str):
            raise BadRequest("invalid_field", "excerpt must be a string")
    else:
        present = [k for k in UPSERT_ONLY if k in obj]
        if present:
            raise BadRequest("invalid_field", f"withdraw must omit: {present}")
        supplier = visibility = excerpt = None

    for value in (event_id, document_id, supplier, excerpt):
        if value is not None and "\x00" in value:  # Postgres text cannot hold NUL
            raise BadRequest("invalid_field", "strings must not contain NUL characters")

    business = {"operation": operation, "supplier": supplier,
                "visibility": visibility, "excerpt": excerpt}
    return Event(
        event_id=event_id, document_id=document_id, revision=revision,
        operation=operation, supplier=supplier, visibility=visibility, excerpt=excerpt,
        payload_sha256=canonical_sha256(obj),
        business_sha256=canonical_sha256(business),
    )


SUPPORTED_QUESTION = "what are the payment terms?"


@dataclass(frozen=True)
class Question:
    supplier_key: str


def supplier_key(name: str) -> str:
    """Case-insensitive exact match after trimming. Done in Python for one consistent rule."""
    return name.strip().casefold()


def parse_question(obj: dict[str, Any]) -> Question:
    unknown = set(obj) - {"supplier", "question"}
    if unknown:
        raise BadRequest("unknown_fields", f"unknown fields: {sorted(unknown)}")
    supplier = _non_empty_str(obj, "supplier")
    question = obj.get("question")
    if not isinstance(question, str):
        raise BadRequest("invalid_field", "question must be a string")
    if question.strip().casefold() != SUPPORTED_QUESTION:
        raise BadRequest("unsupported_question",
                         "only 'What are the payment terms?' is supported")
    return Question(supplier_key=supplier_key(supplier))
