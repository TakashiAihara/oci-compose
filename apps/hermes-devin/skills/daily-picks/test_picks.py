import os
import tempfile
import unittest

import picks

ITEMS = [{"id": 1, "source": "Zenn", "title": "a", "url": "https://z/1", "text": ""},
         {"id": 2, "source": "はてブ / X", "title": "", "url": "https://x/2", "text": "b"}]
TOPIC = {"ids": [2, 1, 2], "category": "新しい知識", "heading": "h", "summary": "s", "body_md": "b"}


def entry(source, url, text=""):
    return {"source": source, "title": source, "url": url, "text": text}


class Picks(unittest.TestCase):
    def test_merge_joins_sources_keeps_the_longest_text_and_drops_seen_and_non_http(self):
        rows = [entry("はてブ", "https://z/1", "short"), entry("X", "https://z/1?utm_source=x", "the whole post"),
                entry("X", "https://z/1"), entry("X", "https://x/old?utm_medium=y"), entry("X", "javascript:1"),
                entry("Qiita", "http://q/2")]
        got = [(i["id"], i["url"], i["source"], i["text"]) for i in picks.merge(rows, {"https://x/old"})]
        self.assertEqual(got, [(1, "https://z/1", "はてブ / X", "the whole post"), (2, "http://q/2", "Qiita", "")])

    def test_strip_utm_keeps_the_other_parameters(self):
        self.assertEqual(picks.strip_utm("https://y/w?utm_source=x&v=1&utm_medium=z&t=2#a"), "https://y/w?v=1&t=2#a")

    def test_seen_covers_the_30_days_before(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "seen.txt")
            with open(path, "w") as f:
                f.write("2026-01-01 https://old\n2026-01-02 https://a\n\n2026-02-01 https://same\n2026-02-02 https://later\n")
            self.assertEqual(picks.read_seen(path, "2026-02-01"), {"https://a"})
            self.assertEqual(picks.read_seen(path + ".none", "2026-02-01"), set())

    def test_build(self):
        d = picks.build("2026-01-02", ITEMS, [TOPIC, {**TOPIC, "ids": [1], "heading": "h2"}])
        self.assertEqual(d["topics"][0], {
            "topic_key": "https://x/2", "heading": "h", "category": "新しい知識", "summary": "s", "body_md": "b",
            "sources": [{"title": "[はてブ / X] https://x/2", "url": "https://x/2", "kind": "post"},
                        {"title": "[Zenn] a", "url": "https://z/1", "kind": "article"}]})
        self.assertEqual([i["name"] for i in d["items"]], ["a", "https://x/2"])
        self.assertEqual((d["feed"], d["title"], d["period"]["start"]), ("daily-picks", "今日の記事 (2026-01-02)", "2026-01-02"))

    def test_build_rejects_bad_topics(self):
        bad = [([], "at least one"), ({"topics": [TOPIC]}, "at least one"), ([{**TOPIC, "ids": 2}], "array of item ids"),
               ([{**TOPIC, "ids": []}], "array of item ids"), ([{**TOPIC, "ids": [1, 9]}], "not in items"),
               ([{**TOPIC, "category": "x"}], "one of"), ([TOPIC, TOPIC], "same article")]
        bad += [([{**TOPIC, key: value}], f"{key} must be") for key in ("category", "heading", "summary", "body_md")
                for value in (" ", ["b"])]
        for topics, message in bad:
            with self.subTest(topics=topics), self.assertRaisesRegex(SystemExit, message):
                picks.build("2026-01-02", ITEMS, topics)


if __name__ == "__main__":
    unittest.main()
