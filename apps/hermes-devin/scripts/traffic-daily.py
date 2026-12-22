"""Daily WAN / LAN traffic summary, run by a Hermes `--no-agent` cron job and delivered to Matrix.

Reads the previous JST day from two R2 buckets: WAN samples from the Starlink dish (one row per
second, bucket starlink-monitor) and per-client LAN samples from the home router (bucket
ax73-monitor). Prints the message on stdout and always exits 0: Hermes replaces the output of a
failing script with a short failure notice, so errors are written into the message instead.
TRAFFIC_MENTION (a Matrix user ID) is put on the first line only when an anomaly is found.

Env (from $HERMES_HOME/.env): TRAFFIC_R2_ACCESS_KEY_ID / TRAFFIC_R2_SECRET_ACCESS_KEY (read-only
on the two buckets), TRAFFIC_R2_ENDPOINT, TRAFFIC_MENTION.
"""

import datetime as dt
import hashlib
import io
import os
import re
import shutil
import sys
import tempfile
import traceback
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# The Hermes venv has no parquet reader and no pip, so a pinned wheel is unpacked into the volume.
DUCKDB_WHEEL = (
    "https://files.pythonhosted.org/packages/2c/d2/65e72713f60b02d93798f012faedf364e9cbc5e6b7ef123392872f779dfe/"
    "duckdb-2.0.1-cp312-abi3-manylinux_2_26_aarch64.manylinux_2_28_aarch64.whl",
    "ba06918b64d4061bd9ed722dc10adf66f9a10f96426e2403db93a36f590ba3dc",
)
DUCKDB_DIR = Path(os.environ.get("HERMES_HOME", "/opt/data")) / "pylib" / "duckdb-2.0.1"

JST = dt.timezone(dt.timedelta(hours=9))
DAY_SEC = 86400
WAN_MIN_COVERAGE = 0.95
LAN_POLL_SEC = 60
LAN_MIN_COVERAGE = 0.90
WEEKDAYS = "月火水木金土日"

# The line was capped after about 5 TB in one billing cycle, so warn at half of that. A high speed
# alone is not an anomaly: watching video can fill the line.
CYCLE_START_DAY = 11  # the cycle turns over at 00:00 UTC
CYCLE_LIMIT_TB, CYCLE_WARN_TB = 5.0, 2.5
MONTH_DAYS = 30
PACE_DAYS = 3
SURGE_RATIO, SURGE_MIN_GB = 2.0, 10.0
# A forgotten job never goes quiet, unlike video or downloads, so look at the quietest hour of the day.
CONSTANT_MBPS = 1.0
CONSTANT_RATIO = 3.0
HOUR_MIN_COVERAGE, MIN_HOURS = 0.8, 20
SILENT_MBPS, SILENT_SEC = 0.05, 600

# The router reports these instead of a real name for some polls, even for devices that have one.
GENERIC_HOSTS = ("", "network device", "UNKNOWN")
PROXMOX_OUI = "BC-24-11"


