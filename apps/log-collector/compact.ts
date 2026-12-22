import { S3Client } from "bun";
import { rm } from "node:fs/promises";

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
const readParquet = (keys: string[]) =>
  `read_parquet([${keys.map(object).join(", ")}], hive_partitioning = false, union_by_name = true)`;

async function merge(date: string, keys: string[]) {
  const output = `events/date=${date}/merged-${crypto.randomUUID()}.parquet`;
  const temp = `/tmp/compact-${crypto.randomUUID()}`;
  // NOTE: with one thread, DuckDB 2.0.1 in a 1 GB container merged a day with 2.6 GB of raw; with two it ran out of memory
  const sql = `
LOAD httpfs;
SET memory_limit = '600MB';
SET temp_directory = ${literal(temp)};
SET threads = 1;
CREATE SECRET (TYPE s3, KEY_ID getenv('S3_ACCESS_KEY_ID'), SECRET getenv('S3_SECRET_ACCESS_KEY'),
  REGION getenv('S3_REGION'), ENDPOINT ${literal(endpoint.host)}, USE_SSL ${endpoint.protocol === "https:"}, URL_STYLE 'path');
COPY (SELECT * FROM ${readParquet(keys)} QUALIFY row_number() OVER (PARTITION BY id) = 1 ORDER BY received_at)
  TO ${object(output)} (FORMAT parquet, COMPRESSION zstd);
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

const attempt = () =>
  run().then(
    () => true,
    (error) => {
      console.error(`run failed: ${reason(error)}`);
      return false;
    },
  );

if (process.argv.includes("--once")) process.exit((await attempt()) ? 0 : 1);

let lastSuccess: number | undefined;
Bun.serve({
  port: 8080,
  fetch: () =>
    lastSuccess !== undefined && performance.now() - lastSuccess <= 2.5 * interval * 1000
      ? new Response("ok")
      : new Response("stale", { status: 503 }),
});

while (true) {
  const ok = await attempt();
  if (ok) lastSuccess = performance.now();
  await Bun.sleep((ok ? interval : retry) * 1000);
}
