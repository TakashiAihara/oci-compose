"""朝の 1 通 (今日の予定 + 期日の近い kaneo タスク + 習慣の確認) を組んで stdout に出す。

Hermes の cron に `--no-agent` で載せ、出力を LLM に通さずそのまま #secretary に送る。
Devin は承認なしの shell と鍵を持つので、第三者が書ける文字列を出さない: 予定の題は
自分が作った予定のものだけを出し、他人からの招待は時刻だけにする。#secretary で本人が返信や引用を
すると、送った本文が Devin に届くため (cron.mirror_delivery は既定で切れているが、引用は止められない)。
取れなかった欄は黙って省かず「取れなかった」と書き、exit 0 で全文を送る。Hermes v1.0.0 の no_agent の
cron は、exit 1 だと stdout を 180 字に切り詰めた失敗の通知に置き換える (cron/scheduler.py の
_summarize_cron_failure_for_delivery) ので、取れた欄まで届かなくなる。

読むもの (どれも /opt/data/secretary/ の下):
- google.json: {"client_id", "client_secret", "refresh_token"}。scope は calendar.readonly だけ
- habits.txt: 1 行 1 習慣。無ければ習慣の欄を出さない
kaneo は .env の KANEO_API_KEY_HERMES で読む (no_agent の cron は .env を読み込んでから script を起こす)。
宛先は kaneo CLI が env の KANEO_API_URL (compose で内部 network の http://kaneo:5173) から取る。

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
DIR = "/opt/data/secretary"
KANEO_BIN = "/opt/data/.local/bin/kaneo"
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
    cals = [c for c in paged(api + "/users/me/calendarList", "", auth) if c.get("selected")]
    # 重複を落とすとき自分のカレンダーの写しを残すため、primary を先に読む
    for cal in sorted(cals, key=lambda c: not c.get("primary")):
        cid = urllib.parse.quote(cal["id"], safe="")
        for e in paged("%s/calendars/%s/events" % (api, cid), q, auth):
            e["_primary"] = bool(cal.get("primary"))
            events.append(e)
    return events


def paged(url, query, auth):
    items, token = [], None
    while True:
        q = query + ("&pageToken=" + urllib.parse.quote(token) if token else "")
        page = http_json(url + ("?" + q if q else ""), headers=auth)
        items += page.get("items", [])
        token = page.get("nextPageToken")
        if not token:
            return items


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
            lines = [l.strip() for l in f]
    except FileNotFoundError:
        return []
    return [l for l in lines if l and not l.startswith("#")]


def fmt_events(events, day):
    rows, seen = [], set()
    for e in events:
        if e.get("status") == "cancelled" or e.get("eventType") == "workingLocation":
            continue
        me = next((a for a in e.get("attendees", []) if a.get("self")), None)
        if me and me.get("responseStatus") == "declined":
            continue
        # 同じ予定が複数のカレンダーに載ると 2 回返る
        key = e.get("iCalUID") or e.get("id")
        if key and key in seen:
            continue
        seen.add(key)
        # organizer.self / creator.self は「この写しが載っているカレンダー」を指すので、本人を指すのは
        # primary の写しのときだけ。共有・購読のカレンダーの予定は第三者が書けるので題を出さない
        # guestsCanModify の予定は参加者が題を書き換えられる
        own = (e.get("_primary") and e.get("organizer", {}).get("self") and e.get("creator", {}).get("self")
               and not e.get("guestsCanModify"))
        title = (e.get("summary") or "(題なし)") if own else "(他の人の予定)"
        start, end = e.get("start", {}), e.get("end", {})
        if "dateTime" in start:
            s = dt.datetime.fromisoformat(start["dateTime"]).astimezone(JST)
            t = dt.datetime.fromisoformat(end["dateTime"]).astimezone(JST)
            span = "%s-%s" % ("前日から" if s.date() < day else s.strftime("%H:%M"),
                              "翌日まで" if t.date() > day else t.strftime("%H:%M"))
            rows.append((1, s, "%s %s" % (span, title)))
        else:
            # 終日の予定はカレンダーの時刻帯で範囲を判定されるので、UTC のカレンダーの前日分も返る
            if not dt.date.fromisoformat(start["date"]) <= day < dt.date.fromisoformat(end["date"]):
                continue
            rows.append((0, None, "終日 %s" % title))
    rows.sort(key=lambda r: (r[0], r[1] or dt.datetime.min.replace(tzinfo=JST)))
    return [r[2] for r in rows]


def fmt_tasks(tasks, day):
    rows = []
    for t in tasks:
        if not t.get("dueDate"):
            continue
        # 2026-12-13 の実データ 42 件はすべて UTC の 0 時だった。0 時以外が来ても JST の日付で読む
        due = dt.datetime.fromisoformat(t["dueDate"].replace("Z", "+00:00")).astimezone(JST).date()
        left = (due - day).days
        if left > DUE_AHEAD_DAYS:
            continue
        when = "期限切れ %d 日" % -left if left < 0 else ("今日" if left == 0 else "あと %d 日" % left)
        proj = t.get("projectSlug") or t.get("projectName") or "?"
        rows.append((left, "[%s] %s (%s#%s)" % (when, t["title"], proj, t["number"])))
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
    if "habits" in errors:
        lines += ["", "■ 昨日の習慣", "- 取れませんでした: " + errors["habits"]]
    elif habits:
        lines += ["", "■ 昨日の習慣 (この部屋で返事をください)"]
        lines += ["- %s はできましたか" % h for h in habits]
    return "\n".join(lines)


def main(get_events=google_events, get_tasks=kaneo_tasks, get_habits=read_habits, out=print):
    day = dt.datetime.now(JST).date()
    errors, events, tasks, habits = {}, [], [], []
    try:
        events = fmt_events(get_events(day), day)
    except Exception as e:
        errors["calendar"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:
        tasks = fmt_tasks(get_tasks(), day)
    except Exception as e:
        errors["kaneo"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    try:
        habits = get_habits()
    except Exception as e:
        errors["habits"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    out(compose(day, events, tasks, habits, errors))
    return 0


def self_test():
    day = dt.date(2026, 12, 14)
    mine = {"self": True}
    OWN = {"organizer": mine, "creator": mine, "_primary": True}
    ev = fmt_events([
        {"summary": "B", **OWN, "start": {"dateTime": "2026-12-14T10:00:00+09:00"}, "end": {"dateTime": "2026-12-14T11:00:00+09:00"}},
        {"summary": "declined", **OWN, "attendees": [{"self": True, "responseStatus": "declined"}],
         "start": {"dateTime": "2026-12-14T08:00:00+09:00"}, "end": {"dateTime": "2026-12-14T09:00:00+09:00"}},
        {"summary": "other-declined", **OWN, "attendees": [{"email": "x", "responseStatus": "declined"}],
         "start": {"dateTime": "2026-12-14T12:00:00+09:00"}, "end": {"dateTime": "2026-12-14T13:00:00+09:00"}},
        {"summary": "A", **OWN, "start": {"dateTime": "2026-12-14T00:30:00Z"}, "end": {"dateTime": "2026-12-14T01:00:00Z"}},
        {"summary": "allday", **OWN, "start": {"date": "2026-12-14"}, "end": {"date": "2026-12-15"}},
        {"summary": "yesterday-utc", **OWN, "start": {"date": "2026-12-13"}, "end": {"date": "2026-12-14"}},
        {"summary": "gone", **OWN, "status": "cancelled", "start": {"date": "2026-12-14"}, "end": {"date": "2026-12-15"}},
        {"summary": "wl", **OWN, "eventType": "workingLocation", "start": {"date": "2026-12-14"}, "end": {"date": "2026-12-15"}},
        {"summary": "INJECT", "organizer": {"email": "y"}, "creator": {"email": "y"}, "_primary": True, "start": {"dateTime": "2026-12-14T15:00:00+09:00"}, "end": {"dateTime": "2026-12-14T16:00:00+09:00"}},
        {"summary": "SHARED", **OWN, "creator": mine, "_primary": False, "start": {"dateTime": "2026-12-14T17:00:00+09:00"}, "end": {"dateTime": "2026-12-14T18:00:00+09:00"}},
        {"summary": "WRITER", **OWN, "creator": {"email": "z"}, "_primary": True, "start": {"dateTime": "2026-12-14T19:00:00+09:00"}, "end": {"dateTime": "2026-12-14T20:00:00+09:00"}},
        {"summary": "ORG", **OWN, "organizer": {"email": "o"}, "start": {"dateTime": "2026-12-14T20:00:00+09:00"}, "end": {"dateTime": "2026-12-14T21:00:00+09:00"}},
        {"summary": "GUESTS", **OWN, "guestsCanModify": True, "start": {"dateTime": "2026-12-14T21:00:00+09:00"}, "end": {"dateTime": "2026-12-14T22:00:00+09:00"}},
        {"summary": "night", **OWN, "iCalUID": "n", "start": {"dateTime": "2026-12-13T23:00:00+09:00"}, "end": {"dateTime": "2026-12-14T01:00:00+09:00"}},
        {"summary": "night", **OWN, "iCalUID": "n", "start": {"dateTime": "2026-12-13T23:00:00+09:00"}, "end": {"dateTime": "2026-12-14T01:00:00+09:00"}},
        {"summary": "late", **OWN, "start": {"dateTime": "2026-12-14T23:00:00+09:00"}, "end": {"dateTime": "2026-12-15T01:00:00+09:00"}},
    ], day)
    assert ev == ["終日 allday", "前日から-01:00 night", "09:30-10:00 A", "10:00-11:00 B",
                  "12:00-13:00 other-declined", "15:00-16:00 (他の人の予定)",
                  "17:00-18:00 (他の人の予定)", "19:00-20:00 (他の人の予定)", "20:00-21:00 (他の人の予定)", "21:00-22:00 (他の人の予定)", "23:00-翌日まで late"], ev
    tk = fmt_tasks([
        {"title": "far", "number": 1, "projectSlug": "p", "dueDate": "2026-12-18T00:00:00.000Z"},
        {"title": "edge", "number": 2, "projectSlug": "p", "dueDate": "2026-12-17T00:00:00.000Z"},
        {"title": "late", "number": 3, "projectSlug": "p", "dueDate": "2026-12-11T00:00:00.000Z"},
        {"title": "none", "number": 4, "projectSlug": "p", "dueDate": None},
        {"title": "jst", "number": 5, "projectName": "n", "dueDate": "2026-12-13T15:00:00.000Z"},
        {"title": "soon", "number": 6, "dueDate": "2026-12-15T00:00:00.000Z"},
        {"title": "later", "number": 7, "projectSlug": "p", "dueDate": "2026-12-12T00:00:00.000Z"},
    ], day)
    assert tk == ["[期限切れ 3 日] late (p#3)", "[期限切れ 2 日] later (p#7)", "[今日] jst (n#5)",
                  "[あと 1 日] soon (?#6)", "[あと 3 日] edge (p#2)"], tk

    full = compose(day, ["E"], ["T"], ["運動"], {})
    assert full == "\n".join(["おはようございます。12/14 (月) の予定です。", "", "■ 今日の予定", "- E", "",
                              "■ 期日の近いタスク (期限切れと 3 日先まで)", "- T", "",
                              "■ 昨日の習慣 (この部屋で返事をください)", "- 運動 はできましたか"]), full
    empty = compose(day, [], [], [], {})
    assert empty.count("- なし") == 2 and "昨日の習慣" not in empty, empty
    bad = compose(day, ["E"], ["T"], ["運動"], {"kaneo": "x", "habits": "y"})
    assert "■ 期日の近いタスク (期限切れと 3 日先まで)\n- 取れませんでした: x" in bad and "- T" not in bad, bad
    assert "■ 昨日の習慣\n- 取れませんでした: y" in bad and "運動" not in bad and "- E" in bad, bad

    def broken(*_):
        raise OSError("down")

    got = []
    assert main(broken, lambda: [], lambda: [], got.append) == 0 and "今日の予定\n- 取れませんでした: OSError: down" in got[-1], got
    assert main(lambda d: [], broken, lambda: [], got.append) == 0 and "3 日先まで)\n- 取れませんでした: OSError: down" in got[-1], got
    assert main(lambda d: [], lambda: [], broken, got.append) == 0 and "昨日の習慣\n- 取れませんでした: OSError: down" in got[-1], got
    one = [{"summary": "M", **OWN, "start": {"dateTime": "%sT09:00:00+09:00" % dt.datetime.now(JST).date()},
            "end": {"dateTime": "%sT10:00:00+09:00" % dt.datetime.now(JST).date()}}]
    assert main(lambda d: one, lambda: [], lambda: ["h"], got.append) == 0 and "- 09:00-10:00 M" in got[-1] and "- h はできましたか" in got[-1], got

    global DIR
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        DIR = d
        assert read_habits() == [], "missing habits.txt is not empty"
        with open(os.path.join(d, "habits.txt"), "w") as f:
            f.write("運動\n\n# 休止中\n  # 字下げのコメント\n  英語  \n")
        assert read_habits() == ["運動", "英語"], read_habits()
    print("self-test ok")
    return 0

if __name__ == "__main__":
    sys.exit(self_test() if sys.argv[1:] == ["--self-test"] else main())
