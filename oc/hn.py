"""Hacker News：Algolia 公开接口，无需登录。

搜索帖 → 取评论树（items/{id} 递归 kids），父子关系天然存在。
"""
from __future__ import annotations

import re

from .core import make_record

API = "https://hn.algolia.com/api/v1"
TAG = re.compile(r"<[^>]+>")


def _clean(s: str) -> str:
    return TAG.sub(" ", s or "").replace("&quot;", '"').replace("&#x27;", "'") \
        .replace("&amp;", "&").replace("&gt;", ">").replace("&lt;", "<").strip()


def search(fetch, query: str, *, since: int | None = None, limit: int = 30) -> list[dict]:
    params = {"query": query, "tags": "story", "hitsPerPage": limit}
    if since:
        params["numericFilters"] = f"created_at_i>{since}"
    data = fetch.get_json(f"{API}/search", params=params)
    return data.get("hits") or []


def _item(fetch, item_id: int) -> dict:
    return fetch.get_json(f"{API}/items/{item_id}")


def _walk(node: dict, *, parent: str, root: str, out: list[dict], depth: int = 0) -> None:
    for kid in node.get("children") or []:
        if not kid or kid.get("type") != "comment":
            continue
        kid_id = str(kid.get("id"))
        out.append(make_record(
            "hn", "comment", kid_id, root_id=root, parent_id=parent,
            relation="reply", text=_clean(kid.get("text") or "")[:6000],
            author=kid.get("author") or "",
            time=kid.get("created_at_i"), like=None,
            url=f"https://news.ycombinator.com/item?id={kid_id}",
            source="hn:algolia",
            extra={"depth_hint": depth},
        ))
        if kid.get("children"):
            _walk(kid, parent=kid_id, root=root, out=out, depth=depth + 1)


def collect(fetch, terms: list[str], *, limit: int = 20, with_comments: bool = True,
            max_threads: int = 5, log=print) -> list[dict]:
    stories: dict[str, dict] = {}
    for t in terms:
        got = search(fetch, t, limit=limit)
        log(f"  hn 搜索「{t}」→ {len(got)} 条")
        for h in got:
            if h.get("objectID"):
                stories.setdefault(str(h["objectID"]), h)
    recs: list[dict] = []
    picked = list(stories.values())[:limit]
    for s in picked:
        sid = str(s["objectID"])
        recs.append(make_record(
            "hn", "post", sid,
            text=_clean(s.get("story_text") or s.get("title") or ""),
            author=s.get("author") or "", time=s.get("created_at_i"),
            like=s.get("points"), url=s.get("url") or f"https://news.ycombinator.com/item?id={sid}",
            source="hn:algolia",
            extra={"title": s.get("title") or "", "comment_count": s.get("num_comments") or 0},
        ))
    if with_comments:
        for s in picked[:max_threads]:
            sid = str(s["objectID"])
            try:
                node = _item(fetch, int(sid))
            except RuntimeError:
                continue
            before = len(recs)
            _walk(node, parent=sid, root=sid, out=recs)
            log(f"  hn {sid} 评论 {len(recs) - before}（平台报 {s.get('num_comments')}）")
    return recs
