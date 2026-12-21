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
BASELINE_DAYS = 7
# Same thresholds as the starlink-monitor ntfy alerts (down + up), but on fixed windows, not sliding.
CRIT_MBPS, CRIT_WINDOW = 20, 300
WARN_MBPS, WARN_WINDOW = 10, 900
WAN_MIN_COVERAGE = 0.95
LAN_POLL_SEC = 60
LAN_MIN_COVERAGE = 0.90
SURGE_RATIO, SURGE_MIN_GB = 1.5, 5.0
WEEKDAYS = "月火水木金土日"
# The router reports these instead of a real name for some polls, even for devices that have one.
GENERIC_HOSTS = "'', 'network device', 'UNKNOWN'"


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
    n = 0
    while hour < end:
        key = hour.strftime("samples/%Y/%m/%d/%H.parquet")
        try:
            s3.download_file(bucket, key, str(dest / key.replace("/", "_")))
            n += 1
        except s3.exceptions.ClientError as e:
            if e.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey"):
                raise
        hour += dt.timedelta(hours=1)
    return n


def wan_section(db, files, day_start, anomalies):
    t0 = int(day_start.timestamp())
    # Offset from the earliest day so `//` never sees a negative (DuckDB truncates toward zero).
    lo = t0 - BASELINE_DAYS * DAY_SEC
    rows = db.execute(
        f"""
        SELECT (ts - {lo}) // {DAY_SEC} - {BASELINE_DAYS} AS d, count(*) AS n,
               sum(down_bps) / 8e9 AS down_gb, sum(up_bps) / 8e9 AS up_gb
        FROM read_parquet(?) WHERE ts >= {lo} AND ts < {t0 + DAY_SEC}
        GROUP BY 1 ORDER BY 1
        """,
        [files],
    ).fetchall()
    days = {int(d): (n, dn + up, dn, up) for d, n, dn, up in rows}
    if 0 not in days:
        anomalies.append("WAN のデータが 1 件もない")
        return ["WAN (Starlink): データなし"]

    n, total, down, up = days[0]
    coverage = n / DAY_SEC
    prior = [v[1] for d, v in days.items() if d < 0 and v[0] / DAY_SEC >= WAN_MIN_COVERAGE]
    base = sum(prior) / len(prior) if len(prior) >= 3 else None

    def windows(sec, mbps):
        return db.execute(
            f"""
            SELECT count(*), coalesce(max(avg_mbps), 0) FROM (
              SELECT (ts - {t0}) // {sec} AS w, sum(down_bps + up_bps) / {sec} / 1e6 AS avg_mbps
              FROM read_parquet(?) WHERE ts >= {t0} AND ts < {t0 + DAY_SEC} GROUP BY 1)
            WHERE avg_mbps > {mbps}
            """,
            [files],
        ).fetchone()

    crit_n, crit_max = windows(CRIT_WINDOW, CRIT_MBPS)
    warn_n, _ = windows(WARN_WINDOW, WARN_MBPS)
    peak = db.execute(
        f"""
        SELECT max(avg_mbps) FROM (
          SELECT sum(down_bps + up_bps) / {CRIT_WINDOW} / 1e6 AS avg_mbps FROM read_parquet(?)
          WHERE ts >= {t0} AND ts < {t0 + DAY_SEC} GROUP BY (ts - {t0}) // {CRIT_WINDOW})
        """,
        [files],
    ).fetchone()[0]
    hours = db.execute(
        f"""
        SELECT (ts - {t0}) // 3600 AS h, sum(down_bps + up_bps) / 8e9 AS gb FROM read_parquet(?)
        WHERE ts >= {t0} AND ts < {t0 + DAY_SEC} GROUP BY 1 ORDER BY gb DESC LIMIT 3
        """,
        [files],
    ).fetchall()

    if coverage < WAN_MIN_COVERAGE:
        anomalies.append(f"WAN の計測率 {coverage:.0%}")
    if crit_n:
        anomalies.append(f"WAN {CRIT_MBPS} Mbps 超 (5 分平均) が {crit_n} 回、最大 {crit_max:.1f} Mbps")
    if base is not None and total > base * SURGE_RATIO and total - base > SURGE_MIN_GB:
        ratio = f"の {total / base:.1f} 倍" if base > 0 else "を超えた"
        anomalies.append(f"WAN {total:.1f} GB が直近平均 {base:.1f} GB {ratio}")

    base_txt = f" / 直近{len(prior)}日平均 {base:.1f} GB" if base is not None else ""
    return [
        f"WAN (Starlink): {total:.1f} GB (↓{down:.1f} / ↑{up:.1f}){base_txt}",
        f"・計測率 {coverage:.0%} / ピーク (5 分平均) {peak or 0:.1f} Mbps",
        f"・{CRIT_MBPS} Mbps 超 (5 分平均) {crit_n} 回 / {WARN_MBPS} Mbps 超 (15 分平均) {warn_n} 回",
        "・多い時間帯: " + " / ".join(f"{h}時 {gb:.1f} GB" for h, gb in hours),
    ]


