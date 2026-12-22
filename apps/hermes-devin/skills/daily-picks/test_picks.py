import json
import os
import tempfile
import unittest

import picks

ITEMS = [{"id": 1, "source": "Zenn", "title": "a", "url": "https://z/1", "text": ""},
         {"id": 2, "source": "X", "title": "", "url": "https://x/2", "text": "b"}]
TOPIC = {"ids": [2, 1], "category": "新しい知識", "heading": "h", "summary": "s", "body_md": "b"}


class Picks(unittest.TestCase):
    def test_merge_joins_sources_and_drops_seen_and_non_http(self):
        rows = [{"source": "Zenn", "title": "a", "url": "https://z/1", "text": ""},
                {"source": "はてブ", "title": "a2", "url": "https://z/1?utm_source=x", "text": ""},
                {"source": "X", "title": "old", "url": "https://x/old", "text": ""},
                {"source": "X", "title": "bad", "url": "javascript:1", "text": ""}]
        got = picks.merge(rows, {"https://x/old"})
        self.assertEqual([(i["id"], i["url"], i["source"]) for i in got], [(1, "https://z/1", "Zenn / はてブ")])

    def test_seen_ignores_the_same_day_so_a_rerun_keeps_its_items(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "seen.txt")
            with open(path, "w") as f:
                f.write("2026-01-01 https://a\n2026-01-02 https://b\n")
            self.assertEqual(picks.read_seen(path, "2026-01-02"), {"https://a"})
            self.assertEqual(picks.read_seen(path + ".none", "2026-01-02"), set())

    def test_build_takes_urls_from_items(self):
        d = picks.build("2026-01-02", ITEMS, [TOPIC])
        self.assertEqual(d["topics"][0]["sources"], [{"title": "[X] ", "url": "https://x/2", "kind": "post"},
                                                     {"title": "[Zenn] a", "url": "https://z/1", "kind": "article"}])
        self.assertEqual(d["items"][1]["name"], "https://x/2")
        self.assertEqual(d["title"], "今日の記事 (2026-01-02)")

    def test_build_rejects_bad_topics(self):
        for bad, message in (([], "empty"), ([{**TOPIC, "ids": [9]}], "not in items"), ([{**TOPIC, "category": "x"}], "category"),
                             ([{**TOPIC, "body_md": ""}], "body_md"), ([TOPIC, TOPIC], "same article")):
            with self.assertRaisesRegex(SystemExit, message):
                picks.build("2026-01-02", ITEMS, bad)


if __name__ == "__main__":
    unittest.main()
