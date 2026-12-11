"""Tests for the unified schema, depth resolution, adapters and audit."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oc import bridge, keywords, reddit, wechat  # noqa: E402
from oc.core import audit, make_record, resolve_depth  # noqa: E402

P = "xiaohongshu"


def rec(kind, id, parent="", platform=P, **kw):
    return make_record(platform, kind, id, parent_id=parent, **kw)


class DepthTests(unittest.TestCase):
    def test_levels(self):
        rows = resolve_depth([
            rec("post", "p1"),
            rec("comment", "c1", "p1"),
            rec("comment", "c2", "c1"),
            rec("comment", "c3", "c2"),
        ])
        self.assertEqual([r["depth"] for r in rows], [0, 1, 2, 3])

    def test_orphan_is_not_promoted(self):
        rows = resolve_depth([
            rec("post", "p1"),
            rec("comment", "c1", "missing-parent"),
        ])
        self.assertEqual(rows[1]["depth"], -1)
        self.assertEqual(rows[1]["extra"]["depth_reason"], "orphan")

    def test_cycle_does_not_hang(self):
        rows = resolve_depth([
            rec("post", "p1"),
            rec("comment", "a", "b"),
            rec("comment", "b", "a"),
        ])
        self.assertEqual(rows[1]["depth"], -1)
        self.assertEqual(rows[2]["depth"], -1)

    def test_missing_parent_field(self):
        rows = resolve_depth([rec("comment", "lonely", "")])
        self.assertEqual(rows[0]["depth"], -1)


class AuditTests(unittest.TestCase):
    def test_counts(self):
        rows = resolve_depth([
            rec("post", "p1", extra={"comment_count": 10}),
            rec("comment", "c1", "p1"),
            rec("comment", "c2", "c1"),
            rec("comment", "c3", "c2"),
            rec("comment", "orphan", "nope"),
        ])
        a = audit(rows)[P]
        self.assertEqual((a["posts"], a["level1"], a["level2"], a["deeper"]),
                         (1, 1, 1, 1))
        self.assertEqual(a["unresolved"], 1)
        self.assertEqual(a["reported_comments"], 10)
        self.assertAlmostEqual(a["level1_coverage"], 0.1)
        self.assertTrue(a["has_level2"])

    def test_empty_platform(self):
        a = audit([])["reddit"]
        self.assertEqual(a["posts"], 0)
        self.assertIsNone(a["level1_coverage"])


class RedditMappingTests(unittest.TestCase):
    def test_parent_prefixes(self):
        self.assertEqual(reddit._parent_of("t3_abc"), "abc")
        self.assertEqual(reddit._parent_of("t1_def"), "def")
        self.assertEqual(reddit._parent_of("ghi"), "ghi")
        self.assertEqual(reddit._parent_of(""), "")

    def test_second_level_is_rebuilt(self):
        posts = [{"id": "p1", "subreddit": "LocalLLaMA", "title": "t",
                  "num_comments": 2, "created_utc": 1700000000,
                  "permalink": "/r/x/p1", "author": "u"}]
        comments = {"p1": [
            {"id": "c1", "parent_id": "t3_p1", "body": "a", "created_utc": 1700000001},
            {"id": "c2", "parent_id": "t1_c1", "body": "b", "created_utc": 1700000002},
        ]}
        rows = resolve_depth(reddit.to_records(posts, comments))
        depths = {r["id"]: r["depth"] for r in rows}
        self.assertEqual(depths, {"p1": 0, "c1": 1, "c2": 2})


class WechatParseTests(unittest.TestCase):
    HTML = """
    <html><body>
      <h1 id="activity-name">标题</h1>
      <div id="js_content"><p>第一段</p><p>第二段 &amp; 更多</p></div>
      <script>
        var biz = "Mzg5NjQ1MjM0";
        var appmsgid = "2650000001";
        var idx = "1";
        var comment_id = "1234567890";
        var msg_title = "实测标题";
        var ct = "1790000000";
      </script>
    </body></html>
    """

    def test_parse(self):
        meta = wechat.parse_article(self.HTML)
        self.assertEqual(meta["biz"], "Mzg5NjQ1MjM0")
        self.assertEqual(meta["appmsgid"], "2650000001")
        self.assertTrue(meta["comments_available"])
        self.assertIn("第一段", meta["content"])
        self.assertIn("&", meta["content"])

    def test_unavailable_when_no_comment_id(self):
        meta = wechat.parse_article("<html><body>无参数</body></html>")
        self.assertFalse(meta["comments_available"])

    def test_real_world_variants(self):
        """Live page writes `var nickname = htmlDecode("...")` and single-quoted comment_id."""
        html = """
        <div id="js_content"><p>正文内容足够长的一段文字，用来通过长度检查。</p></div>
        <script>
          var biz = "MzIyMzA5NjEyMA==" || "";
          var appmsgid = "2647689241" || '' || '';
          var mid = "2647689241" || "";
          var idx = "1";
          var ct = "1796774689";
          var nickname = htmlDecode("数字生命卡兹克");
          var user_name = "gh_94dba26f8ca0";
          var comment_id = '4818119612779413505' || '0';
        </script>
        """
        meta = wechat.parse_article(html)
        self.assertEqual(meta["nickname"], "数字生命卡兹克")
        self.assertEqual(meta["user_name"], "gh_94dba26f8ca0")
        self.assertEqual(meta["comment_id"], "4818119612779413505")
        self.assertTrue(meta["comments_available"])
        self.assertEqual(meta["article_id"], "2647689241")

    def test_nested_reply_becomes_level2(self):
        posts = [{"id": "a1", "title": "t", "content": "body", "url": "u"}]
        comments = {"a1": [{
            "content": "一級", "nick_name": "甲", "create_time": "1790000001",
            "reply": {"content": "二級", "nick_name": "乙", "create_time": "1790000002"},
        }]}
        rows = resolve_depth(wechat.to_records(posts, comments, {"a1": "ok"}))
        depths = {r["id"]: r["depth"] for r in rows if r["kind"] == "comment"}
        self.assertEqual(sorted(depths.values()), [1, 2])


class BridgeTests(unittest.TestCase):
    def test_media_crawler_raw_maps_parent_comment(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d = root / "xiaohongshu" / "xhs" / "jsonl"
            d.mkdir(parents=True)
            (d / "search_contents_2026-10-26.jsonl").write_text(json.dumps({
                "note_id": "n1", "title": "T", "desc": "D", "nickname": "A",
                "liked_count": "1.2万", "time": "1790000000000",
                "comment_count": "3",
                "note_url": "https://x/n1"}) + "\n", encoding="utf-8")
            (d / "search_comments_2026-10-26.jsonl").write_text("\n".join(
                json.dumps(x) for x in [
                    {"comment_id": "c1", "parent_comment_id": "",
                     "note_id": "n1", "content": "L1", "nickname": "B",
                     "like_count": "3", "create_time": "1790000001000"},
                    {"comment_id": "c2", "parent_comment_id": "c1",
                     "note_id": "n1", "content": "L2", "nickname": "C",
                     "like_count": "0", "create_time": "1790000002000"},
                ]) + "\n", encoding="utf-8")
            rows = resolve_depth(bridge.load("xiaohongshu", root))
            by_id = {r["id"]: r for r in rows}
            self.assertEqual(by_id["n1"]["like"], 12000)
            self.assertEqual(by_id["c1"]["depth"], 1)
            self.assertEqual(by_id["c2"]["depth"], 2)
            self.assertEqual(by_id["c2"]["parent_id"], "c1")


class WechatRealPageTests(unittest.TestCase):
    """Parsing checked against real mp.weixin.qq.com markup, not invented HTML."""

    FIX = Path(__file__).resolve().parent / "fixtures"

    def test_real_article(self):
        html = (self.FIX / "wechat_article.html").read_text(encoding="utf-8", errors="replace")
        meta = wechat.parse_article(html)
        self.assertEqual(meta["biz"], "MzIwOTc2ODc1NQ==")
        self.assertEqual(meta["article_id"], "2247484727")
        self.assertEqual(meta["nickname"], "示例公众号")
        self.assertEqual(meta["idx"], "1")
        self.assertIsNone(meta["error"])
        self.assertGreater(len(meta["content"]), 500)
        self.assertTrue(meta["comments_available"])

    def test_real_expired_page(self):
        html = (self.FIX / "wechat_expired.html").read_text(encoding="utf-8", errors="replace")
        meta = wechat.parse_article(html)
        self.assertEqual(meta["error"], "expired")
        self.assertEqual(meta["content"], "")
        self.assertFalse(meta["comments_available"])

    def test_error_markers(self):
        self.assertEqual(wechat.classify_error("环境异常，完成验证后即可继续访问"), "verify")
        self.assertEqual(wechat.classify_error("该内容已被发布者删除"), "deleted")
        self.assertEqual(wechat.classify_error("参数错误"), "bad_param")
        self.assertIsNone(wechat.classify_error("正常正文"))


class KeywordPlanTests(unittest.TestCase):
    def test_company_detection(self):
        self.assertEqual(keywords.find_company("Kimi K3")[0], "moonshot")
        self.assertEqual(keywords.find_company("GLM-5.2")[0], "zhipu")
        self.assertEqual(keywords.find_company("DeepSeek V4")[0], "deepseek")
        self.assertIsNone(keywords.find_company("某不存在的模型")[0])

    def test_variants(self):
        v = keywords.model_variants("Kimi K3.1 Pro")
        self.assertIn("Kimi K3.1 Pro", v)
        self.assertIn("KimiK3.1Pro", v)
        self.assertIn("Kimi K3.1", v)  # 去掉 Pro 的族名
        self.assertEqual(len(v), len(set(v)))

    def test_plan_has_accounts_events_queries(self):
        p = keywords.build_plan("Kimi K3", days=14)
        self.assertEqual(p["company_key"], "moonshot")
        self.assertIn("杨植麟", p["keywords"]["people"])
        self.assertIn("Kimi_Moonshot", p["accounts"]["x"])
        self.assertIn("月之暗面", p["accounts"]["wechat"])
        self.assertTrue(any("发布会" in e for e in p["events"]))
        self.assertIn("from:Kimi_Moonshot", p["queries"]["x"]["from"])
        self.assertTrue(p["queries"]["reddit"])
        self.assertEqual(p["window"]["until"] - p["window"]["since"], 14 * 86400)

    def test_handle_and_event_injection(self):
        p = keywords.build_plan("GLM-5.2", extra_handles=["@foo"], extra_events=["云栖大会 2026"])
        self.assertIn("foo", p["accounts"]["x"])
        self.assertIn("云栖大会 2026", p["events"])

    def test_unknown_company_is_flagged(self):
        p = keywords.build_plan("Mystery-1")
        self.assertIsNone(p["company_key"])
        self.assertTrue(p["notes"])
        self.assertIn("Mystery-1", p["keywords"]["model"])

    def test_search_terms_include_events(self):
        p = keywords.build_plan("Kimi K3")
        terms = keywords.search_terms(p)
        self.assertIn("Kimi K3", terms)
        self.assertTrue(any("发布会" in t for t in terms))


class OfficialMappingTests(unittest.TestCase):
    def test_records_are_official_posts(self):
        from oc import official
        from oc.core import PLATFORMS, NO_COMMENT_PLATFORMS
        self.assertIn("official", PLATFORMS)
        self.assertIn("official", NO_COMMENT_PLATFORMS)


class ReportTests(unittest.TestCase):
    def _rows(self):
        return resolve_depth([
            make_record("official", "post", "hf:x", text="x" * 300,
                        time=1790000000, url="u",
                        extra={"subsource": "huggingface", "title": "org/model"}),
            make_record("bilibili", "post", "p1", text="标题", like=10,
                        extra={"title": "t", "comment_count": 4}),
            make_record("bilibili", "comment", "c1", parent_id="p1"),
            make_record("bilibili", "comment", "c2", parent_id="c1"),
        ])

    def test_sections_and_gaps(self):
        from oc import report
        md, bundle = report.build(self._rows(), {"query": "X1",
                                                 "window": {"since_iso": "a", "until_iso": "b"}})
        self.assertIn("# X1 · 采集结果", md)
        self.assertIn("## 官方物料", md)
        self.assertIn("## 评论层级与覆盖率", md)
        self.assertIn("## 缺口", md)
        self.assertIn("huggingface", md)
        self.assertEqual(bundle["stats"]["bilibili"]["level2"], 1)
        # 没有数据的平台要出现在缺口里
        self.assertIn("reddit", md)

    def test_markdown_escapes_newlines(self):
        from oc import report
        md, _ = report.build(self._rows(), None)
        self.assertNotIn("\n\n\n", md)


class StatusTests(unittest.TestCase):
    def test_raw_paths(self):
        import opinion_collect as oc
        self.assertEqual(oc.raw_path(Path("/d"), "x"), Path("/d/raw/x.jsonl"))


class XParseTests(unittest.TestCase):
    def _tweet(self, tid, **leg):
        base = {"full_text": "t", "created_at": "Wed Dec 10 12:00:00 +0000 2026",
                "favorite_count": 5, "reply_count": 2, "conversation_id_str": tid}
        base.update(leg)
        return {"__typename": "Tweet", "rest_id": tid,
                "core": {"user_results": {"result": {"core": {"screen_name": "Kimi_Moonshot",
                                                              "name": "Kimi"}}}},
                "legacy": base}

    def test_walk_nested_payload(self):
        from oc import xbrowser
        payload = {"data": {"search": {"timeline": {"entries": [
            {"content": {"itemContent": {"tweet_results": {"result": self._tweet("1")}}}},
            {"content": {"itemContent": {"tweet_results": {
                "result": {"__typename": "TweetWithVisibilityResults",
                           "tweet": self._tweet("2")}}}}},
        ]}}}}
        acc = []
        xbrowser.walk_tweets(payload, acc)
        self.assertEqual(sorted(r["rest_id"] for r in acc), ["1", "2"])

    def test_normalize_fields(self):
        from oc import xbrowser
        d = xbrowser.normalize(self._tweet("123"))
        self.assertEqual(d["id"], "123")
        self.assertEqual(d["author"], "Kimi_Moonshot")
        self.assertGreater(d["time"], 0)
        self.assertEqual(d["like"], 5)

    def test_reply_and_quote_become_edges(self):
        from oc import xbrowser
        tweets = [
            xbrowser.normalize(self._tweet("1")),
            xbrowser.normalize(self._tweet("2", in_reply_to_status_id_str="1")),
            xbrowser.normalize(self._tweet("3", quoted_status_id_str="1")),
        ]
        rows = resolve_depth(xbrowser.to_records(tweets))
        by = {r["id"]: r for r in rows}
        self.assertEqual(by["1"]["kind"], "post")
        self.assertEqual(by["2"]["kind"], "comment")
        self.assertEqual(by["2"]["depth"], 1)
        self.assertEqual(by["3"]["relation"], "quote")
        self.assertEqual(by["1"]["depth"], 0)

    def test_parse_time_formats(self):
        from oc import xbrowser
        self.assertIsNone(xbrowser.parse_time("not a date"))
        self.assertGreater(xbrowser.parse_time("Mon Jan 01 00:00:00 +0000 2024"), 0)


class XDomTests(unittest.TestCase):
    def test_relative_time(self):
        from oc import xdom
        now = 1796000000
        self.assertEqual(xdom.parse_relative("2h", now), now - 7200)
        self.assertEqual(xdom.parse_relative("3d", now), now - 3 * 86400)
        self.assertIsNone(xdom.parse_relative("", now))
        self.assertGreater(xdom.parse_relative("Dec 2", now), 0)

    def test_split_and_records(self):
        from oc import xdom
        raw = {"id": "123", "author": "Kimi_Moonshot", "pinned": False,
               "text": "Kimi.ai\n@Kimi_Moonshot\nOct 24\nMeet Kimi K3.1 Pro\nsecond line\n1.2K\n34"}
        parts = xdom.split_article(raw)
        self.assertEqual(parts["handle"], "Kimi_Moonshot")
        self.assertEqual(parts["time_label"], "Oct 24")
        self.assertIn("Meet Kimi K3.1 Pro", parts["body"])
        self.assertNotIn("1.2K", parts["body"])
        recs = xdom.to_records([raw])
        self.assertEqual(recs[0]["platform"], "x")
        self.assertEqual(recs[0]["kind"], "post")
        self.assertEqual(recs[0]["author"], "Kimi_Moonshot")

    def test_video_duration_line_dropped(self):
        from oc import xdom
        raw = {"id": "9", "author": "a", "text": "A\n@a\n2h\n00:00\nreal text\n99"}
        self.assertIn("real text", xdom.split_article(raw)["body"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
