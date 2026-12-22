"""Run: uv run --with duckdb==2.0.1 --with pytest pytest -q apps/hermes-devin/scripts"""

import datetime as dt
import importlib.util
from pathlib import Path

import duckdb
import pytest

spec = importlib.util.spec_from_file_location("traffic_daily", Path(__file__).with_name("traffic-daily.py"))
td = importlib.util.module_from_spec(spec)
spec.loader.exec_module(td)

DAY = dt.datetime(2026, 12, 21, tzinfo=td.JST)
T0 = int(DAY.timestamp())
CT = "BC-24-11-00-00-01"


def run(wan="0", lan="0", wan_where="true", lan_where="true", wan_total=None):
    """Two days of samples. `wan` adds Mbps and `lan` adds the CT's Mbps; `h` is the hour, negative the day before."""
    db = duckdb.connect()
    db.execute(
        f"""CREATE TABLE wan AS SELECT ts, ({wan_total or f"1 + ({wan})"}) * 1e6 AS down_bps, 0.0 AS up_bps FROM (
            SELECT ts, (ts - {T0 - 86400}) // 3600 - 24 AS h FROM range({T0 - 86400}, {T0 + 86400}) r(ts)) WHERE {wan_where}"""
    )
    db.execute(
        f"""CREATE TABLE lan AS SELECT ts, mac, hostname, ip, CASE WHEN mac = '{CT}' THEN ({lan}) ELSE 0.1 END * 7.5e6 AS delta_bytes
            FROM (SELECT ts, (ts - {T0 - 86400}) // 3600 - 24 AS h FROM range({T0 - 86400}, {T0 + 86400}, 60) r(ts)),
                 (VALUES ('{CT}', 'network device', '192.168.0.250'), ('90-10-57-00-00-01', 'desktop', '192.168.0.2')) d(mac, hostname, ip)
            WHERE {lan_where}"""
    )
    return td.report(db, DAY, {"wan", "lan"})


def test_quiet_day():
    anomalies, body = run()
    assert anomalies == []
    assert body[1] == "・ペース: 1 日 11 GB → 1 か月続くと約 0.3 TB"
    # Samples begin on 12/20, nine days into the cycle, so no total is shown.
    assert not any("累計" in line for line in body)


def cycle_days(days, mbps):
    """Constant WAN traffic from the cycle start (12/11 09:00 JST) through the reported day."""
    c0 = int(dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc).timestamp())
    day = dt.datetime(2026, 12, 11, tzinfo=td.JST) + dt.timedelta(days=days)
    db = duckdb.connect()
    db.execute(
        f"""CREATE TABLE wan AS SELECT ts, {mbps} * 1e6 AS down_bps, 0.0 AS up_bps
            FROM range({c0}, {int(day.timestamp()) + 86400}) r(ts)""")
    return td.report(db, day, {"wan"})


def test_cycle_total_is_reported_once_when_it_passes_half_the_limit():
    # 50 Mbps is 0.54 TB a day and the cycle starts at 09:00: 2.498 TB at the end of 12/15, 3.04 on 12/16.
    totals = [[a for a in cycle_days(n, 50)[0] if "累計" in a] for n in (4, 5, 6)]
    assert totals == [[], ["12/11 の更新からの累計が 3.0 TB になった (約 5 TB で制限がかかった)"], []]
    assert "・12/11 の更新からの累計: 3.04 TB" in cycle_days(5, 50)[1]


def test_pace_skips_an_incomplete_day():
    db = duckdb.connect()
    db.execute(
        f"""CREATE TABLE wan AS SELECT ts, CASE WHEN ts < {T0} THEN 11e6 ELSE 1e6 END AS down_bps, 0.0 AS up_bps
            FROM range({T0 - 3 * 86400}, {T0 + 86400}) r(ts) WHERE NOT (ts >= {T0 - 86400} AND ts < {T0 - 43200})""")
    # (118.8 + 118.8 + 10.8) / 3; taking the last three calendar days would give 65 GB.
    assert any("1 日 83 GB" in line for line in td.report(db, DAY, {"wan"})[1])


def test_two_hours_of_video_at_the_cap_is_not_an_anomaly():
    # 1 Mbps all day is 10.8 GB, so 2 h at 25 Mbps would triple a day this quiet; give both days real use.
    use = "CASE WHEN abs(h) BETWEEN 18 AND 22 THEN 10 ELSE 0 END"
    assert run(wan=f"{use} + CASE WHEN h IN (13, 14) THEN 24 ELSE 0 END")[0] == []


