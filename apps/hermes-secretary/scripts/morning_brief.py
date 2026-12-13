"""朝の 1 通 (今日の予定 + 期日の近い kaneo タスク + 習慣の確認) を組んで stdout に出す。

Hermes の cron に `--no-agent` で載せ、出力をそのまま #secretary に送る。LLM を通さないので、
招待状の題のような第三者の文字列が Devin に入らない (kaneo home-infra#84 の判断キュー D-04)。
取れなかった欄は黙って省かず「取れなかった」と書く。1 欄でも取れなければ exit 1 にして、
Hermes の cron の失敗として残す。

読むもの (どれも /opt/data/secretary/ の下):
- google.json: {"client_id", "client_secret", "refresh_token"}。scope は calendar.readonly だけ
- habits.txt: 1 行 1 習慣。無ければ習慣の欄を出さない
kaneo は env の KANEO_API_KEY_HERMES と KANEO_API_URL (内部 network の http://kaneo:5173) で読む。

`python3 morning_brief.py --self-test` で整形の検査だけを流す (外へは出ない)。
"""
import datetime as dt
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request

JST = dt.timezone(dt.timedelta(hours=9))
DIR = os.environ.get("SECRETARY_DIR", "/opt/data/secretary")
KANEO_BIN = os.environ.get("KANEO_BIN", "/opt/data/.local/bin/kaneo")
# 期限切れに加えて、今日から何日先までの期日を載せるか
DUE_AHEAD_DAYS = 3
WEEKDAYS = "月火水木金土日"


