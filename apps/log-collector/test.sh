#!/usr/bin/env bash
# End-to-end check on throwaway containers: POST -> Vector -> S3 (MinIO) -> compact -> DuckDB.
# Needs docker, curl and duckdb. Nothing outside this machine is written to.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d) || exit 1
export COMPOSE_PROJECT_NAME="log-collector-test-$$"
export S3_ENDPOINT=http://minio:9000 S3_BUCKET=logs-test S3_REGION=us-east-1
export S3_ACCESS_KEY_ID=testkey S3_SECRET_ACCESS_KEY=testsecret123
export LOG_COLLECTOR_TOKEN=test-token BATCH_SECONDS=2
# Long enough that only the runs this script starts by hand happen
export INTERVAL_SECONDS=3600 RETRY_SECONDS=3600

cat > "$work/override.yml" <<'YML'
services:
  minio:
    image: pgsty/minio:latest
    environment: {MINIO_ROOT_USER: testkey, MINIO_ROOT_PASSWORD: testsecret123}
    entrypoint: ["sh", "-c", "mkdir -p /data/logs-test && exec minio server /data"]
    ports: ["127.0.0.1::9000"]
  log-vector:
    image: !reset null
    ports: ["127.0.0.1::8686"]
  log-compact:
    image: !reset null
    ports: ["127.0.0.1::8080"]
YML
dc() { docker compose -f "$here/docker-compose.yml" -f "$work/override.yml" "$@"; }
trap 'dc down -v --remove-orphans --rmi local >/dev/null 2>&1; rm -rf "$work"' EXIT

