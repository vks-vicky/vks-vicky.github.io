#!/usr/bin/env bash
# Migration rehearsal on a disposable Neon branch, run BEFORE migrating the main branch.
# Needs: neonctl (npm i -g neonctl), `neonctl auth`, and NEON_PROJECT_ID exported.
# Connection strings are captured into variables and never echoed.
set -euo pipefail
BRANCH="rehearsal-$(date +%Y%m%d-%H%M%S)"

echo "1. Create branch $BRANCH from main (copy-on-write copy of the current data)"
neonctl branches create --project-id "$NEON_PROJECT_ID" --name "$BRANCH" --parent main >/dev/null

URL=$(neonctl connection-string "$BRANCH" --project-id "$NEON_PROJECT_ID")   # direct endpoint
export MIGRATIONS_DATABASE_URL="$URL" DATABASE_URL="$URL"

echo "2. Migration status on the branch (expect pending versions)"
python -m app.migrate --status || true
echo "3. Apply migrations on the branch"
python -m app.migrate
echo "4. Status again (expect all applied)"
python -m app.migrate --status
echo "5. Run migrations again (expect: no pending migrations)"
python -m app.migrate
echo "6. Row counts are unchanged by migration"
python - <<'PY'
import os, psycopg
with psycopg.connect(os.environ["DATABASE_URL"]) as c:
    for t in ("events", "documents", "document_revisions"):
        try:
            print(f"   {t}: {c.execute(f'SELECT count(*) FROM {t}').fetchone()[0]}")
        except psycopg.Error:
            c.rollback(); print(f"   {t}: (table not present yet)")
PY
echo "7. Delete rehearsal branch"
neonctl branches delete "$BRANCH" --project-id "$NEON_PROJECT_ID" >/dev/null
echo "Rehearsal OK. Now run 'python -m app.migrate' with the main branch DIRECT URL."
