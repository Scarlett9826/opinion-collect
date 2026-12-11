"""X 采集：持久化浏览器登录 + GraphQL 响应捕获。

为什么用持久化 profile 而不是每次都塞 cookie：
  auth_token/ct0 会过期，过期后 X 不弹登录框，而是静默返回 403 或空时间线，
  很难判断"是没数据还是没登录"。持久化 profile 只需人工登录一次，
  之后用同一个 profile 启动就是已登录态。

采集方式与上游 crawler-playbook 一致：打开搜索/主页 URL，
捕获 SearchTimeline / TweetDetail 的 JSON 响应再解析，不依赖私有接口。
"""
from __future__ import annotations

import asyncio
import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

TWEET_URL = "https://x.com/{}/status/{}"


# ------------------------------------------------------------------ parse

def walk_tweets(obj, acc: list[dict]) -> None:
    """递归取出 GraphQL 响应里的 tweet 对象。"""
    if isinstance(obj, dict):
        tn = obj.get("__typename")
        if tn == "TweetWithVisibilityResults" and isinstance(obj.get("tweet"), dict):
            walk_tweets(obj["tweet"], acc)
            return
        if tn == "Tweet" and isinstance(obj.get("legacy"), dict):
            acc.append(obj)
        for v in obj.values():
            walk_tweets(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            walk_tweets(v, acc)


def parse_time(s: str | None) -> int | None:
    """'Wed Dec 10 12:00:00 +0000 2026' -> epoch."""
    if not s:
        return None
    try:
        return int(datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y").timestamp())
    except ValueError:
        return None


def normalize(res: dict) -> dict | None:
    leg = res.get("legacy") or {}
    tid = res.get("rest_id") or leg.get("id_str")
    if not tid:
        return None
    user = (res.get("core") or {}).get("user_results", {}).get("result", {}) or {}
    ucore = user.get("core") or {}
    uleg = user.get("legacy") or {}
    screen = ucore.get("screen_name") or uleg.get("screen_name") or ""
    text = leg.get("full_text") or ""
    note = ((res.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}
    if note.get("text"):
        text = note["text"]
    return {
        "id": str(tid),
        "text": text,
        "author": screen,
        "name": ucore.get("name") or uleg.get("name") or "",
        "time": parse_time(leg.get("created_at")),
        "like": leg.get("favorite_count"),
        "reply_count": leg.get("reply_count"),
        "retweet_count": leg.get("retweet_count"),
        "quote_count": leg.get("quote_count"),
        "in_reply_to": leg.get("in_reply_to_status_id_str"),
        "quoted_id": leg.get("quoted_status_id_str"),
        "conversation_id": leg.get("conversation_id_str"),
        "url": TWEET_URL.format(screen or "i", tid),
        "lang": leg.get("lang"),
    }


# ------------------------------------------------------------------ browser

async def _has_auth(ctx) -> bool:
    for c in await ctx.cookies("https://x.com"):
        if c.get("name") == "auth_token" and c.get("value"):
            return True
    return False


async def login(profile_dir: str, *, timeout_s: int = 600) -> bool:
    """打开浏览器让人工登录；检测到 auth_token 后返回 True。"""
    from playwright.async_api import async_playwright

    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            profile_dir, channel="chrome", headless=False,
            user_agent=UA, locale="en-US", viewport={"width": 1280, "height": 950})
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("https://x.com/login", wait_until="domcontentloaded", timeout=45000)
        print("请在打开的窗口里完成登录（登录成功后会自动继续）…", flush=True)
        waited = 0
        ok = False
        while waited < timeout_s:
            await page.wait_for_timeout(3000)
            waited += 3
            if await _has_auth(ctx):
                ok = True
                break
            if waited % 30 == 0:
                print(f"  等待中… {waited}s", flush=True)
        print("登录成功，会话已保存到 " + profile_dir if ok else "超时：未检测到登录态", flush=True)
        await ctx.close()
        return ok


async def _scrape_targets(page, targets: list[str], *, max_scrolls: int,
                          log=print) -> list[dict]:
    """逐个目标页滚动并抽取 DOM 推文；顺带收 GraphQL 响应（如果还有）。"""
    from . import xdom

    collected: dict[str, dict] = {}
    for url in targets:
        payloads: list[dict] = []

        async def on_resp(resp, _sink=payloads):
            if "SearchTimeline" in resp.url or "UserTweets" in resp.url:
                try:
                    _sink.append(await resp.json())
                except Exception:
                    pass

        page.on("response", lambda r: asyncio.create_task(on_resp(r)))
        log(f"  x open: {url[:88]}")
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(7000)
            for _ in range(max_scrolls):
                await page.mouse.wheel(0, 2400)
                await page.wait_for_timeout(1800)
        except Exception as e:  # noqa: BLE001
            log(f"    open failed: {type(e).__name__}")
            continue

        # 1) DOM（当前实际可用的通道）
        try:
            raw = await page.evaluate(xdom.EXTRACT_JS)
        except Exception:  # noqa: BLE001
            raw = []
        for r in xdom.to_records(raw):
            collected.setdefault(r["id"], r)

        # 2) GraphQL（若某天恢复，自动合并，字段更全）
        acc: list[dict] = []
        for p in payloads:
            walk_tweets(p, acc)
        for res in acc:
            d = normalize(res)
            if not d:
                continue
            if d["id"] in collected:
                continue
            collected[d["id"]] = None  # 先去重，下面统一转
            collected[d["id"]] = _tweet_record(d)

        log(f"    total {len(collected)}")
        await page.wait_for_timeout(800)
    return [r for r in collected.values() if r]


def _tweet_record(t: dict) -> dict:
    from .core import make_record
    reply_to = str(t.get("in_reply_to") or "").strip()
    quoted = str(t.get("quoted_id") or "").strip()
    conv = str(t.get("conversation_id") or "").strip()
    if reply_to:
        kind, parent, relation = "comment", reply_to, "reply"
    elif quoted:
        kind, parent, relation = "post", "", "quote"
    else:
        kind, parent, relation = "post", "", "root"
    extra = {"conversation_id": conv, "reply_count": t.get("reply_count"),
             "retweet_count": t.get("retweet_count"), "quote_count": t.get("quote_count"),
             "comment_count": t.get("reply_count") or 0}
    if quoted:
        extra["quote_of"] = quoted
    return make_record("x", kind, t["id"], root_id=conv or (t["id"] if kind == "post" else ""),
                       parent_id=parent, relation=relation, text=t.get("text") or "",
                       author=t.get("author") or "", time=t.get("time"), like=t.get("like"),
                       url=t.get("url") or "", source="x:graphql", extra=extra)


async def collect(profile_dir: str, targets: list[str], *, headless: bool = True,
                  max_scrolls: int = 4, with_replies: bool = False,
                  max_threads: int = 5, log=print) -> list[dict]:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            profile_dir, channel="chrome", headless=headless,
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
            user_agent=UA, locale="en-US", viewport={"width": 1280, "height": 950})
        if not await _has_auth(ctx):
            await ctx.close()
            raise SystemExit(
                f"X 未登录：profile {profile_dir} 没有 auth_token。\n"
                f"先运行：python3 opinion_collect.py login x --profile {profile_dir}")
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        rows = await _scrape_targets(page, targets, max_scrolls=max_scrolls, log=log)
        if with_replies and rows:
            posts = [r for r in rows if r["kind"] == "post"]
            rows += await expand_threads(page, posts, limit=max_threads,
                                         max_scrolls=max_scrolls, log=log)
        await ctx.close()
    return rows


async def collect_with_cookies(cookies: list[dict], targets: list[str], *,
                               max_scrolls: int = 4, headless: bool = True,
                               with_replies: bool = False, max_threads: int = 5,
                               log=print) -> list[dict]:
    from playwright.async_api import async_playwright

    import tempfile
    async with async_playwright() as pw:
        # 用持久化上下文而不是一次性 context：后者更容易被判为自动化
        ctx = await pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="xck-"), channel="chrome", headless=headless,
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
            user_agent=UA, locale="en-US", viewport={"width": 1280, "height": 950})
        await ctx.add_cookies(cookies)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        rows = await _scrape_targets(page, targets, max_scrolls=max_scrolls, log=log)
        if with_replies and rows:
            posts = [r for r in rows if r["kind"] == "post"]
            rows += await expand_threads(page, posts, limit=max_threads,
                                         max_scrolls=max_scrolls, log=log)
        await ctx.close()
    return rows


