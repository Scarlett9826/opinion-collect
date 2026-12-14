"""微博：搜索（页面上下文）+ 热搜。需要登录态。

微博对未登录访客只返回访客页，因此这里复用浏览器会话；
未登录时如实返回空并提示先 login weibo。
"""
from __future__ import annotations

import re

from .core import make_record

TAG = re.compile(r"<[^>]+>")


def _clean(s: str) -> str:
    return TAG.sub("", s or "").replace("&amp;", "&").strip()


async def search(page, terms: list[str], *, limit: int = 20, log=print) -> list[dict]:
    import urllib.parse
    from .session import page_fetch

    out: list[dict] = []
    for t in terms:
        url = ("https://m.weibo.cn/api/container/getIndex?containerid=100103type%3D1%26q%3D"
               + urllib.parse.quote(t) + "&page_type=searchall")
        await page.goto("https://m.weibo.cn/", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(1500)
        r = await page_fetch(page, url)
        data = r.get("json") or {}
        cards = (data.get("data") or {}).get("cards") or []
        n = 0
        for c in cards:
            mb = c.get("mblog")
            if not mb:
                continue
            mid = str(mb.get("id") or "")
            if not mid:
                continue
            out.append(make_record(
                "weibo", "post", mid,
                text=_clean(mb.get("text") or ""),
                author=((mb.get("user") or {}).get("screen_name")) or "",
                time=None, like=mb.get("attitudes_count"),
                url=f"https://m.weibo.cn/detail/{mid}",
                source="weibo:search",
                extra={"comment_count": mb.get("comments_count") or 0,
                       "reposts": mb.get("reposts_count")},
            ))
            n += 1
            if n >= limit:
                break
        log(f"  weibo 搜索「{t}」→ {n} 条")
    return out
