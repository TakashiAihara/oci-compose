# log-collector

Receives logs over HTTP and keeps them in Cloudflare R2, where DuckDB reads them.

```mermaid
flowchart LR
  S[sender] -->|POST JSON| V[Vector]
  V -->|part file every 5 minutes| R[(R2 bucket)]
  C[compact] -->|hourly: one file per day| R
  D[DuckDB] --> R
```

## Sending

- `POST https://logs.takashiaihara.site/<source>` with `Authorization: Bearer <token>`. Each line of the body is one event, so send JSON without line breaks inside it (with curl, `--data-binary`)
- `<source>` names where the log comes from (`claude-hooks`, `devin`, ...). A sender needs no code change to be told apart, only its URL
- 200 means the event was accepted by Vector. It reaches R2 within about 5 minutes

## Columns

| Column | Content |
|---|---|
| `id` | Unique per event |
| `received_at` | When Vector received it. The time inside the event stays in `raw` |
| `source` | The URL path |
| `host` | `_host` of the event, empty if absent |
| `session_id` | `session_id` of the event, empty if absent |
| `raw` | The line as sent. A line that is not a JSON object is stored as `{"message": "<line>"}` |

- `date` (the UTC day of arrival) comes from the directory name. Filter on it to read only those days

## Retention

- A bucket lifecycle rule deletes files under `events/` 365 days after they were written. It is set on the bucket, not in this directory

## Searching

```bash
inf-run --only CLOUDFLARE_ACCESS_KEY_ID,CLOUDFLARE_ACCESS_KEY,CLOUDFLARE_ACCOUNT_ID -- bash -s <<'SH'
duckdb -bail -c "
INSTALL httpfs; LOAD httpfs;
CREATE SECRET (TYPE r2, KEY_ID getenv('CLOUDFLARE_ACCESS_KEY_ID'), SECRET getenv('CLOUDFLARE_ACCESS_KEY'),
  ACCOUNT_ID getenv('CLOUDFLARE_ACCOUNT_ID'), REGION 'auto');
SELECT source, host, count(*) AS n, max(received_at) AS latest
FROM read_parquet('r2://logs/events/**/*.parquet', hive_partitioning = true)
WHERE date >= current_date - 1
GROUP BY ALL ORDER BY n DESC;"
SH
```

- While a day is being merged, its rows can appear twice for a moment. Use `count(DISTINCT id)` where that matters

## Monitoring

- `https://logs.takashiaihara.site/health` answers 200 while merging works, and 503 otherwise
- Each merge run sends a `heartbeat` event through the whole path, and the next run fails if nothing arrived. A collector that accepts events but cannot upload them turns `/health` to 503 too

## Settings (Coolify)

- Secrets: `S3_ENDPOINT`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` (a token limited to this bucket), `LOG_COLLECTOR_TOKEN`
- Both images are built here, so turn on `use_build_secrets` and turn off `inject_build_args_to_dockerfile`. Otherwise the secrets end up in the build arguments

## Test

```bash
bash apps/log-collector/test.sh
```

Runs everything on throwaway containers with MinIO in place of R2. It needs docker, curl and duckdb.
