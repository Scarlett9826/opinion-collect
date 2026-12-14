"""公众号文章发现：目前唯一稳定可用的第三方入口是「今日热榜」的微信热文榜。

搜狗微信、必应/谷歌/DDG/Yandex 的 site: 查询、360、头条、神马、wemp、传送门
在当前网络下要么返回空、要么无直链；夸克有结果但要过滑块验证。

热榜给的是「当下热文」，不是按关键词检索全站，因此用法是：
拉热榜 → 按关键词过滤标题 → 抓正文。命中率取决于话题是否上榜。
"""
from __future__ import annotations

import re

TOPHUB_WECHAT = "https://tophub.today/n/WnBe01o371"   # 微信 · 24小时热文
LINK_RE = re.compile(r"https://mp\.weixin\.qq\.com/s\?[^\"'<>\s]+")


def tophub_links(fetch, *, limit: int = 40) -> list[str]:
    status, body = fetch.get(TOPHUB_WECHAT, accept="text/html")
    if status != 200 or not body:
        return []
    html = body.decode("utf-8", "replace").replace("&amp;", "&")
    seen: dict[str, None] = {}
    for m in LINK_RE.finditer(html):
        seen.setdefault(m.group(0), None)
    return list(seen)[:limit]


def filter_by_terms(urls: list[str], terms: list[str]) -> list[str]:
    """标题级粗筛：链接里没有标题，这里只做 URL 去重，真正的过滤交给抓取后判定。"""
    return urls
