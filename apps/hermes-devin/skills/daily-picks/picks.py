#!/usr/bin/env python3
"""Collect one day of articles, and publish the chosen topics to kiwame.

picks.py collect YYYY-MM-DD   write items.json for that JST day
picks.py publish YYYY-MM-DD   check topics.json against items.json and register the digest

Files live in /opt/data/daily-picks (PICKS_DIR): <day>/items.json, <day>/topics.json and seen.txt.
Source URLs always come from items.json, so a topic can only cite an article that was collected.
"""
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.environ.get("PICKS_DIR", "/opt/data/daily-picks")
JST = datetime.timezone(datetime.timedelta(hours=9))
FEEDS = {"Qiita": 18, "はてブ": 21, "X": 42}
ZENN = "https://zenn.dev/api/articles?order=daily&count=50"
CATEGORIES = ("対応検討", "導入検討", "新しい知識")


def fail(message):
    raise SystemExit(f"picks: {message}")


def load_env(path="/opt/data/.env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            m = re.match(r"((?:FRESHRSS|KIWAME)_\w+)=(.*)", line.strip())
            if m:
                os.environ.setdefault(m[1], m[2].strip("'\""))


def request(url, body=None, token=None):
    headers = {"User-Agent": "Mozilla/5.0"}
    if token:
        headers |= {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        fail(f"{url}: HTTP {e.code}: {e.read(500).decode('utf-8', 'replace')}")
    except (OSError, ValueError) as e:
        fail(f"{url}: {type(e).__name__}: {e}")


def plain(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def read_seen(path, day):
    """URLs offered in the 30 days before `day`. Zenn's trend keeps an article for several days."""
    if not os.path.exists(path):
        return set()
    oldest = (datetime.date.fromisoformat(day) - datetime.timedelta(days=30)).isoformat()
    rows = (line.split(None, 1) for line in open(path, encoding="utf-8") if line.strip())
    return {url.strip() for d, url in rows if oldest <= d < day}


def strip_utm(url):
    parts = urllib.parse.urlsplit(url)
    query = "&".join(p for p in parts.query.split("&") if not p.startswith("utm_"))
    return urllib.parse.urlunsplit(parts._replace(query=query))


def merge(entries, seen):
    """One item per URL, with the names of every source that carried it."""
    items = {}
    for e in entries:
        url = strip_utm(e["url"])
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        if url in items:
            kept = items[url]
            if e["source"] not in kept["source"].split(" / "):
                kept["source"] += " / " + e["source"]
            kept["text"] = max(kept["text"], e["text"], key=len)
        else:
            items[url] = {**e, "url": url, "id": len(items) + 1}
    return list(items.values())


def feed_entries(source, feed, day):
    since = (datetime.datetime.fromisoformat(day + "T00:00:00+09:00")).isoformat()
    out = subprocess.run(["freshrss", "entries", "--feed", str(feed), "--since", since, "--all", "-n", "100"],
                         capture_output=True, text=True, timeout=120)
    if out.returncode:
        fail(f"{source}: freshrss exit {out.returncode}: {out.stderr[-200:]}")
    for it in json.loads(out.stdout)["items"]:
        crawled = datetime.datetime.fromtimestamp(int(it["crawlTimeMsec"]) / 1000, JST)
        if crawled.strftime("%Y-%m-%d") != day:
            continue
        links = it.get("canonical") or it.get("alternate") or [{}]
        text = plain((it.get("summary") or {}).get("content") or "")
        yield {"source": source, "title": plain(it.get("title") or "")[:160], "url": links[0].get("href") or "",
               "text": text if source == "X" else text[:200]}


def collect(day):
    os.makedirs(f"{ROOT}/{day}", exist_ok=True)
    entries = []
    # The API only has the current trend, so an older day gets no Zenn articles.
    if day >= (datetime.datetime.now(JST).date() - datetime.timedelta(days=1)).isoformat():
        for a in request(ZENN)["articles"]:
            entries.append({"source": "Zenn", "title": a["title"], "url": "https://zenn.dev" + a["path"],
                            "text": f"いいね {a['liked_count']}"})
    counts = {"Zenn": len(entries)}
    for source, feed in FEEDS.items():
        rows = list(feed_entries(source, feed, day))
        counts[source] = len(rows)
        entries += rows
    items = merge(entries, read_seen(f"{ROOT}/seen.txt", day))
    with open(f"{ROOT}/{day}/items.json", "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    # Ids are renumbered here, so topics written for an earlier list would point at other articles.
    if os.path.exists(f"{ROOT}/{day}/topics.json"):
        os.remove(f"{ROOT}/{day}/topics.json")
    empty = [s for s, n in counts.items() if n == 0]
    print(f"{len(items)} items in {ROOT}/{day}/items.json, fetched {counts}")
    if empty:
        print(f"WARNING no entries from: {', '.join(empty)}")


def build(day, items, topics):
    by_id = {i["id"]: i for i in items}
    if not isinstance(topics, list) or not topics:
        fail("topics.json must be a JSON array with at least one topic")
    out = []
    for n, t in enumerate(topics, 1):
        if not isinstance(t, dict) or not isinstance(t.get("ids"), list) or not t["ids"]:
            fail(f"topic {n}: ids must be an array of item ids")
        for key in ("category", "heading", "summary", "body_md"):
            if not isinstance(t.get(key), str) or not t[key].strip():
                fail(f"topic {n}: {key} must be a non-empty string")
        if t["category"] not in CATEGORIES:
            fail(f"topic {n}: category must be one of {CATEGORIES}")
        unknown = [i for i in t["ids"] if i not in by_id]
        if unknown:
            fail(f"topic {n}: ids not in items.json: {unknown}")
        used = [by_id[i] for i in dict.fromkeys(t["ids"])]
        out.append({"topic_key": used[0]["url"], "heading": t["heading"], "category": t["category"],
                    "summary": t["summary"], "body_md": t["body_md"],
                    "sources": [{"title": f"[{u['source']}] {u['title'] or u['url']}", "url": u["url"], "kind": kind(u)} for u in used]})
    keys = [t["topic_key"] for t in out]
    repeated = {k for k in keys if keys.count(k) > 1}
    if repeated:
        fail(f"two topics start with the same article: {sorted(repeated)}")
    return {"feed": "daily-picks", "title": f"今日の記事 ({day})", "period": {"label": day, "start": day, "end": day},
            "generated_at": datetime.datetime.now(JST).isoformat(timespec="seconds"), "topics": out,
            "items": [{"name": i["title"] or i["url"], "url": i["url"], "description": i["source"], "kind": kind(i)} for i in items]}


def kind(item):
    return "post" if "X" in item["source"].split(" / ") else "article"


def publish(day):
    items = json.load(open(f"{ROOT}/{day}/items.json", encoding="utf-8"))
    digest = build(day, items, json.load(open(f"{ROOT}/{day}/topics.json", encoding="utf-8")))
    url, token = os.environ.get("KIWAME_API_URL"), os.environ.get("KIWAME_API_TOKEN")
    if not url or not token:
        fail("KIWAME_API_URL and KIWAME_API_TOKEN must be set in /opt/data/.env")
    base = url.rstrip("/") + "/api/v1"
    doc = request(f"{base}/digests", digest, token)["document_id"]
    stored = len(request(f"{base}/digests/{doc}", token=token)["document"]["topics"])
    if stored != len(digest["topics"]):
        fail(f"sent {len(digest['topics'])} topics, but kiwame has {stored}")
    with open(f"{ROOT}/seen.txt", "a", encoding="utf-8") as f:
        f.writelines(f"{day} {i['url']}\n" for i in items)
    shutil.rmtree(f"{ROOT}/{day}/read", ignore_errors=True)
    print(f"published {len(digest['topics'])} topics: https://kiwame.takashiaihara.site/digest/{doc}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("collect", "publish") or not re.fullmatch(r"\d{4}-\d\d-\d\d", sys.argv[2]):
        fail("usage: picks.py collect|publish YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(sys.argv[2])
    except ValueError as e:
        fail(str(e))
    load_env()
    {"collect": collect, "publish": publish}[sys.argv[1]](sys.argv[2])
