"""热搜 / 热榜：微博、X、抖音。

抖音走公开榜单接口（无需签名）；微博与 X 用已登录的浏览器页面上下文取，
因为两家的热搜接口都要会话 cookie。
"""
from __future__ import annotations

from .core import make_record

DOUYIN_HOT = "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/"
WEIBO_HOT_API = "https://weibo.com/ajax/side/hotSearch"
X_TRENDING_URL = "https://x.com/explore/tabs/trending"


def douyin(fetch, *, limit: int = 30) -> list[dict]:
    data = fetch.get_json(DOUYIN_HOT)
    words = data.get("word_list") or []
    out = []
    for i, w in enumerate(words[:limit], 1):
        text = w.get("word") or ""
        if not text:
            continue
        out.append(make_record(
            "douyin", "post", f"hot:{i}:{text[:20]}",
            text=text, author="", time=None, like=w.get("hot_value"),
            url=f"https://www.douyin.com/search/{text}",
            source="douyin:hot",
            extra={"title": text, "rank": i, "hot_value": w.get("hot_value"),
                   "kind": "hotsearch"},
        ))
    return out


async def weibo(page, *, limit: int = 30) -> list[dict]:
    from .session import page_fetch
    await page.goto("https://weibo.com/", wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(2500)
    r = await page_fetch(page, WEIBO_HOT_API)
    data = (r.get("json") or {}).get("data") or {}
    realtime = data.get("realtime") or []
    out = []
    for i, w in enumerate(realtime[:limit], 1):
        text = w.get("word") or ""
        if not text:
            continue
        out.append(make_record(
            "weibo", "post", f"hot:{i}:{text[:20]}",
            text=text, author="", time=None, like=w.get("num"),
            url=f"https://s.weibo.com/weibo?q=%23{text}%23",
            source="weibo:hot",
            extra={"title": text, "rank": i, "hot_value": w.get("num"),
                   "label": w.get("label_name"), "kind": "hotsearch"},
        ))
    return out


TREND_JS = "() => document.body.innerText"


def parse_trending(text: str, limit: int = 30) -> list[tuple[int, str, str]]:
    """把 Explore 页的文本解析成 (排名, 趋势名, 体量)。

    页面结构是每 4 行一组：排名 / 分类 / 名称 / 帖子数。
    """
    lines = [ln.strip() for ln in (text or "").splitlines()]
    start = next((i for i, ln in enumerate(lines) if "Trending today" in ln), -1)
    if start < 0:
        return []
    out: list[tuple[int, str, str]] = []
    i = start + 1
    while i < len(lines) - 2 and len(out) < limit:
        rank, cat, name = lines[i], lines[i + 1], lines[i + 2]
        vol = lines[i + 3] if i + 3 < len(lines) else ""
        if rank.isdigit():
            out.append((int(rank), name, vol))
            i += 4
        else:
            i += 1
    return out


async def x_trending(page, *, limit: int = 30) -> list[dict]:
    await page.goto(X_TRENDING_URL, wait_until="domcontentloaded", timeout=60000)
    text = ""
    for _ in range(8):  # 趋势是异步渲染的，等到出现为止
        await page.wait_for_timeout(2000)
        text = await page.evaluate(TREND_JS)
        if "Trending today" in (text or ""):
            break
    out = []
    for rank, name, vol in parse_trending(text, limit=limit):
        if not name:
            continue
        out.append(make_record(
            "x", "post", f"trend:{rank}:{name[:20]}",
            text=name, author="", time=None, like=None,
            url="https://x.com/search?q=" + name.replace(" ", "%20").replace("#", "%23"),
            source="x:trending",
            extra={"title": name, "rank": rank, "volume": vol, "kind": "trending"},
        ))
    return out
