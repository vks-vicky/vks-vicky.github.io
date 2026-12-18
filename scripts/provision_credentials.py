"""Issue demo credentials and write them to a git-ignored file (mode 600).

    python -m scripts.provision_credentials --out .secrets/credentials.json

Tokens are printed nowhere. Share the file privately; never commit or screenshot it.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from app.config import migrations_database_url
from app.db import connect
from app.provisioning import DEMO_IDENTITIES, provision


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=".secrets/credentials.json")
    args = parser.parse_args()

    with connect(migrations_database_url()) as conn:
        tokens = provision(conn)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(tokens, fh, indent=2)
    print(f"wrote {len(tokens)} credentials to {out} (tokens not shown)")
    for identity, company, role, scope in DEMO_IDENTITIES:
        print(f"  {identity:22s} company={company} role={role} scope={scope or '-'}")


if __name__ == "__main__":
    main()
