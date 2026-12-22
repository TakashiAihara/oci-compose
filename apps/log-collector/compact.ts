import { S3Client } from "bun";
import { mkdir, rm } from "node:fs/promises";

const spill = "/tmp/compact";

const required = (name: string) => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set`);
  return value;
};

const seconds = (name: string) => {
  const value = Number(required(name));
  if (!(value > 0 && value < Infinity)) throw new Error(`${name} must be a positive number`);
  return value;
};

const httpUrl = (name: string) => {
  const value = required(name);
  if (!URL.canParse(value) || !/^https?:$/.test(new URL(value).protocol)) throw new Error(`${name} must be an http(s) URL`);
  return new URL(value);
};

const endpoint = httpUrl("S3_ENDPOINT");
const bucket = required("S3_BUCKET");
const region = required("S3_REGION");
const accessKeyId = required("S3_ACCESS_KEY_ID");
const secretAccessKey = required("S3_SECRET_ACCESS_KEY");
const token = required("LOG_COLLECTOR_TOKEN");
// fetch quotes a header value it rejects in its error, so reject it here without quoting it
if (!/^[\x20-\x7e]+$/.test(token)) throw new Error("LOG_COLLECTOR_TOKEN has characters a header cannot carry");
const collector = httpUrl("COLLECTOR_URL");
const interval = seconds("INTERVAL_SECONDS");
const retry = seconds("RETRY_SECONDS");

const s3 = new S3Client({ endpoint: endpoint.origin, bucket, region, accessKeyId, secretAccessKey });

const redact = (text: string) =>
  [accessKeyId, secretAccessKey, token].reduce((out, secret) => out.replaceAll(secret, () => "***"), text);

const reason = (error: unknown) => redact(String(error)).replace(/\s+/g, () => " ").trim();

async function beat() {
  const response = await fetch(collector, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ _host: "log-compact" }),
    // A redirect is a failure: the token goes to the configured address only
    redirect: "manual",
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
}

async function listDays() {
  const days = new Map<string, string[]>();
  let continuationToken: string | undefined;

  do {
    const page = await s3.list({ prefix: "events/", continuationToken });
    for (const { key } of page.contents ?? []) {
      const date = key.match(/^events\/date=(\d{4}-\d{2}-\d{2})\/[^/]+\.parquet$/)?.[1];
      if (!date) continue;
      const keys = days.get(date);
      if (keys) keys.push(key);
      else days.set(date, [key]);
    }
    if (page.isTruncated && !page.nextContinuationToken) throw new Error("truncated listing without a continuation token");
    continuationToken = page.isTruncated ? page.nextContinuationToken : undefined;
  } while (continuationToken);

  return days;
}

const literal = (text: string) => `'${text.replaceAll("'", () => "''")}'`;
const object = (key: string) => literal(`s3://${bucket}/${key}`);
const readParquet = (keys: string[], options = "filename = false") =>
  `read_parquet([${keys.map(object).join(", ")}], hive_partitioning = false, union_by_name = true, ${options})`;