async def collect_cdp(cdp_url: str, targets: list[str], *, max_scrolls: int = 4,
                      cookies: list[dict] | None = None, with_replies: bool = False,
                      max_threads: int = 5, log=print) -> list[dict]:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        if cookies:
            await ctx.add_cookies(cookies)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        rows = await _scrape_targets(page, targets, max_scrolls=max_scrolls, log=log)
        if with_replies and rows:
            posts = [r for r in rows if r["kind"] == "post"]
            rows += await expand_threads(page, posts, limit=max_threads,
                                         max_scrolls=max_scrolls, log=log)
        # 注意：不关闭用户自己的浏览器
        return rows


def load_cookie_file(path: str) -> list[dict]:
    """Netscape cookies.txt -> Playwright cookie list（仅 x.com）。"""
    out: list[dict] = []
    p = Path(path)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, cpath, secure, expires, name, value = parts[:7]
        if "x.com" not in domain:
            continue
        item = {"name": name, "value": value, "domain": domain if domain.startswith(".") else "." + domain,
                "path": cpath or "/", "secure": secure.upper() == "TRUE"}
        if expires.isdigit() and int(expires) > 0:
            item["expires"] = int(expires)
        out.append(item)
    return out


def to_records(tweets: list[dict]) -> list[dict]:
    """统一 schema：in_reply_to 建父边，quoted_id 标引用。"""
    from .core import make_record

    recs: list[dict] = []
    for t in tweets:
        reply_to = str(t.get("in_reply_to") or "").strip()
        quoted = str(t.get("quoted_id") or "").strip()
        conv = str(t.get("conversation_id") or "").strip()
        if reply_to:
            kind, parent, relation = "comment", reply_to, "reply"
        elif quoted:
            kind, parent, relation = "post", "", "quote"
        else:
            kind, parent, relation = "post", "", "root"
        extra = {
            "conversation_id": conv,
            "reply_count": t.get("reply_count"),
            "retweet_count": t.get("retweet_count"),
            "quote_count": t.get("quote_count"),
            "comment_count": t.get("reply_count") or 0,
        }
        if quoted:
            extra["quote_of"] = quoted
        recs.append(make_record(
            "x", kind, t["id"], root_id=conv or (t["id"] if kind == "post" else ""),
            parent_id=parent, relation=relation, text=t.get("text") or "",
            author=t.get("author") or "", time=t.get("time"), like=t.get("like"),
            url=t.get("url") or "", source="x:browser", extra=extra))
    return recs

