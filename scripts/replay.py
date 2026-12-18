"""Replay fixtures/events.jsonl in file order, one HTTP request per line.

    python -m scripts.replay --base-url http://localhost:8000 \
        --credentials .secrets/credentials.json --file fixtures/events.jsonl

Only `event` is sent, using the token of the line's `feed` identity. Expected 4xx/409
responses are printed and the replay carries on. The exit code is 1 only for
transport errors or 5xx responses.
"""
from __future__ import annotations

import argparse
import json
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--credentials", default=".secrets/credentials.json")
    parser.add_argument("--file", default="fixtures/events.jsonl")
    args = parser.parse_args()

    with open(args.credentials) as fh:
        tokens = json.load(fh)

    hard_failures = 0
    print(f"{'line':>4}  {'feed':12s} {'event_id':9s} {'http':>4}  status")
    with httpx.Client(base_url=args.base_url, timeout=30) as client, open(args.file) as fh:
        for lineno, raw in enumerate(fh, start=1):
            if not raw.strip():
                continue
            line = json.loads(raw)
            feed, event = line["feed"], line["event"]
            try:
                resp = client.post("/events", json=event,
                                   headers={"Authorization": f"Bearer {tokens[feed]}"})
            except httpx.HTTPError as exc:
                print(f"{lineno:>4}  {feed:12s} {event.get('event_id', '?'):9s}  ERR  {type(exc).__name__}")
                hard_failures += 1
                continue
            body = resp.json()
            status = body.get("status") or body.get("error")
            if body.get("original_status"):
                status += f" (originally {body['original_status']})"
            print(f"{lineno:>4}  {feed:12s} {event.get('event_id', '?'):9s} {resp.status_code:>4}  {status}")
            if resp.status_code >= 500:
                hard_failures += 1
    return 1 if hard_failures else 0


if __name__ == "__main__":
    sys.exit(main())