def safe_name(host):
    # Hostnames come from LAN devices (guest Wi-Fi included): keep them from forming mentions or lines.
    return re.sub(r"[^\w.-]", "_", host)[:40]


def label(host, mac, top):
    # Many devices report the same hostname ("network device"), so add the MAC tail to tell them apart.
    if mac and sum(h == host for h, _, _ in top) > 1:
        return f"{safe_name(host)}({safe_name(mac[-5:])})"
    return safe_name(host)


def lan_section(db, files, day_start, anomalies):
    t0 = int(day_start.timestamp())
    where = f"ts >= {t0} AND ts < {t0 + DAY_SEC}"
    polls, total = db.execute(
        f"SELECT count(DISTINCT ts), coalesce(sum(delta_bytes), 0) / 1e9 FROM read_parquet(?) WHERE {where}",
        [files],
    ).fetchone()
    if not polls:
        anomalies.append("LAN のデータが 1 件もない")
        return ["LAN (AX73): データなし"]
    top = db.execute(
        f"""
        SELECT coalesce(mode(hostname) FILTER (WHERE hostname NOT IN ({GENERIC_HOSTS})),
                        mode(nullif(hostname, '')), mac, '?') AS host,
               mac, sum(delta_bytes) / 1e9 AS gb
        FROM read_parquet(?) WHERE {where} GROUP BY mac ORDER BY gb DESC LIMIT 5
        """,
        [files],
    ).fetchall()
    coverage = polls / (DAY_SEC / LAN_POLL_SEC)
    if coverage < LAN_MIN_COVERAGE:
        anomalies.append(f"LAN の計測率 {coverage:.0%}")
    return [
        f"LAN (AX73): {total:.1f} GB / 計測率 {coverage:.0%}",
        "・上位: " + " / ".join(f"{label(h, m, top)} {gb:.1f} GB" for h, m, gb in top),
    ]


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
        with tempfile.TemporaryDirectory() as tmp:
            for name, bucket, since, section in (
                ("wan", "starlink-monitor", day_start - dt.timedelta(days=BASELINE_DAYS), wan_section),
                ("lan", "ax73-monitor", day_start, lan_section),
            ):
                try:
                    dest = Path(tmp) / name
                    if fetch(s3, bucket, since, day_end, dest):
                        body += section(db, str(dest / "*.parquet"), day_start, anomalies)
                    else:
                        anomalies.append(f"{bucket} のファイルが 1 つもない")
                except Exception as e:
                    anomalies.append(f"{bucket} を読めない: {type(e).__name__}: {e}")
                    traceback.print_exc(file=sys.stderr)
    except Exception as e:
        anomalies.append(f"集計の準備に失敗: {type(e).__name__}: {e}")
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