async def expand_threads(page, posts: list[dict], *, limit: int = 5,
                         max_scrolls: int = 2, log=print) -> list[dict]:
    """逐条打开推文详情页，抽取回复。

    X 目前的详情页把回复平铺渲染（DOM 里无嵌套，也没有 `in_reply_to` 字段），
    因此只能确定"谁回复了这条主帖"，无法可靠区分回复的回复。
    这里一律建为一级评论，并在 extra 里标 `depth_confidence: low`，
    不做启发式猜测。
    """
    from . import xdom
    from .core import make_record

    out: list[dict] = []
    seen: set[str] = set()
    for post in posts[:limit]:
        tid = post.get("id")
        url = post.get("url") or ""
        if not tid or not url:
            continue
        log(f"  thread: {url[:80]}")
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(5000)
            for _ in range(max_scrolls):
                await page.mouse.wheel(0, 2200)
                await page.wait_for_timeout(1500)
            raw = await page.evaluate(xdom.EXTRACT_JS)
        except Exception as e:  # noqa: BLE001
            log(f"    failed: {type(e).__name__}")
            continue
        n = 0
        for item in raw:
            parts = xdom.split_article(item)
            rid = str(item.get("id") or "")
            if not rid or rid == tid or rid in seen:
                continue
            body = parts["body"] or ""
            if not body or body.startswith("Ad"):
                continue
            seen.add(rid)
            out.append(make_record(
                "x", "comment", rid, root_id=tid, parent_id=tid,
                relation="reply", text=body, author=parts["handle"],
                time=xdom.parse_relative(parts["time_label"]),
                url=f"https://x.com/{parts['handle'] or 'i'}/status/{rid}",
                source="x:dom-thread",
                extra={"time_label": parts["time_label"],
                       "time_approx": True, "depth_confidence": "low",
                       "note": "详情页回复平铺渲染，无法区分回复的回复"},
            ))
            n += 1
        log(f"    +{n} replies")
    return out
