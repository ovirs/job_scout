#!/usr/bin/env bash
# Throwaway #270 stack. Only the API and a private snapshot copy, never a worker.
set -eu
cd "$(dirname "$0")"
export COMPOSE_PROJECT_NAME=scout270layouts API_PORT=8370 API_URL=http://127.0.0.1:8370
export COMPOSE_FILE=../../compose.yaml
if [ ! -x node_modules/.bin/vite ]; then npm ci; fi
docker compose up -d --wait db
if [ -z "$(docker compose exec -T db psql -U job_scout -Atc "select to_regclass('public.job_postings')")" ]; then
  docker compose exec -T db pg_restore --exit-on-error --no-owner --no-privileges \
    -U job_scout -d job_scout < "${SCOUT_SNAPSHOT:-$HOME/Code/personal/job_scout-data/seed/seed.dump}"
fi
docker compose up -d --build api
curl --retry 15 --retry-delay 1 --retry-connrefused -fs "$API_URL/api/setup" >/dev/null
id=$(curl -fsS "$API_URL/api/prototype/examples" | node -pe 'const x=JSON.parse(require("fs").readFileSync(0)); x.review ?? x.fallback')
echo "Posting prototype → http://127.0.0.1:5370/?variant=A#/job-postings/$id"
if curl -fs "http://127.0.0.1:5370/api/prototype/examples" >/dev/null; then exit 0; fi
export VITE_POSTING_PROTOTYPE=1
exec node_modules/.bin/vite --host 127.0.0.1 --port 5370 --strictPort