def load_duckdb():
    if not (DUCKDB_DIR / "duckdb").is_dir():
        url, sha = DUCKDB_WHEEL
        data = urllib.request.urlopen(url, timeout=300).read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise RuntimeError("duckdb wheel sha256 mismatch")
        tmp = DUCKDB_DIR.with_name(DUCKDB_DIR.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        zipfile.ZipFile(io.BytesIO(data)).extractall(tmp)
        tmp.rename(DUCKDB_DIR)
    sys.path.insert(0, str(DUCKDB_DIR))
    import duckdb

    return duckdb


def s3_client():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=os.environ["TRAFFIC_R2_ENDPOINT"],
        aws_access_key_id=os.environ["TRAFFIC_R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["TRAFFIC_R2_SECRET_ACCESS_KEY"],
        region_name="auto",
    )


def fetch(s3, bucket, start, end, dest):
    """Download the hourly parquet files (keyed by UTC hour) that overlap [start, end)."""
    dest.mkdir(parents=True, exist_ok=True)
    hour = start.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    keys = []
    while hour < end:
        keys.append(hour.strftime("samples/%Y/%m/%d/%H.parquet"))
        hour += dt.timedelta(hours=1)

    def get(key):
        try:
            s3.download_file(bucket, key, str(dest / key.replace("/", "_")))
            return 1
        except s3.exceptions.ClientError as e:
            if e.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey"):
                raise
            return 0

    # botocore keeps 10 connections by default.
    with ThreadPoolExecutor(10) as pool:
        return sum(pool.map(get, keys))


def cycle_start_of(day_end):
    """Start of the billing cycle that contains the last moment of the reported day."""
    last = (day_end - dt.timedelta(seconds=1)).astimezone(dt.timezone.utc)
    start = last.replace(day=CYCLE_START_DAY, hour=0, minute=0, second=0, microsecond=0)
    if last < start:
        start = (start.replace(day=1) - dt.timedelta(days=1)).replace(day=CYCLE_START_DAY)
    return start


def hhmm(ts):
    return dt.datetime.fromtimestamp(ts, JST).strftime("%H:%M")


def silence(db, table, value, limit, t0, interval):
    """Longest (start, end) below `limit`, if it lasts SILENT_SEC. Traffic or a missing sample ends a run."""
    rows = db.execute(
        f"SELECT ts, sum({value}) < {limit} FROM {table} WHERE ts >= {t0} AND ts < {t0 + DAY_SEC} GROUP BY ts ORDER BY ts"
    ).fetchall()
    best = run = None
    for ts, silent in rows:
        if not silent:
            run = None
            continue
        run = (run[0], ts + interval) if run and ts - run[1] <= interval else (ts, ts + interval)
        if best is None or run[1] - run[0] > best[1] - best[0]:
            best = run
    return best if best and best[1] - best[0] >= SILENT_SEC else None


def gap_text(db, table, t0):
    seen = [r[0] for r in db.execute(
        f"SELECT DISTINCT ts FROM {table} WHERE ts >= {t0} AND ts < {t0 + DAY_SEC} ORDER BY ts").fetchall()]
    edges = [t0, *seen, t0 + DAY_SEC]
    a, b = max(zip(edges, edges[1:]), key=lambda p: p[1] - p[0])
    return f"最長の欠け {hhmm(a)}〜{hhmm(b)}"


def safe_name(host):
    # Hostnames come from LAN devices (guest Wi-Fi included): keep them from forming mentions or lines.
    return re.sub(r"[^\w.-]", "_", host)[:40]


def label(dev):
    # A generic name covers dozens of devices, so show the address instead.
    if dev["host"] not in GENERIC_HOSTS:
        return safe_name(dev["host"])
    pve = "(PVE の CT/VM)" if (dev["mac"] or "").startswith(PROXMOX_OUI) else ""
    return safe_name(dev["ip"] or dev["mac"] or "?") + pve


def devices(db, t0):
    """Per MAC: GB on the day and the day before, and Mbps in its quietest hour of the day.

    Hours the router was barely polled are left out, and a device missing from any other hour was quiet.
    """
    generic = ", ".join(f"'{h}'" for h in GENERIC_HOSTS)
    rows = db.execute(
        f"""
        WITH l AS (
          SELECT *, (ts - {t0 - DAY_SEC}) // 3600 AS h FROM lan WHERE ts >= {t0 - DAY_SEC} AND ts < {t0 + DAY_SEC}
        ), polled AS (
          SELECT h, count(DISTINCT ts) * {LAN_POLL_SEC} AS secs FROM l GROUP BY h
          HAVING h >= 24 AND secs >= {HOUR_MIN_COVERAGE * 3600}
        ), v AS (
          SELECT mac, coalesce(sum(b) FILTER (WHERE h >= 24), 0) / 1e9 AS gb,
                 coalesce(sum(b) FILTER (WHERE h < 24), 0) / 1e9 AS prev_gb,
                 CASE WHEN count(secs) = (SELECT count(*) FROM polled) AND count(secs) >= {MIN_HOURS}
                      THEN min(b * 8 / secs / 1e6) ELSE 0 END AS floor_mbps
          FROM (SELECT mac, h, sum(delta_bytes) AS b FROM l GROUP BY ALL) LEFT JOIN polled USING (h) GROUP BY mac
        ), n AS (
          SELECT mac, coalesce(mode(hostname) FILTER (WHERE hostname NOT IN ({generic})), '') AS host,
                 mode(ip) AS ip FROM lan GROUP BY mac
        )
        SELECT mac, host, ip, gb, prev_gb, floor_mbps FROM v JOIN n USING (mac) ORDER BY gb DESC
        """
    ).fetchall()
    return [dict(zip(("mac", "host", "ip", "gb", "prev_gb", "floor"), r)) for r in rows]


def wan_section(db, day_start, anomalies, devs, prev_lan_ok):
    t0 = int(day_start.timestamp())
    cycle_start = cycle_start_of(day_start + dt.timedelta(days=1))
    c0 = int(cycle_start.timestamp())
    # Offset by whole days so `//` never sees a negative (DuckDB truncates toward zero).
    lo = t0 - 40 * DAY_SEC
    days = {d - 40: (n / DAY_SEC, down, up) for d, n, down, up in db.execute(
        f"""SELECT (ts - {lo}) // {DAY_SEC}, count(*), sum(down_bps) / 8e9, sum(up_bps) / 8e9
            FROM wan WHERE ts >= {lo} AND ts < {t0 + DAY_SEC} GROUP BY 1""").fetchall()}
    if 0 not in days:
        anomalies.append("計測が止まっている: WAN (Starlink) の記録が 1 件もない")
        return ["WAN (Starlink): データなし"]
    coverage, down, up = days[0]
    total = down + up
    full = {d: v[1] + v[2] for d, v in days.items() if v[0] >= WAN_MIN_COVERAGE}
    prev = full.get(-1)

    pace_days = [full[d] for d in sorted(full)[-PACE_DAYS:]]
    per_day = sum(pace_days) / len(pace_days) if pace_days else None
    if per_day is not None and per_day * MONTH_DAYS / 1e3 >= CYCLE_WARN_TB:
        anomalies.append(
            f"使いすぎのペース: 1 日 {per_day:.0f} GB。1 か月続くと約 {per_day * MONTH_DAYS / 1e3:.1f} TB"
            f" (約 {CYCLE_LIMIT_TB:.0f} TB で制限がかかった)")

    first, used, used_before = db.execute(
        f"""SELECT min(ts), sum(down_bps + up_bps) / 8e12,
                   coalesce(sum(down_bps + up_bps) FILTER (WHERE ts < {t0}), 0) / 8e12
            FROM wan WHERE ts >= {c0} AND ts < {t0 + DAY_SEC}""").fetchone()
    # A cycle whose beginning was not recorded would show a total that is far too low.
    known = first is not None and first - c0 < 3600
    since = f"{cycle_start.astimezone(JST):%-m/%-d}"
    if known and used_before < CYCLE_WARN_TB <= used:
        anomalies.append(
            f"{since} の更新からの累計が {used:.1f} TB になった (約 {CYCLE_LIMIT_TB:.0f} TB で制限がかかった)")

    if prev is not None and total >= prev * SURGE_RATIO and total - prev >= SURGE_MIN_GB:
        line = f"前日より大幅に多い: {prev:.1f} GB → {total:.1f} GB"
        grown = sorted((d for d in devs if d["gb"] - d["prev_gb"] >= 1), key=lambda d: d["prev_gb"] - d["gb"])[:3]
        if grown and prev_lan_ok:
            line += "。増えた端末: " + " / ".join(f"{label(d)} +{d['gb'] - d['prev_gb']:.1f} GB" for d in grown)
        anomalies.append(line)

    hourly = db.execute(
        f"""SELECT (ts - {t0 - DAY_SEC}) // 3600 AS h, avg(down_bps + up_bps) / 1e6 FROM wan
            WHERE ts >= {t0 - DAY_SEC} AND ts < {t0 + DAY_SEC} GROUP BY 1
            HAVING count(*) >= {HOUR_MIN_COVERAGE * 3600}""").fetchall()
    today = [(m, h - 24) for h, m in hourly if h >= 24]
    floor, quiet_h = min(today, default=(0, None))
    prev_floor = min((m for h, m in hourly if h < 24), default=None) if prev is not None else None
    # A missing hour may have been the quiet one, so only a complete day can count as never quiet.
    if len(today) == 24 and prev_floor is not None and floor >= max(CONSTANT_MBPS, prev_floor * CONSTANT_RATIO):
        anomalies.append(
            f"回線が一日中静かにならない: 一番静かな {quiet_h} 時台でも平均 {floor:.1f} Mbps (前日は {prev_floor:.1f} Mbps)")

    run = silence(db, "wan", "down_bps + up_bps", SILENT_MBPS * 1e6, t0, 1)
    if run:
        anomalies.append(f"通信がほぼゼロ: WAN (Starlink) {hhmm(run[0])}〜{hhmm(run[1])}")
    if coverage < WAN_MIN_COVERAGE:
        anomalies.append(f"計測が止まっていた: WAN (Starlink) は 1 日の {coverage:.0%} しか記録がない ({gap_text(db, 'wan', t0)})")

    out = [f"WAN (Starlink): {total:.1f} GB (↓{down:.1f} / ↑{up:.1f})" + (f" / 前日 {prev:.1f} GB" if prev is not None else "")]
    if per_day is not None:
        out.append(f"・ペース: 1 日 {per_day:.0f} GB → 1 か月続くと約 {per_day * MONTH_DAYS / 1e3:.1f} TB")
    if known:
        out.append(f"・{since} の更新からの累計: {used:.2f} TB")
    if quiet_h is not None:
        out.append(f"・一番静かな時間: {quiet_h} 時台 平均 {floor:.1f} Mbps")
    return out


def lan_section(db, day_start, anomalies, devs):
    t0 = int(day_start.timestamp())
    polls = db.execute(f"SELECT count(DISTINCT ts) FROM lan WHERE ts >= {t0} AND ts < {t0 + DAY_SEC}").fetchone()[0]
    if not polls:
        anomalies.append("計測が止まっている: LAN (AX73) の記録が 1 件もない")
        return ["LAN (AX73): データなし"]
    for d in devs:
        if d["floor"] >= CONSTANT_MBPS:
            anomalies.append(
                f"一日中流し続けている端末: {label(d)} が 1 日 {d['gb']:.1f} GB (一番静かな 1 時間でも平均 {d['floor']:.1f} Mbps)")
    run = silence(db, "lan", "delta_bytes", 1, t0, LAN_POLL_SEC)
    if run:
        anomalies.append(f"通信がゼロ: LAN (AX73) の全端末 {hhmm(run[0])}〜{hhmm(run[1])}")
    coverage = polls / (DAY_SEC / LAN_POLL_SEC)
    if coverage < LAN_MIN_COVERAGE:
        anomalies.append(f"計測が止まっていた: LAN (AX73) は 1 日の {coverage:.0%} しか記録がない ({gap_text(db, 'lan', t0)})")
    top = [d for d in devs if d["gb"] > 0][:5]
    return [
        f"LAN (AX73): {sum(d['gb'] for d in devs):.1f} GB",
        "・上位: " + " / ".join(f"{label(d)} {d['gb']:.1f} GB" for d in top),
    ]


def report(db, day_start, have):
    """Build (anomalies, body) from the `wan` / `lan` tables; `have` names the ones that were loaded."""
    t0 = int(day_start.timestamp())
    anomalies, body, devs, prev_lan_ok = [], [], [], False
    if "lan" in have:
        devs = devices(db, t0)
        prev = db.execute(f"SELECT count(DISTINCT ts) FROM lan WHERE ts >= {t0 - DAY_SEC} AND ts < {t0}").fetchone()[0]
        prev_lan_ok = prev / (DAY_SEC / LAN_POLL_SEC) >= LAN_MIN_COVERAGE
    if "wan" in have:
        body += wan_section(db, day_start, anomalies, devs, prev_lan_ok)
    if "lan" in have:
        body += lan_section(db, day_start, anomalies, devs)
    return anomalies, body


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    day = dt.date.fromisoformat(arg) if arg else dt.datetime.now(JST).date() - dt.timedelta(days=1)
    day_start = dt.datetime.combine(day, dt.time(), JST)
    day_end = day_start + dt.timedelta(days=1)
    anomalies, body = [], []

    try:
        duckdb = load_duckdb()
        s3 = s3_client()
        db = duckdb.connect()
        have = set()
        with tempfile.TemporaryDirectory() as tmp:
            for name, bucket, since in (
                ("wan", "starlink-monitor", min(cycle_start_of(day_end), day_start - dt.timedelta(days=2 * PACE_DAYS))),
                ("lan", "ax73-monitor", day_start - dt.timedelta(days=1)),
            ):
                try:
                    dest = Path(tmp) / name
                    if fetch(s3, bucket, since, day_end, dest):
                        db.execute(f"CREATE TABLE {name} AS SELECT * FROM read_parquet(?)", [str(dest / "*.parquet")])
                        have.add(name)
                    else:
                        anomalies.append(f"計測が止まっている: {bucket} のファイルが 1 つもない")
                except Exception as e:
                    anomalies.append(f"{bucket} を読めない: {type(e).__name__}: {e}")
                    traceback.print_exc(file=sys.stderr)
        found, body = report(db, day_start, have)
        anomalies += found
    except Exception as e:
        anomalies.append(f"集計に失敗: {type(e).__name__}: {e}")
        traceback.print_exc(file=sys.stderr)

    title = f"通信量 {day.month}/{day.day} ({WEEKDAYS[day.weekday()]})"
    if anomalies:
        mention = os.environ.get("TRAFFIC_MENTION", "")
        head = [f"⚠️ {mention} {title}: 異常あり".replace("  ", " ")] + [f"・{a}" for a in anomalies]
    else:
        head = [f"✅ {title}: 異常なし"]
    print("\n".join(head + [""] + body))


if __name__ == "__main__":
    main()
