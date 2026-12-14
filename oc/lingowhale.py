"""语鲸（lingowhale.com）：按公众号/RSS 频道取文章列表。

语鲸把公众号与 RSS 统一成「频道」，并且已经做了 AI 摘要。
本站能提供的是 **标题 + AI 摘要 + 发布时间**，不返回原文链接与正文
（详情接口未公开，`/feed/entry` 等路由均 404）。

因此这里采集的是"报道了什么、什么倾向"，不是全文。
记录里标 `summary_only: true`，分析时必须按此口径使用。
"""
from __future__ import annotations

import asyncio

from .core import make_record

BASE = "https://api-public.lingowhale.com/api/lingowhale/v1"
HOME = "https://lingowhale.com/home"

# 默认关注的 AI 媒体频道（语鲸里通常以 "-RSS" 或 "-公众号" 结尾）
DEFAULT_CHANNELS = [
    "量子位", "机器之心", "新智元", "36氪", "AI前线",
    "硅星人", "夕小瑶科技说", "智东西", "雷峰网",
]

TOKEN_JS = """() => ({
    at: localStorage['Extension-AuthToken'] || '',
    ac: localStorage['Extension-AccessToken'] || '',
    u:  localStorage['Extension-UID'] || '',
    b:  localStorage['Extension-BID'] || '',
    g:  localStorage['Extension-Guest-Id'] || '',
})"""


async def _headers(page) -> dict:
    tok = await page.evaluate(TOKEN_JS)
    return {"auth-token": tok["at"], "access-token": tok["ac"], "u-id": tok["u"],
            "b-id": tok["b"], "guest-id": tok["g"],
            "web-site": "web", "imei": "fingerPrint-web"}


async def search_channels(page, keyword: str, *, limit: int = 10) -> list[dict]:
    h = await _headers(page)
    r = await page.context.request.post(f"{BASE}/subscription_channel/search", headers=h,
                                        data={"keyword": keyword, "limit": limit, "cursor": ""})
    j = await r.json()
    return ((j.get("data") or {}).get("channels")) or []


async def feed(page, channel_ids: list[str], *, limit: int = 20,
               cursor: str = "") -> tuple[list[dict], str, bool]:
    h = await _headers(page)
    r = await page.context.request.post(f"{BASE}/feed/subscription", headers=h,
                                        data={"sort_type": 2, "channel_ids": channel_ids,
                                              "limit": limit, "cursor": cursor,
                                              "filter_unread": False})
    j = await r.json()
    if j.get("code") != 0:
        raise SystemExit(f"lingowhale: 接口拒绝（code={j.get('code')} {j.get('msg')}）")
    d = j.get("data") or {}
    return d.get("feed_list") or [], d.get("cursor") or "", bool(d.get("has_more"))


def _clean(s: str) -> str:
    import re
    return re.sub(r"<[^>]+>", "", s or "").strip()


async def collect(page, terms: list[str], *, channels: list[str] | None = None,
                  per_channel: int = 20, pages: int = 1, log=print) -> list[dict]:
    await page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(5000)

    names = channels or DEFAULT_CHANNELS
    picked: dict[str, str] = {}
    for name in names:
        try:
            got = await search_channels(page, name, limit=10)
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"  lingowhale 搜索「{name}」失败 {type(e).__name__}")
            continue
        # 必须名称包含关键词，否则宁可不选（避免把「机器之心」错配成「量子位」）
        best = next((c for c in got if name in (c.get("name") or "")), None)
        if best:
            picked[best["channel_id"]] = best.get("name") or name
            log(f"  频道「{name}」→ {best.get('name')} ({best['channel_id'][:8]})")
        await asyncio.sleep(0.6)

    if not picked:
        log("lingowhale: 没找到任何频道")
        return []

    lowered = [t.lower() for t in terms]
    recs: list[dict] = []
    seen: set[str] = set()
    for cid, cname in picked.items():
        items: list[dict] = []
        cursor = ""
        try:
            for _ in range(max(1, pages)):
                batch, cursor, more = await feed(page, [cid], limit=per_channel, cursor=cursor)
                items.extend(batch)
                if not more or not batch:
                    break
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log(f"  [{cname}] 拉取失败 {type(e).__name__}")
            continue
        hit = 0
        for it in items:
            eid = str(it.get("entry_id") or "")
            if not eid or eid in seen:
                continue
            blob = f'{it.get("title","")} {it.get("abstract","")}'.lower()
            if not any(k in blob for k in lowered):
                continue
            seen.add(eid)
            hit += 1
            recs.append(make_record(
                "wechat", "post", eid,
                text=_clean(it.get("abstract") or ""),
                author=cname, time=(int(it["pub_time"]) if str(it.get("pub_time") or "").isdigit() else None),
                like=None, url="", source="lingowhale:feed",
                extra={"title": _clean(it.get("title") or ""),
                       "channel": cname, "entry_id": eid,
                       "summary_only": True,
                       "note": "语鲸仅提供标题与 AI 摘要，无原文链接与正文"},
            ))
        log(f"  [{cname}] 拉取 {len(items)} 条，命中关键词 {hit} 条")
        await asyncio.sleep(0.8)
    return recs
