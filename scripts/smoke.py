"""Post-deploy smoke check against a running service.

    python -m scripts.smoke --base-url https://<host> --credentials .secrets/credentials.json

1. /readyz must be 200, which proves the app can query Neon and migrations are current.
2. An authenticated /answers call must return 200 with a valid status. This is a real
   read from the `documents` table through the app's pooled connection.
3. A reader token must be refused on /events (403).
Prints statuses only, never tokens or evidence text.
"""
from __future__ import annotations

import argparse
import json
import sys

import httpx

VALID = {"answered", "insufficient_evidence", "conflicting_evidence"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--credentials", default=".secrets/credentials.json")
    parser.add_argument("--reader", default="alder_ops_reader")
    args = parser.parse_args()
    tokens = json.load(open(args.credentials))
    ok = True
    with httpx.Client(base_url=args.base_url, timeout=30) as c:
        r = c.get("/readyz")
        print("readyz        ", r.status_code, r.json())
        ok &= r.status_code == 200

        r = c.post("/answers", headers={"Authorization": f"Bearer {tokens[args.reader]}"},
                   json={"supplier": "Kite Bearings", "question": "What are the payment terms?"})
        status = r.json().get("status") if r.status_code == 200 else r.text[:100]
        print("answers       ", r.status_code, status)
        ok &= r.status_code == 200 and status in VALID

        r = c.post("/events", headers={"Authorization": f"Bearer {tokens[args.reader]}"}, json={})
        print("reader->events", r.status_code, "(expect 403)")
        ok &= r.status_code == 403
    print("SMOKE", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