fail=0
check() { # name expected actual
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]"; fail=1; fi
}
q() {
  duckdb -noheader -list -c "LOAD httpfs; CREATE SECRET (TYPE s3, KEY_ID 'testkey', SECRET 'testsecret123',
    ENDPOINT '127.0.0.1:$minio', USE_SSL false, URL_STYLE 'path', REGION 'us-east-1'); $1" 2>&1 | tail -1
}
files() { q "SELECT count(*) FROM glob('s3://logs-test/events/**/$1')"; }
post() { curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${3-test-token}" -d "$2" "http://127.0.0.1:$vector$1"; }
health() { curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$compact/"; }
wait_for() { # expected command...
  local want=$1 i; shift
  for i in $(seq 60); do [ "$("$@")" = "$want" ] && return 0; sleep 0.5; done
  return 1
}
compact_once() { dc exec -T "$@" log-compact bun /app/compact.ts --once > "$work/compact.log" 2>&1; }

dc build -q || exit 1
dc up -d minio log-vector >/dev/null 2>&1 || { dc logs; exit 1; }
minio=$(dc port minio 9000 | cut -d: -f2)
vector=$(dc port log-vector 8686 | cut -d: -f2)
rows="read_parquet('s3://logs-test/events/**/*.parquet')"
wait_for 200 post /probe '{"probe":1}' || { echo "vector did not start"; dc logs log-vector; exit 1; }
wait_for 1 files '*.parquet' || { echo "nothing reached the bucket"; dc logs log-vector; exit 1; }

check "wrong token is refused" 401 "$(post /claude-hooks '{"n":0}' wrong)"
check "event is accepted" 200 "$(post /claude-hooks '{"_host":"h1","session_id":"s1","n":1,"big":12345678901234567890}')"
check "array is accepted" 200 "$(post /files/ '[{"n":2},{"n":3}]')"
check "no path is accepted" 200 "$(post / '{"n":4}')"
wait_for 5 q "SELECT count(*) FROM $rows"
check "every event has a row" 5 "$(q "SELECT count(*) FROM $rows")"
check "columns" "h1|s1|1" "$(q "SELECT host, session_id, raw->>'n' FROM $rows WHERE source='claude-hooks' AND host='h1'")"
check "array becomes rows" 2 "$(q "SELECT count(*) FROM $rows WHERE source='files'")"
check "missing path is named" 1 "$(q "SELECT count(*) FROM $rows WHERE source='unknown'")"
check "collector fields stay out of raw" '["_host","big","n","session_id"]' \
  "$(q "SELECT to_json(list_sort(json_keys(raw))) FROM $rows WHERE host='h1'")"
check "received_at is now" true "$(q "SELECT bool_and(abs(epoch(now()) - epoch(received_at)) < 120) FROM $rows")"
check "partition is the day of arrival" true "$(q "SELECT bool_and(date::VARCHAR = strftime(received_at AT TIME ZONE 'UTC', '%Y-%m-%d')) FROM $rows")"

post /claude-hooks '{"n":5}' >/dev/null
wait_for 6 q "SELECT count(*) FROM $rows"
# More keys than one listing page (1000), sorted before every date
q "COPY (SELECT i, 1 AS x FROM range(1001) t(i)) TO 's3://logs-test/events/a' (FORMAT csv, PARTITION_BY (i))" >/dev/null
check "listing needs a second page" 1001 "$(files '*.csv')"
# Two runs merged the same day at once: the same rows are in two merged files
q "COPY (SELECT * EXCLUDE (date) FROM $rows LIMIT 3) TO 's3://logs-test/events/date=2026-01-02/merged-a.parquet';
   COPY (SELECT * EXCLUDE (date) FROM read_parquet('s3://logs-test/events/date=2026-01-02/merged-a.parquet')) TO 's3://logs-test/events/date=2026-01-02/merged-b.parquet';" >/dev/null
check "doubled day is set up" 6 "$(q "SELECT count(*) FROM $rows WHERE date='2026-01-02'")"

ids="SELECT md5(string_agg(id || raw, ',' ORDER BY id)) FROM $rows WHERE date<>'2026-01-02' AND source<>'heartbeat'"
before=$(q "$ids")
dc up -d log-compact >/dev/null 2>&1
compact=$(dc port log-compact 8080 | cut -d: -f2)
wait_for 200 health
check "healthy after a run that found new files" 200 "$(health)"
check "one file per day" 1 "$(q "SELECT max(n) FROM (SELECT count(*) n FROM glob('s3://logs-test/events/**/merged-*.parquet') GROUP BY regexp_extract(file, 'date=[^/]*'))")"
check "rows survive the merge" "$before" "$(q "$ids")"
check "duplicate rows are dropped" 3 "$(q "SELECT count(*) FROM $rows WHERE date='2026-01-02'")"
check "sources are removed" 0 "$(files 'date=2026-01-02/merged-[ab].parquet')"
check "columns are unchanged by the merge" "host,id,raw,received_at,session_id,source" \
  "$(q "SELECT string_agg(name, ',' ORDER BY name) FROM parquet_schema('s3://logs-test/events/date=2026-01-02/*.parquet') WHERE type IS NOT NULL")"

wait_for 1 q "SELECT count(*) FROM $rows WHERE source='heartbeat'"
check "heartbeat arrives" 1 "$(q "SELECT count(*) FROM $rows WHERE source='heartbeat'")"
compact_once; check "a run succeeds on the heartbeat of the run before" 0 $?
wait_for 2 q "SELECT count(*) FROM $rows WHERE source='heartbeat'"

dc stop log-vector >/dev/null 2>&1
compact_once; check "a run fails when the collector does not answer" 1 $?
check "and still merges what is there" 0 "$(files 'part-*')"
# Something answers 200 but nothing lands in the bucket: a collector that cannot upload
compact_once -e COLLECTOR_URL=http://127.0.0.1:8080/; check "a run fails when nothing new arrived" 1 $?
# /health turns while the process keeps running
dc start log-vector >/dev/null 2>&1
INTERVAL_SECONDS=2 RETRY_SECONDS=1 dc up -d log-compact >/dev/null 2>&1
compact=$(dc port log-compact 8080 | cut -d: -f2)
wait_for 200 health; check "health is 200 while runs succeed" 0 $?
dc stop log-vector >/dev/null 2>&1
wait_for 503 health; check "health turns 503 when they stop succeeding" 0 $?
dc up -d log-compact >/dev/null 2>&1
compact=$(dc port log-compact 8080 | cut -d: -f2)
wait_for 503 health; check "health is 503 before the first success" 0 $?
check "rows survive every run" "$before" "$(q "$ids")"

# One unreadable day: the days after it are still merged, and nothing of it is deleted
q "COPY (SELECT * FROM read_parquet('s3://logs-test/events/date=2026-01-02/*.parquet', hive_partitioning=false)) TO 's3://logs-test/events/date=2026-01-04/part-a.parquet';
   COPY (SELECT 1 AS x) TO 's3://logs-test/events/date=2026-01-03/part-bad.parquet';" >/dev/null
compact_once -e COLLECTOR_URL=http://127.0.0.1:8080/; check "a run fails on an unreadable day" 1 $?
check "the unreadable day is kept" 1 "$(files 'date=2026-01-03/part-bad.parquet')"
check "the day after it is merged" 0 "$(files 'date=2026-01-04/part-*')"
check "and keeps its rows" 3 "$(q "SELECT count(*) FROM read_parquet('s3://logs-test/events/date=2026-01-04/*.parquet')")"

[ "$fail" = 0 ] || { echo "--- compact"; cat "$work/compact.log"; dc logs --tail 20 log-compact; }
exit "$fail"
