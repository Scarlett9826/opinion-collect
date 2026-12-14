"""B站：搜索视频 + 结构化评论（一级/二级），不依赖 MediaCrawler。

做法：用真实浏览器打开 bilibili.com，在**页面上下文**里 fetch 公开接口，
这样 cookie、指纹、来源头都由浏览器自己带上，无需逆向签名。
"""
from __future__ import annotations

import re

from .core import make_record

TAG = re.compile(r"<[^>]+>")


def _clean(s: str) -> str:
    return TAG.sub("", s or "").replace("&amp;", "&").replace("&quot;", '"').strip()


async def _search(page, keyword: str, *, page_no: int = 1) -> list[dict]:
    import urllib.parse
    url = ("https://api.bilibili.com/x/web-interface/wbi/search/type?"
           f"search_type=video&keyword={urllib.parse.quote(keyword)}&page={page_no}")
    r = await _fetch(page, url)
    data = (r.get("json") or {}).get("data") or {}
    items = data.get("result") or []
    out = []
    for it in items:
        bvid = it.get("bvid")
        if not bvid:
            continue
        out.append({
            "bvid": bvid,
            "title": _clean(it.get("title") or ""),
            "author": it.get("author") or "",
            "play": it.get("play") or 0,
            "time": it.get("pubdate"),
            "url": f"https://www.bilibili.com/video/{bvid}",
            "desc": _clean(it.get("description") or ""),
        })
    return out


async def _fetch(page, url: str) -> dict:
    from .session import page_fetch
    return await page_fetch(page, url)


async def _aid(page, bvid: str) -> tuple[int | None, dict]:
    r = await _fetch(page, f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    d = (r.get("json") or {}).get("data") or {}
    return d.get("aid"), d


async def _replies(page, aid: int, *, pages: int = 3, ps: int = 20) -> tuple[list[dict], int]:
    """返回 (一级评论列表, 平台报告的总数)。每条一级评论带 replies 子列表。"""
    out: list[dict] = []
    total = 0
    for pn in range(1, pages + 1):
        url = (f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}"
               f"&pn={pn}&ps={ps}&sort=2")
        r = await _fetch(page, url)
        d = (r.get("json") or {}).get("data") or {}
        if r.get("status") != 200 or not d:
            break
        total = max(total, int((d.get("page") or {}).get("count") or 0))
        batch = d.get("replies") or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < ps:
            break
    return out, total


async def _sub_replies(page, aid: int, root: int, *, pages: int = 1, ps: int = 20) -> list[dict]:
    subs: list[dict] = []
    for pn in range(1, pages + 1):
        url = (f"https://api.bilibili.com/x/v2/reply/reply?type=1&oid={aid}"
               f"&root={root}&pn={pn}&ps={ps}")
        r = await _fetch(page, url)
        d = (r.get("json") or {}).get("data") or {}
        batch = d.get("replies") or []
        if not batch:
            break
        subs.extend(batch)
    return subs


def _comment_record(c, *, bvid: str, bvid_url: str, parent: str, like_key="like") -> dict:
    cid = str(c.get("rpid") or c.get("rpid_str") or "")
    content = ((c.get("content") or {}).get("message") or "")
    member = (c.get("member") or {})
    return make_record(
        "bilibili", "comment", cid,
        root_id=bvid, parent_id=parent, relation="reply",
        text=content, author=member.get("uname") or "",
        time=c.get("ctime"), like=c.get(like_key),
        url=f"{bvid_url}#reply{cid}",
        source="bilibili:api",
        extra={"sub_count": (c.get("rcount") or 0)},
    )


async def collect(page, keywords: list[str], *, per_keyword: int = 20,
                  max_videos: int = 20, reply_pages: int = 5,
                  sub_reply_pages: int = 2, search_pages: int = 3,
                  log=print) -> list[dict]:
    """按关键词搜视频（分页），再逐个取评论。"""
    videos: dict[str, dict] = {}
    for kw in keywords:
        for pn in range(1, max(1, search_pages) + 1):
            got = await _search(page, kw, page_no=pn)
            if not got:
                break
            log(f"  bilibili 搜索「{kw}」第 {pn} 页 → {len(got)} 条")
            for v in got:
                videos.setdefault(v["bvid"], v)
            if len(videos) >= max_videos:
                break
        if len(videos) >= max_videos:
            break

    picked = list(videos.values())[:max_videos]
    recs: list[dict] = []
    for i, v in enumerate(picked, 1):
        aid, detail = await _aid(page, v["bvid"])
        if not aid:
            continue
        stat = detail.get("stat") or {}
        recs.append(make_record(
            "bilibili", "post", v["bvid"],
            text=v.get("desc") or detail.get("desc") or "",
            author=(detail.get("owner") or {}).get("name") or v.get("author") or "",
            time=detail.get("pubdate") or v.get("time"),
            like=stat.get("like"), url=v["url"],
            source="bilibili:api",
            extra={"title": detail.get("title") or v.get("title") or "",
                   "comment_count": stat.get("reply") or 0,
                   "view": stat.get("view"), "danmaku": stat.get("danmaku")},
        ))
        top, reported = await _replies(page, aid, pages=reply_pages)
        n1 = n2 = 0
        for c in top:
            rid = str(c.get("rpid") or "")
            recs.append(_comment_record(c, bvid=v["bvid"], bvid_url=v["url"], parent=v["bvid"]))
            n1 += 1
            subs = c.get("replies") or []
            if (c.get("rcount") or 0) > len(subs) and sub_reply_pages:
                subs = await _sub_replies(page, aid, int(rid), pages=sub_reply_pages)
            for s in subs:
                recs.append(_comment_record(s, bvid=v["bvid"], bvid_url=v["url"], parent=rid))
                n2 += 1
        log(f"  [{i}/{len(picked)}] {v['bvid']} 一级 {n1} / 二级 {n2}（平台报 {reported}）")
    return recs
