"""HTTP layer: POST /events, POST /answers, GET /healthz, GET /readyz."""
from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app import answers, auth, ingest
from app.config import Settings
from app.db import make_pool
from app.migrate import latest_version
from app.validation import BadRequest, parse_event, parse_json_object, parse_question

log = logging.getLogger("synq")


def _setup_logging() -> None:
    if log.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def log_event(**fields) -> None:
    """One JSON line per request. Never pass tokens, excerpts, supplier names or answers."""
    log.info(json.dumps(fields, separators=(",", ":"), default=str))


def error(http_status: int, code: str, detail: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, "detail": detail, **extra}, status_code=http_status)


def create_app(settings: Settings | None = None) -> FastAPI:
    _setup_logging()
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = make_pool(settings.database_url,
                                   settings.pool_min_size, settings.pool_max_size)
        try:
            yield
        finally:
            app.state.pool.close()

    app = FastAPI(title="Synq payment-terms pilot", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        if len(request_id) > 64 or not request_id.isprintable():
            request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        request.state.log = {}
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log_event(request_id=request_id, path=request.url.path, status=500,
                      error="unhandled_exception", **request.state.log)
            raise
        response.headers["x-request-id"] = request_id
        log_event(request_id=request_id, method=request.method, path=request.url.path,
                  status=response.status_code,
                  ms=round((time.perf_counter() - start) * 1000, 1), **request.state.log)
        return response

    async def read_body(request: Request) -> bytes:
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > settings.max_body_bytes:
            raise BadRequest("body_too_large", "request body too large", 413)
        body = await request.body()
        if len(body) > settings.max_body_bytes:
            raise BadRequest("body_too_large", "request body too large", 413)
        return body

    def authenticate(conn, request: Request, role: str):
        token = auth.bearer_token(request.headers.get("authorization"))
        if token is None:
            return None, error(401, "unauthenticated", "missing bearer token")
        principal = auth.lookup(conn, token)
        if principal is None:
            return None, error(401, "unauthenticated", "unknown credential")
        request.state.log.update(identity=principal.identity, company=principal.company_id)
        if principal.role != role:
            return None, error(403, "forbidden", f"this credential cannot call {request.url.path}")
        return principal, None

    # ---------------- POST /events ----------------
    def handle_event(request: Request, body: bytes):
        with app.state.pool.connection() as conn:
            principal, denied = authenticate(conn, request, "feed")
            if denied:
                return denied
            try:
                ev = parse_event(parse_json_object(body))
            except BadRequest as exc:
                request.state.log.update(rejected=exc.code)
                return error(exc.http_status, exc.code, exc.detail)
            request.state.log.update(event_id=ev.event_id, document_id=ev.document_id,
                                     revision=ev.revision)
            try:
                result = ingest.ingest_event(conn, principal, ev)
            except ingest.Conflict as exc:
                request.state.log.update(outcome=exc.reason)
                return error(409, exc.reason, exc.detail, event_id=ev.event_id)
            request.state.log.update(outcome=result.status)
            payload = {"status": result.status, "event_id": ev.event_id,
                       "document_id": ev.document_id, "revision": ev.revision}
            if result.original_status:
                payload["original_status"] = result.original_status
            return JSONResponse(payload, status_code=200)

    @app.post("/events")
    async def post_event(request: Request):
        try:
            body = await read_body(request)
            return await run_in_threadpool(handle_event, request, body)
        except BadRequest as exc:
            return error(exc.http_status, exc.code, exc.detail)
        except psycopg.Error as exc:
            request.state.log.update(db_error=type(exc).__name__)
            return error(503, "database_unavailable",
                         "nothing was recorded; retry the same event", retryable=True)

    # ---------------- POST /answers ----------------
    def handle_answer(request: Request, body: bytes):
        with app.state.pool.connection() as conn:
            principal, denied = authenticate(conn, request, "reader")
            if denied:
                return denied
            try:
                question = parse_question(parse_json_object(body))
            except BadRequest as exc:
                request.state.log.update(rejected=exc.code)
                return error(exc.http_status, exc.code, exc.detail)
            with conn.transaction():
                result = answers.answer(conn, principal, question)
            # Log only the status and citation count: no supplier, excerpt or value.
            request.state.log.update(answer_status=result["status"],
                                     citations=len(result["citations"]))
            return JSONResponse(result, status_code=200)

    @app.post("/answers")
    async def post_answer(request: Request):
        try:
            body = await read_body(request)
            return await run_in_threadpool(handle_answer, request, body)
        except BadRequest as exc:
            return error(exc.http_status, exc.code, exc.detail)
        except psycopg.Error as exc:
            request.state.log.update(db_error=type(exc).__name__)
            return error(503, "database_unavailable", "try again", retryable=True)

    # ---------------- health ----------------
    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    def check_ready():
        with app.state.pool.connection(timeout=5) as conn:
            row = conn.execute("SELECT max(version) FROM schema_migrations").fetchone()
        return row[0] if row else None

    @app.get("/readyz")
    async def readyz():
        expected = latest_version()
        try:
            current = await run_in_threadpool(check_ready)
        except Exception as exc:  # pool timeout, DB down, table missing
            return JSONResponse({"status": "not_ready", "reason": type(exc).__name__},
                                status_code=503)
        if current != expected:
            return JSONResponse({"status": "not_ready", "reason": "migrations_pending",
                                 "db_version": current, "expected": expected}, status_code=503)
        return {"status": "ready", "db_version": current}

    return app


def app_factory() -> FastAPI:
    """Entry point for `uvicorn --factory app.main:app_factory`."""
    return create_app()