def test_forgotten_ct_streaming_all_day():
    text = "\n".join(run(wan="CASE WHEN h >= 0 THEN 20 ELSE 0 END", lan="CASE WHEN h >= 0 THEN 20 ELSE 0 END")[0])
    assert "一日中流し続けている端末: 192.168.0.250(PVE の CT/VM) が 1 日 216.0 GB" in text
    assert "使いすぎのペース" in text
    assert "前日より大幅に多い: 10.8 GB → 226.8 GB。増えた端末: 192.168.0.250(PVE の CT/VM) +216.0 GB" in text
    assert "回線が一日中静かにならない" in text


def test_ct_that_was_already_streaming_the_day_before_still_shows():
    text = "\n".join(run(wan="20", lan="20")[0])
    assert "一日中流し続けている端末" in text and "使いすぎのペース" in text
    assert "前日より" not in text


def test_device_that_pauses_for_an_hour_is_not_constant():
    assert run(lan="CASE WHEN h = 5 THEN 0 ELSE 3 END")[0] == []


def test_ct_streaming_is_still_found_when_the_router_was_not_polled_for_an_hour():
    text = "\n".join(run(lan="20", lan_where=f"NOT (ts >= {T0 + 7200} AND ts < {T0 + 10800})")[0])
    assert "一日中流し続けている端末" in text


def test_device_that_was_offline_for_an_hour_is_not_constant():
    offline = f"NOT (mac = '{CT}' AND ts >= {T0 + 7200} AND ts < {T0 + 10800})"
    assert run(lan="20", lan_where=offline)[0] == []


def test_missing_quiet_hour_does_not_make_the_line_look_never_quiet():
    # Busy all day except 03:00, and exactly that hour was not recorded.
    busy = "CASE WHEN h >= 0 THEN 4 ELSE 0 END"
    quiet_hour = f"NOT (ts >= {T0 + 10800} AND ts < {T0 + 14400})"
    assert "静かにならない" in "\n".join(run(wan=busy)[0])
    assert "静かにならない" not in "\n".join(run(wan=busy, wan_where=quiet_hour)[0])


def test_small_jump_over_a_quiet_day_is_not_an_anomaly():
    # About 0.6 GB to 3.4 GB: over five times as much, but only 2.8 GB more.
    assert run(wan_total="CASE WHEN h < 0 THEN 0.06 WHEN h < 7 THEN 0.9 ELSE 0.06 END")[0] == []


def test_traffic_between_silent_samples_is_not_silence():
    assert run(wan_total="CASE WHEN ts % 2 = 0 THEN 0 ELSE 1 END")[0] == []


def test_grown_devices_are_not_named_without_the_day_before():
    text = "\n".join(run(wan="CASE WHEN h >= 0 THEN 20 ELSE 0 END", lan="20", lan_where=f"ts >= {T0}")[0])
    assert "前日より大幅に多い" in text and "増えた端末" not in text


@pytest.mark.parametrize("seconds, fires", [(600, True), (599, False)])
def test_wan_silence(seconds, fires):
    text = "\n".join(run(wan_total=f"CASE WHEN ts >= {T0 + 7200} AND ts < {T0 + 7200 + seconds} THEN 0.01 ELSE 1 END")[0])
    assert ("通信がほぼゼロ: WAN (Starlink) 02:00〜02:" in text) == fires


def test_lan_silence_needs_every_device_at_zero():
    db_rows = run(lan_where=f"NOT (ts >= {T0 + 7200} AND ts < {T0 + 9000} AND mac <> '{CT}')")[0]
    assert db_rows == ["通信がゼロ: LAN (AX73) の全端末 02:00〜02:30"]


def test_missing_samples_are_reported_as_a_stopped_measurement():
    gap = f"NOT (ts >= {T0 + 3600} AND ts < {T0 + 14400})"
    text = "\n".join(run(wan_where=gap, lan_where=gap)[0])
    assert "計測が止まっていた: WAN (Starlink) は 1 日の 88%" in text and "最長の欠け 00:59〜04:00" in text
    assert "計測が止まっていた: LAN (AX73) は 1 日の 88%" in text
    assert "ゼロ" not in text


def test_no_samples_at_all():
    empty = f"ts < {T0}"
    assert run(wan_where=empty, lan_where=empty)[0] == [
        "計測が止まっている: WAN (Starlink) の記録が 1 件もない",
        "計測が止まっている: LAN (AX73) の記録が 1 件もない",
    ]


@pytest.mark.parametrize(
    "day_end, start",
    [("2026-12-22", "2026-12-11"), ("2027-01-11", "2026-12-11"), ("2027-01-12", "2027-01-11")],
)
def test_cycle_start(day_end, start):
    got = td.cycle_start_of(dt.datetime.fromisoformat(day_end).replace(tzinfo=td.JST))
    assert got.isoformat() == f"{start}T00:00:00+00:00"


def test_hostname_cannot_form_a_mention_or_a_line():
    assert td.label({"host": "@room\nx", "ip": "", "mac": ""}) == "_room_x"
