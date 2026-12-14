"""知乎：搜索 + 回答/文章 + 评论（一级/二级），不依赖 MediaCrawler。

同样在页面上下文里调接口，cookie 由浏览器带上。
未登录也能拿到部分数据；带 cookie 能提高完整度。
"""
from __future__ import annotations

import re

from .core import make_record

TAG = re.compile(r"<[^>]+>")


def _clean(s: str) -> str:
    return TAG.sub("", s or "").replace("&amp;", "&").replace("&quot;", '"').strip()


async def _get(page, url: str) -> dict:
    from .session import page_fetch
    r = await page_fetch(page, url)
    return r.get("json") or {}


async def _search(page, keyword: str, *, limit: int = 20, offset: int = 0) -> list[dict]:
    import urllib.parse
    q = urllib.parse.quote(keyword)
    data = await _get(page, "https://www.zhihu.com/api/v4/search_v3"
                            f"?t=general&q={q}&correction=1&offset={offset}&limit={limit}")
    out = []
    for item in data.get("data") or []:
        obj = item.get("object") or {}
        if item.get("type") != "search_result" or not obj:
            continue
        typ = obj.get("type")
        if typ == "answer":
            out.append({"type": "answer", "id": obj.get("id"),
                        "question_id": (obj.get("question") or {}).get("id"),
                        "title": _clean((obj.get("question") or {}).get("name") or ""),
                        "excerpt": _clean(obj.get("excerpt") or ""),
                        "author": ((obj.get("author") or {}).get("name")) or "",
                        "vote": obj.get("voteup_count"),
                        "comments": obj.get("comment_count"),
                        "time": obj.get("created_time"),
                        "url": f"https://www.zhihu.com/question/{question_of(obj)}/answer/{obj.get('id')}"})
        elif typ == "article":
            out.append({"type": "article", "id": obj.get("id"), "question_id": None,
                        "title": _clean(obj.get("title") or ""),
                        "excerpt": _clean(obj.get("excerpt") or ""),
                        "author": ((obj.get("author") or {}).get("name")) or "",
                        "vote": obj.get("voteup_count"),
                        "comments": obj.get("comment_count"),
                        "time": obj.get("created"),
                        "url": f"https://zhuanlan.zhihu.com/p/{obj.get('id')}"})
    return [x for x in out if x["id"]]


def question_of(obj: dict) -> str:
    return str((obj.get("question") or {}).get("id") or "")


async def _comments(page, kind: str, cid: str, *, pages: int = 3,
                    limit: int = 20) -> tuple[list[dict], int]:
    """kind: answer | article。返回 (一级评论, 平台报告数)。"""
    base = ("https://www.zhihu.com/api/v4/answers/" if kind == "answer"
            else "https://www.zhihu.com/api/v4/articles/") + f"{cid}/comments"
    out: list[dict] = []
    offset, total, reported = 0, 0, 0
    for _ in range(pages):
        data = await _get(page, f"{base}?limit={limit}&offset={offset}&order=normal")
        if data.get("error"):
            break
        batch = data.get("data") or []
        if not isinstance(batch, list):
            break
        paging = data.get("paging") or {}
        cc = data.get("common_counts")
        if isinstance(cc, dict):
            reported = reported or int(cc.get("total") or 0)
        if not batch:
            break
        out.extend(batch)
        total += len(batch)
        if paging.get("is_end"):
            break
        offset += limit
    return out, reported


async def _child_comments(page, cid: str, *, limit: int = 20) -> list[dict]:
    data = await _get(page, "https://www.zhihu.com/api/v4/comments/"
                            f"{cid}/child_comments?limit={limit}&offset=0")
    got = data.get("data")
    return got if isinstance(got, list) else []


async def collect(page, keywords: list[str], *, per_keyword: int = 20,
                  max_items: int = 20, comment_pages: int = 5,
                  child_limit: int = 20, search_pages: int = 3,
                  log=print) -> list[dict]:
    items: dict[str, dict] = {}
    for kw in keywords:
        for pn in range(max(1, search_pages)):
            got = await _search(page, kw, limit=per_keyword, offset=pn * per_keyword)
            if not got:
                break
            answers = [x for x in got if x["type"] == "answer"]
            articles = [x for x in got if x["type"] == "article"]
            log(f"  zhihu 搜索「{kw}」第 {pn+1} 页 → {len(got)} 条"
                f"（回答 {len(answers)} / 文章 {len(articles)}）")
            for it in answers + articles:
                items.setdefault(f'{it["type"]}:{it["id"]}', it)
            if len(items) >= max_items:
                break
        if len(items) >= max_items:
            break

    picked = list(items.values())[:max_items]
    recs: list[dict] = []
    for i, it in enumerate(picked, 1):
        pid = f'{it["type"]}:{it["id"]}'
        recs.append(make_record(
            "zhihu", "post", pid,
            text=it.get("excerpt") or "",
            author=it.get("author") or "", time=it.get("time"),
            like=it.get("vote"), url=it.get("url") or "",
            source="zhihu:api",
            extra={"title": it.get("title") or "", "content_type": it["type"],
                   "comment_count": it.get("comments") or 0},
        ))
        top, reported = await _comments(page, it["type"], str(it["id"]),
                                        pages=comment_pages)
        n1 = n2 = 0
        # 接口不下发子评论数量，这里只对高赞的前几条尝试拉一次子评论
        child_budget = min(5, len(top))
        for c in top:
            cid = str(c.get("id"))
            author = ((c.get("author") or {}).get("member") or {}).get("name") \
                if isinstance(c.get("author"), dict) else ""
            recs.append(make_record(
                "zhihu", "comment", cid, root_id=pid, parent_id=pid,
                relation="reply", text=_clean((c.get("content") or "")),
                author=author or "", time=c.get("created_time"),
                like=c.get("vote_count"), url=it.get("url") or "",
                source="zhihu:api",
                extra={"child_count": (c.get("child_comment_count") or 0)},
            ))
            n1 += 1
            if child_budget > 0 and (c.get("vote_count") or 0) >= 3:
                child_budget -= 1
                for ch in await _child_comments(page, cid, limit=child_limit):
                    chid = str(ch.get("id"))
                    cha = ((ch.get("author") or {}).get("member") or {}).get("name") \
                        if isinstance(ch.get("author"), dict) else ""
                    recs.append(make_record(
                        "zhihu", "comment", chid, root_id=pid, parent_id=cid,
                        relation="reply", text=_clean(ch.get("content") or ""),
                        author=cha or "", time=ch.get("created_time"),
                        like=ch.get("vote_count"), url=it.get("url") or "",
                        source="zhihu:api",
                    ))
                    n2 += 1
        log(f"  [{i}/{len(picked)}] {pid} 一级 {n1} / 二级 {n2}（平台报 {reported}）")
    return recs