def http_json(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def google_events(day):
    with open(os.path.join(DIR, "google.json")) as f:
        cred = json.load(f)
    tok = http_json("https://oauth2.googleapis.com/token", urllib.parse.urlencode({
        "client_id": cred["client_id"], "client_secret": cred["client_secret"],
        "refresh_token": cred["refresh_token"], "grant_type": "refresh_token",
    }).encode())["access_token"]
    auth = {"Authorization": "Bearer " + tok}
    api = "https://www.googleapis.com/calendar/v3"
    start = dt.datetime.combine(day, dt.time(), JST)
    q = urllib.parse.urlencode({
        "timeMin": start.isoformat(), "timeMax": (start + dt.timedelta(days=1)).isoformat(),
        "singleEvents": "true", "orderBy": "startTime", "maxResults": "100",
    })
    events = []
    for cal in http_json(api + "/users/me/calendarList", headers=auth).get("items", []):
        if not cal.get("selected"):
            continue
        cid = urllib.parse.quote(cal["id"], safe="")
        events += http_json("%s/calendars/%s/events?%s" % (api, cid, q), headers=auth).get("items", [])
    return events


def kaneo_tasks():
    out = subprocess.run([KANEO_BIN, "task", "list", "-A", "--json", "--timeout", "60s"],
                         capture_output=True, text=True, timeout=120,
                         env={**os.environ, "KANEO_API_KEY": os.environ["KANEO_API_KEY_HERMES"]})
    if out.returncode != 0:
        raise RuntimeError("kaneo exit %d: %s" % (out.returncode, out.stderr.strip()[-200:]))
    return json.loads(out.stdout)


def read_habits():
    try:
        with open(os.path.join(DIR, "habits.txt")) as f:
            return [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except FileNotFoundError:
        return []


def fmt_events(events):
    rows = []
    for e in events:
        if e.get("status") == "cancelled":
            continue
        me = next((a for a in e.get("attendees", []) if a.get("self")), None)
        if me and me.get("responseStatus") == "declined":
            continue
        title = e.get("summary") or "(題なし)"
        if "dateTime" in e.get("start", {}):
            s = dt.datetime.fromisoformat(e["start"]["dateTime"]).astimezone(JST)
            t = dt.datetime.fromisoformat(e["end"]["dateTime"]).astimezone(JST)
            rows.append((1, s.strftime("%H:%M"), "%s-%s %s" % (s.strftime("%H:%M"), t.strftime("%H:%M"), title)))
        else:
            rows.append((0, "", "終日 %s" % title))
    return [r[2] for r in sorted(rows, key=lambda r: (r[0], r[1]))]


def fmt_tasks(tasks, day):
    rows = []
    for t in tasks:
        if not t.get("dueDate"):
            continue
        # kaneo の期日は日付だけを UTC の 0 時で持つので、日付として読む
        due = dt.date.fromisoformat(t["dueDate"][:10])
        left = (due - day).days
        if left > DUE_AHEAD_DAYS:
            continue
        when = "期限切れ %d 日" % -left if left < 0 else ("今日" if left == 0 else "あと %d 日" % left)
        rows.append((left, "[%s] %s (%s#%s)" % (when, t["title"], t.get("projectSlug") or t.get("projectName"), t["number"])))
    return [r[1] for r in sorted(rows, key=lambda r: r[0])]


def compose(day, events, tasks, habits, errors):
    lines = ["おはようございます。%s (%s) の予定です。" % (day.strftime("%-m/%-d"), WEEKDAYS[day.weekday()]), ""]
    lines.append("■ 今日の予定")
    if "calendar" in errors:
        lines.append("- 取れませんでした: " + errors["calendar"])
    else:
        lines += ["- " + r for r in events] or ["- なし"]
    lines += ["", "■ 期日の近いタスク (期限切れと %d 日先まで)" % DUE_AHEAD_DAYS]
    if "kaneo" in errors:
        lines.append("- 取れませんでした: " + errors["kaneo"])
    else:
        lines += ["- " + r for r in tasks] or ["- なし"]
    if habits:
        lines += ["", "■ 昨日の習慣 (この部屋で返事をください)"]
        lines += ["- %s はできましたか" % h for h in habits]
    return "\n".join(lines)


def main(get_events=google_events, get_tasks=kaneo_tasks, out=print):
    day = dt.datetime.now(JST).date()
    errors, events, tasks = {}, [], []
    try:
        events = fmt_events(get_events(day))
    except Exception as e:
        errors["calendar"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:
        tasks = fmt_tasks(get_tasks(), day)
    except Exception as e:
        errors["kaneo"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    out(compose(day, events, tasks, read_habits(), errors))
    return 1 if errors else 0


def self_test():
    day = dt.date(2026, 12, 14)
    ev = fmt_events([
        {"summary": "B", "start": {"dateTime": "2026-12-14T10:00:00+09:00"}, "end": {"dateTime": "2026-12-14T11:00:00+09:00"}},
        {"summary": "declined", "attendees": [{"self": True, "responseStatus": "declined"}],
         "start": {"dateTime": "2026-12-14T08:00:00+09:00"}, "end": {"dateTime": "2026-12-14T09:00:00+09:00"}},
        {"summary": "A", "start": {"dateTime": "2026-12-14T00:30:00Z"}, "end": {"dateTime": "2026-12-14T01:00:00Z"}},
        {"summary": "allday", "start": {"date": "2026-12-14"}, "end": {"date": "2026-12-15"}},
        {"summary": "gone", "status": "cancelled", "start": {"date": "2026-12-14"}},
    ])
    assert ev == ["終日 allday", "09:30-10:00 A", "10:00-11:00 B"], ev
    tk = fmt_tasks([
        {"title": "far", "number": 1, "projectSlug": "p", "dueDate": "2026-12-18T00:00:00.000Z"},
        {"title": "edge", "number": 2, "projectSlug": "p", "dueDate": "2026-12-17T00:00:00.000Z"},
        {"title": "late", "number": 3, "projectSlug": "p", "dueDate": "2026-12-11T00:00:00.000Z"},
        {"title": "none", "number": 4, "projectSlug": "p", "dueDate": None},
        {"title": "today", "number": 5, "projectSlug": "p", "dueDate": "2026-12-14T00:00:00.000Z"},
    ], day)
    assert tk == ["[期限切れ 3 日] late (p#3)", "[今日] today (p#5)", "[あと 3 日] edge (p#2)"], tk
    msg = compose(day, ev, tk, ["運動"], {"kaneo": "x"})
    assert msg.startswith("おはようございます。12/14 (月) の予定です。"), msg
    assert "- 取れませんでした: x" in msg and "- 運動 はできましたか" in msg and "09:30-10:00 A" in msg, msg
    assert "昨日の習慣" not in compose(day, [], [], [], {}), "habits section without habits"
    assert "- なし" in compose(day, [], [], [], {})

    def broken(*_):
        raise OSError("down")

    got = []
    assert main(broken, lambda: [], got.append) == 1 and "取れませんでした: OSError: down" in got[0], got
    assert main(lambda d: [], lambda: [], got.append) == 0
    print("self-test ok")
    return 0


if __name__ == "__main__":
    sys.exit(self_test() if sys.argv[1:] == ["--self-test"] else main())
