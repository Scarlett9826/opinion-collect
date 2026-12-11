"""WeChat public-account (公众号) articles and 留言.

Design priority: **文章必须抓得到**. 评论是可选的附加项：
  * 只有开启留言的文章才有，且页面只展示"精选留言"，不等于全部评论；
  * 评论接口需要文章页下发的 __biz / mid / comment_id 与访客 cookie；
  * 拿不到时明确记为 unavailable，绝不写成"0 条评论"。

Article discovery is out of scope here — Sogou WeChat search returns an empty
body to non-browser clients on this network, so the caller supplies article
URLs (copy from WeChat) or exports them from another collector.
"""
from __future__ import annotations

import json
import re
import urllib.parse

from .core import Fetcher, make_record

COMMENT_API = "https://mp.weixin.qq.com/mp/appmsg_comment"

# WeChat writes these as `var biz = ""||"MzIw..."` on real pages, so the value
# is the last quoted token, not the first one.
VAR_PATTERNS = {
    "biz": r'var\s+biz\s*=[^;]*?"([A-Za-z0-9_=+/]{8,})"',
    "appmsgid": r'var\s+appmsgid\s*=[^;]*?"(\d{6,})"',
    "mid": r'var\s+mid\s*=[^;]*?"(\d{6,})"',
    "idx": r'var\s+idx\s*=[^;]*?"(\d+)"',
    # 单双引号都有；写成 '...' || '0' 时取第一个
    "comment_id": r'comment_id\s*=\s*[\'"](\d{6,})[\'"]',
    "ct": r'var\s+ct\s*=\s*"(\d{10})"',
    # 真实页面是 var nickname = htmlDecode("数字生命卡兹克")
    "nickname": r'var\s+nickname\s*=\s*(?:htmlDecode\()?["\']([^"\']{1,80})["\']',
    "user_name": r'var\s+user_name\s*=\s*["\'](gh_[a-z0-9]+)["\']',
    "title": r'var\s+msg_title\s*=\s*"([^"]{0,200})"',
}

ERROR_MARKERS = {
    "expired": ("链接已过期", "该链接已过期"),
    "deleted": ("该内容已被发布者删除", "此内容因违规无法查看", "内容已删除"),
    "verify": ("环境异常", "完成验证后即可继续访问"),
    "bad_param": ("参数错误",),
}

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"[ \t\r\f\v]+")