async function merge(date: string, keys: string[]) {
  const output = `events/date=${date}/merged-${crypto.randomUUID()}.parquet`;
  const temp = `${spill}/${crypto.randomUUID()}`;
  await mkdir(spill, { recursive: true });
  const source = readParquet(keys, "filename = true, file_row_number = true");
  // NOTE: no sort and a byte limit on row groups, because raw can be tens of KB per row. In a 1 GB container
  // DuckDB 2.0.1 merged 960 MB of 20 KB rows this way, and ran out of memory when it sorted them
  const sql = `
LOAD httpfs;
SET memory_limit = '600MB';
SET temp_directory = ${literal(temp)};
SET threads = 1;
SET preserve_insertion_order = false;
CREATE SECRET (TYPE s3, KEY_ID getenv('S3_ACCESS_KEY_ID'), SECRET getenv('S3_SECRET_ACCESS_KEY'),
  REGION getenv('S3_REGION'), ENDPOINT ${literal(endpoint.host)}, USE_SSL ${endpoint.protocol === "https:"}, URL_STYLE 'path');
COPY (
  SELECT * EXCLUDE (filename, file_row_number) FROM ${source}
  WHERE {f: filename, r: file_row_number} IN (SELECT min({f: filename, r: file_row_number}) FROM ${source} GROUP BY id)
) TO ${object(output)} (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE_BYTES '64MB');
SELECT (SELECT count(*) FROM ${readParquet([output])}), (SELECT count(DISTINCT id) FROM ${readParquet(keys)});
`;

  try {
    const duckdb = Bun.spawn(["duckdb", "-bail", "-noheader", "-list"], {
      stdin: Buffer.from(sql),
      stdout: "pipe",
      stderr: "pipe",
      env: {
        PATH: required("PATH"),
        HOME: required("HOME"),
        S3_REGION: region,
        S3_ACCESS_KEY_ID: accessKeyId,
        S3_SECRET_ACCESS_KEY: secretAccessKey,
      },
      timeout: 20 * 60_000,
      killSignal: "SIGKILL",
    });
    const [stdout, stderr, code] = await Promise.all([
      new Response(duckdb.stdout).text(),
      new Response(duckdb.stderr).text(),
      duckdb.exited,
    ]);
    if (code !== 0) throw new Error(`duckdb exited with ${code}: ${stderr}`);

    const [, rows, ids] = stdout.match(/(\d+)\|(\d+)\s*$/) ?? [];
    if (!rows || rows !== ids) throw new Error(`merged file has ${rows} rows for ${ids} ids`);

  } catch (error) {
    // Left in place, every retry would add one more copy of the day
    await s3.delete(output).catch(() => {});
    throw error;
  } finally {
    // A killed DuckDB leaves its spill files behind
    await rm(temp, { recursive: true, force: true });
  }

  for (const key of keys) await s3.delete(key);
  console.log(`merged date=${date} files=${keys.length}`);
}

async function run() {
  const failures: string[] = [];
  await beat().catch((error) => failures.push(`heartbeat: ${reason(error)}`));

  const days = await listDays().catch((error) => {
    throw new Error([...failures, `list: ${reason(error)}`].join("; "));
  });

  let arrived = false;
  for (const [date, keys] of days) {
    const hasPart = keys.some((key) => key.includes("/part-"));
    arrived ||= hasPart;
    if (hasPart || keys.length > 1) {
      await merge(date, keys).catch((error) => failures.push(`date=${date}: ${reason(error)}`));
    }
  }

  if (!arrived) failures.push("nothing arrived since the previous run");
  if (failures.length) throw new Error(failures.join("; "));
}

let lastFailure = "no run has succeeded yet";

const attempt = () =>
  run().then(
    () => true,
    (error) => {
      lastFailure = reason(error);
      console.error(`run failed: ${lastFailure}`);
      return false;
    },
  );

if (process.argv.includes("--once")) process.exit((await attempt()) ? 0 : 1);

// A run that was killed could not remove its spill files
await rm(spill, { recursive: true, force: true });

let lastSuccess: number | undefined;
Bun.serve({
  port: 8080,
  fetch: (request) => {
    // A 200 here for anything else would tell a misrouted sender that its event was stored
    if (request.method !== "GET" || !/^\/(health)?$/.test(new URL(request.url).pathname)) return new Response("not found", { status: 404 });

    return lastSuccess !== undefined && performance.now() - lastSuccess <= 2.5 * interval * 1000
      ? new Response("ok")
      : new Response(`stale: ${lastFailure}`, { status: 503 });
  },
});

while (true) {
  const ok = await attempt();
  if (ok) lastSuccess = performance.now();
  await Bun.sleep((ok ? interval : retry) * 1000);
}
