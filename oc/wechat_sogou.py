"""微信公众号：经搜狗微信搜索发现文章，再在真实浏览器里打开。

这是目前唯一验证可用的「按关键词发现公众号文章」的通道。
要点（来自实测踩坑）：
  * 必须用**有头**浏览器 + 持久化 profile，无头会拿到空页；
  * 搜狗会出验证码，需要人工在窗口里点一下；
  * 搜狗结果链接是跳转链，必须在同一浏览器里跟随，才能落到 mp.weixin.qq.com。
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from .core import make_record

SEARCH_URL = "https://weixin.sogou.com/weixin?type=2&query={q}&ie=utf8"

PARSE_LIST_JS = """els => els.map(li => {
    const a = li.querySelector('h3 a');
    const acc = li.querySelector('a.account') || li.querySelector('.s-p a');
    const s2 = li.querySelector('.s2');
    const info = li.querySelector('.txt-info');
    return {
        title: a ? a.innerText.trim() : '',
        link: a ? a.getAttribute('href') : '',
        account: acc ? acc.innerText.trim() : '',
        date: s2 ? s2.innerText.trim() : '',
        summary: info ? info.innerText.trim() : ''
    };
}).filter(x => x.title)"""

ARTICLE_JS = """() => {
    const q = (s) => document.querySelector(s);
    return {
        title: q('#activity-name')?.innerText?.trim() || '',
        account: q('#js_name')?.innerText?.trim() || '',
        publish_time: q('#publish_time')?.innerText?.trim() || '',
        author: q('#js_author_name')?.innerText?.trim() || '',
        content: q('#js_content')?.innerText?.trim() || ''
    };
}"""


def _log(msg: str, log) -> None:
    log(f"[{datetime.now():%H:%M:%S}] {msg}")


async def wait_results(page, *, max_wait: int = 300, log=print) -> bool:
    """等结果出现；遇到验证码就提示人工处理，期间不刷新。"""
    waited, prompted = 0, False
    while waited < max_wait:
        html = await page.content()
        if "antispider" in page.url or "请依次点击" in html or "antispider" in html:
            if not prompted:
                _log("搜狗要求验证码，请在打开的窗口里完成验证（会一直等）", log)
                prompted = True
            await asyncio.sleep(3)
            waited += 3
            continue
        if await page.locator("ul.news-list li").count() > 0:
            return True
        await asyncio.sleep(2)
        waited += 2
    return False


async def fetch_article(page, link: str) -> dict:
    if link.startswith("/"):
        link = "https://weixin.sogou.com" + link
    try:
        await page.goto(link, wait_until="domcontentloaded", timeout=30000)
        try:
            await page.wait_for_url("**mp.weixin.qq.com/**", timeout=15000)
        except Exception:  # noqa: BLE001
            pass
        data = await page.evaluate(ARTICLE_JS)
        data["url"] = page.url
        return data
    except Exception as e:  # noqa: BLE001
        return {"url": link, "error": str(e)[:200]}


async def collect(page, queries: list[str], *, max_per_query: int = 10,
                  gap: float = 2.0, log=print) -> list[dict]:
    recs: list[dict] = []
    seen: set[str] = set()
    for q in queries:
        _log(f"搜狗搜索「{q}」", log)
        try:
            resp = await page.goto(SEARCH_URL.format(q=q),
                                   wait_until="domcontentloaded", timeout=30000)
            body = await resp.text() if resp else ""
        except Exception as e:  # noqa: BLE001
            _log(f"  打开失败：{type(e).__name__}", log)
            continue
        # 搜狗搜索接口目前直接返回 200 + 空响应，等下去没有意义
        if resp and resp.status == 200 and len(body) < 50:
            _log("  搜狗搜索接口返回空响应（Content-Length: 0），该通道已被服务端关闭；"
                 "改用 --discover（热文榜）或 --url/--url-file 提供链接", log)
            return recs
        if not await wait_results(page, log=log):
            _log(f"  「{q}」无结果或被拦", log)
            continue
        items = (await page.eval_on_selector_all("ul.news-list li", PARSE_LIST_JS))[:max_per_query]
        _log(f"  结果 {len(items)} 条", log)
        for it in items:
            art = await fetch_article(page, it["link"])
            if not art.get("content"):
                _log(f"  跳过（无正文）：{it.get('title','')[:30]}", log)
                continue
            url = art.get("url") or ""
            if url in seen:
                continue
            seen.add(url)
            title = art.get("title") or it.get("title") or ""
            recs.append(make_record(
                "wechat", "post", url.rsplit("/", 1)[-1].split("?")[0] or url[-16:],
                text=art["content"], author=art.get("account") or it.get("account") or "",
                time=None, like=None, url=url, source="wechat:sogou",
                extra={"title": title, "account": art.get("account") or it.get("account") or "",
                       "publish_time": art.get("publish_time") or it.get("date") or "",
                       "summary": it.get("summary") or "", "keyword": q},
            ))
            _log(f"  · {title[:36]} | {len(art['content'])} 字", log)
            await asyncio.sleep(gap)
        await asyncio.sleep(gap)
    return recs