def _clean(html: str) -> str:
    text = TAG_RE.sub("\n", html)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
            .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    lines = [WS_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def classify_error(html: str) -> str | None:
    for kind, markers in ERROR_MARKERS.items():
        if any(m in html for m in markers):
            return kind
    return None


def parse_article(html: str) -> dict:
    meta: dict = {}
    for key, pat in VAR_PATTERNS.items():
        m = re.search(pat, html)
        meta[key] = m.group(1) if m else None

    if not meta.get("nickname"):
        m = re.search(r'id="js_name"[^>]*>(.*?)<', html, re.S)
        if m:
            meta["nickname"] = _clean(m.group(1)).replace("\n", " ").strip()

    if not meta.get("title"):
        m = re.search(r'<h1[^>]*class="rich_media_title"[^>]*>(.*?)</h1>', html, re.S)
        if not m:
            m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', html)
        if m:
            meta["title"] = _clean(m.group(1)).replace("\n", " ").strip()
    if meta.get("title"):
        meta["title"] = meta["title"].replace("\\x26", "&").replace("\\", "")

    body = ""
    start = html.find('id="js_content"')
    if start != -1:
        start = html.find(">", start) + 1
        end = len(html)
        for marker in ("<script", 'id="js_pc_qr_code"', 'class="qr_code_pc_outer"',
                       'id="js_cmt_area"', 'id="js_article_bottom_bar"'):
            pos = html.find(marker, start)
            if pos != -1:
                end = min(end, pos)
        body = _clean(html[start:end])
    meta["content"] = body

    meta["error"] = classify_error(html) if not body else None
    meta["article_id"] = meta.get("appmsgid") or meta.get("mid")
    meta["comments_available"] = bool(
        meta.get("biz") and meta.get("article_id") and meta.get("comment_id"))
    return meta


def fetch_article(fetch: Fetcher, url: str) -> tuple[dict, str]:
    """Fetch one article. status: ok | expired | deleted | verify | bad_param | error:<x>."""
    try:
        code, body = fetch.get(url, accept="text/html")
    except RuntimeError as e:
        return {}, f"error:{type(e).__name__}"
    if code != 200:
        return {}, f"error:http{code}"
    meta = parse_article(body.decode("utf-8", "replace"))
    if meta.get("error"):
        return meta, meta["error"]
    if not meta.get("content") or len(meta["content"]) < 80:
        return meta, "error:empty-body"
    return meta, "ok"


def fetch_comments(fetch: Fetcher, meta: dict, *, limit: int = 100) -> tuple[list[dict], str]:
    """Return (raw comment nodes, status). status: ok | unavailable | error:<msg>."""
    if not meta.get("comments_available"):
        return [], "unavailable"
    params = {
        "action": "getcomment", "__biz": meta["biz"],
        "appmsgid": meta["article_id"], "idx": meta.get("idx") or "1",
        "comment_id": meta["comment_id"], "offset": 0, "limit": limit,
        "f": "json",
    }
    url = f"{COMMENT_API}?{urllib.parse.urlencode(params)}"
    try:
        status, body = fetch.get(url, accept="application/json")
    except RuntimeError:
        return [], "error:request"
    if status != 200 or not body:
        return [], f"error:http{status}"
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return [], "error:not-json"
    if not isinstance(data, dict):
        return [], "error:shape"
    base = data.get("base_resp") or {}
    ret = base.get("ret") if isinstance(base, dict) else None
    if ret not in (None, 0):
        msg = (base.get("errmsg") or "").strip() if isinstance(base, dict) else ""
        return [], f"error:ret{ret}{(':' + msg) if msg else ''}"
    elected = data.get("elected_comment") or data.get("comment") or []
    if not isinstance(elected, list):
        return [], "error:shape"
    return elected, "ok"


def _replies(node: dict) -> list[dict]:
    rep = node.get("reply") or node.get("reply_list") or []
    if isinstance(rep, dict):
        rep = [rep]
    return [r for r in rep if isinstance(r, dict)] if isinstance(rep, list) else []


def _sec(v):
    s = str(v or "")
    return int(s) if s.isdigit() and len(s) >= 10 else None


def to_records(posts: list[dict], comments_by_post: dict[str, list[dict]],
               status_by_post: dict[str, str]) -> list[dict]:
    recs: list[dict] = []
    for p in posts:
        pid = str(p.get("id"))
        recs.append(make_record(
            "wechat", "post", pid,
            text=(p.get("content") or "")[:20000],
            author=p.get("nickname") or p.get("account") or "",
            time=p.get("time"),
            url=p.get("url") or "",
            source="wechat:article",
            extra={"title": p.get("title") or "",
                   "comments_status": status_by_post.get(pid, "unavailable"),
                   "comment_count": p.get("comment_count") or 0},
        ))
        for i, node in enumerate(comments_by_post.get(pid, [])):
            cid = str(node.get("id") or node.get("comment_id") or f"{pid}-c{i}")
            recs.append(make_record(
                "wechat", "comment", cid,
                root_id=pid, parent_id=pid,
                text=node.get("content") or "",
                author=node.get("nick_name") or node.get("nickname") or "",
                time=_sec(node.get("create_time")),
                like=node.get("like_num") if isinstance(node.get("like_num"), int) else None,
                url=p.get("url") or "",
                source="wechat:comment",
                extra={"selected": True},
            ))
            for j, rep in enumerate(_replies(node)):
                rid = str(rep.get("id") or rep.get("comment_id") or f"{cid}-r{j}")
                recs.append(make_record(
                    "wechat", "comment", rid,
                    root_id=pid, parent_id=cid,
                    text=rep.get("content") or "",
                    author=rep.get("nick_name") or rep.get("nickname") or "",
                    time=_sec(rep.get("create_time")),
                    like=rep.get("like_num") if isinstance(rep.get("like_num"), int) else None,
                    url=p.get("url") or "",
                    source="wechat:comment-reply",
                    extra={"selected": True},
                ))
    return recs
