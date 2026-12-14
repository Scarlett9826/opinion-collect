#!/usr/bin/env python3
"""opinion-collect — one CLI for six platforms, level-1 and level-2 comments.

    # 1) collect (each writes data/raw/<platform>.jsonl in the unified shape)
    python3 opinion_collect.py collect reddit --query "Kimi K3" \
        --subreddit LocalLLaMA --subreddit singularity --limit 60
    python3 opinion_collect.py collect wechat --from-playbook
    python3 opinion_collect.py collect wechat --url "https://mp.weixin.qq.com/s/..."

    # 2) import platforms that already have a working collector in crawler-playbook
    python3 opinion_collect.py import xiaohongshu --playbook ~/path/crawler-playbook
    python3 opinion_collect.py import bilibili    --playbook ~/path/crawler-playbook
    python3 opinion_collect.py import zhihu       --playbook ~/path/crawler-playbook
    python3 opinion_collect.py import x           --playbook ~/path/crawler-playbook

    # 3) merge + audit (depth is recomputed from parent links)
    python3 opinion_collect.py normalize
    python3 opinion_collect.py audit
"""
from __future__ import annotations

import argparse
import json
import urllib.parse
from datetime import datetime, timezone
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oc import (bridge, chrome, keywords, official, reddit, wechat,  # noqa: E402
                 xsource)
from oc.core import merge_jsonl  # noqa: E402
from oc.core import (NO_COMMENT_PLATFORMS, PLATFORMS, Fetcher, audit,  # noqa: E402
                     audit_markdown, read_jsonl, resolve_depth, write_jsonl)

_XB = "https://x.com"
BRIDGED = ("xiaohongshu", "bilibili", "zhihu")


def log(msg: str) -> None:
    print(msg, flush=True)


def raw_path(data: Path, platform: str) -> Path:
    return data / "raw" / f"{platform}.jsonl"


def collect_x(data: Path, args) -> int:
    import asyncio
    from oc import xbrowser

    plan = load_plan(data, args.plan)
    queries: list[str] = []
    if plan:
        q = plan.get("queries", {}).get("x", {})
        handles = [h.replace("from:", "") for h in q.get("from", [])]
        # 账号矩阵优先：先按人抓，再按关键词抓
        queries += [f"from:{h}" for h in handles if h]
        queries += q.get("search", [])[:args.max_queries]
    if args.query:
        queries.insert(0, args.query)
    queries = list(dict.fromkeys(queries))
    if not queries:
        log("x: 没有检索词，用 --query 或先运行 plan")
        return 1

    since = getattr(args, "since", None) or (plan or {}).get("window", {}).get("since")
    until = getattr(args, "until", None) or (plan or {}).get("window", {}).get("until")

    # 把 plan 里的账号矩阵与关键词翻译成页面目标
    targets: list[str] = []
    for h in (plan or {}).get("accounts", {}).get("x", []):
        targets.append(f"https://x.com/{h.lstrip('@')}")
    for q in queries:
        if q.startswith("from:"):
            targets.append(f"{_XB}/{q[5:].lstrip(chr(64))}")
        else:
            span = ""
            if since:
                span += f" since:{datetime.fromtimestamp(since, tz=timezone.utc):%Y-%m-%d}"
            if until:
                span += f" until:{datetime.fromtimestamp(until, tz=timezone.utc):%Y-%m-%d}"
            targets.append("https://x.com/search?q="
                           f"{urllib.parse.quote(q + span)}&f=live")
    targets = list(dict.fromkeys(targets))
    log(f"x: {len(targets)} 个页面目标（账号 {len((plan or {}).get('accounts', {}).get('x', []))} 个）")

    try:
        if getattr(args, "cdp", ""):
            log(f"x: 接管 CDP 浏览器 {args.cdp}")
            cookies = chrome.cookies_from_chrome() if args.from_chrome else None
            tweets = asyncio.run(xbrowser.collect_cdp(
                args.cdp, targets, max_scrolls=args.max_scrolls, cookies=cookies,
                with_replies=getattr(args,'with_replies',False),
                max_threads=getattr(args,'max_threads',5), log=log))
        elif getattr(args, "from_chrome", False):
            cookies = chrome.cookies_from_chrome()
            if not chrome.has_x_session(cookies):
                log("x: 没能从 Chrome 读到有效的 x.com 登录态。")
                log(chrome.chrome_debug_hint())
                return 1
            log(f"x: 复用本机 Chrome 登录态（{len(cookies)} 条 cookie）")
            tweets = asyncio.run(xbrowser.collect_with_cookies(
                cookies, targets, max_scrolls=args.max_scrolls,
                headless=args.headless,
                with_replies=getattr(args,'with_replies',False),
                max_threads=getattr(args,'max_threads',5), log=log))
        elif getattr(args, "cookie", ""):
            cookies = xbrowser.load_cookie_file(args.cookie)
            if not cookies:
                log(f"x: {args.cookie} 里没有 x.com 的 cookie")
                return 1
            log(f"x: 用 {len(cookies)} 条 cookie 采集")
            tweets = asyncio.run(xbrowser.collect_with_cookies(
                cookies, targets, max_scrolls=args.max_scrolls,
                headless=args.headless,
                with_replies=getattr(args,'with_replies',False),
                max_threads=getattr(args,'max_threads',5), log=log))
        else:
            log(f"x: 用持久化 profile {args.profile} 采集")
            tweets = asyncio.run(xbrowser.collect(
                args.profile, targets, max_scrolls=args.max_scrolls,
                headless=args.headless,
                with_replies=getattr(args,'with_replies',False),
                max_threads=getattr(args,'max_threads',5), log=log))
    except SystemExit as e:
        log(str(e))
        return 1

    rows = tweets
    # 按时间窗过滤；相对时间解析失败的保留（宁多勿漏）
    if since or until:
        kept, dropped = [], 0
        for r in rows:
            ts = r.get("time")
            if ts is None or ((not since or ts >= since) and (not until or ts <= until)):
                kept.append(r)
            else:
                dropped += 1
        if dropped:
            newest = max((r.get("time") or 0) for r in rows) or 0
            from datetime import datetime as _dt, timezone as _tz
            log(f"x: 窗口外丢弃 {dropped} 条（抓到的最近一条 "
                f"{_dt.fromtimestamp(newest, tz=_tz.utc):%Y-%m-%d}）")
        rows = kept
    merge_jsonl(raw_path(data, "x"), rows)
    log(f"x: {len(rows)} 条记录 -> {raw_path(data, 'x')}")
    return 0


def cmd_login(args) -> int:
    import asyncio
    from oc import login_sites, xbrowser
    if args.platform == "x":
        ok = asyncio.run(xbrowser.login(args.profile))
    else:
        ok = asyncio.run(login_sites.login(args.profile, args.platform, log=log))
    log(f"会话目录：{args.profile}")
    return 0 if ok else 1



# ------------------------------------------------------------------ 原生站点

SITE_CONF = {
    "bilibili": {"home": "https://www.bilibili.com/", "domain": "bilibili.com"},
    "zhihu": {"home": "https://www.zhihu.com/", "domain": "zhihu.com"},
    "xiaohongshu": {"home": "https://www.xiaohongshu.com", "domain": "xiaohongshu.com"},
    "weibo": {"home": "https://m.weibo.cn/", "domain": "weibo.com"},
    "douyin": {"home": "https://www.douyin.com/", "domain": "douyin.com"},
}


def collect_plain(data: Path, args, site: str) -> int:
    """HN / YouTube：不需要浏览器的两个源。"""
    from oc import hn, youtube

    plan = load_plan(data, args.plan)
    terms = keywords.search_terms(plan) if plan else []
    if args.query:
        terms.insert(0, args.query)
    terms = [x for x in dict.fromkeys(terms) if x][:getattr(args, "max_queries", 5)]
    if not terms:
        log(f"{site}: 没有检索词，用 --query 或先运行 plan")
        return 1
    fetch = Fetcher(min_interval=1.0, retries=3, timeout=45)
    if site == "hn":
        rows = hn.collect(fetch, terms, limit=args.max_items * 4,
                          max_threads=args.max_items, log=log)
    else:
        rows = youtube.collect(terms, max_videos=args.max_items,
                               max_comments=args.comment_limit or 300, log=log)
    merge_jsonl(raw_path(data, site), rows)
    log(f"{site}: {len(rows)} 条记录 -> {raw_path(data, site)}")
    return 0 if rows else 1


def collect_site(data: Path, args, site: str) -> int:
    """用原生采集器抓 B站 / 知乎 / 小红书，不经过 MediaCrawler。"""
    import asyncio
    from oc import bili, session, xhs, zhihu

    plan = load_plan(data, args.plan)
    terms = keywords.search_terms(plan) if plan else []
    if args.query:
        terms.insert(0, args.query)
    terms = [x for x in dict.fromkeys(terms) if x][:getattr(args, "max_queries", 5)]
    if not terms:
        log(f"{site}: 没有检索词，用 --query 或先运行 plan")
        return 1

    cfg = SITE_CONF[site]
    if site == "xiaohongshu" and hasattr(args, "profile"):
        from oc import xhs as _xhs
        left = _xhs.cooldown_left(args.profile)
        if left > 0 and not getattr(args, "force", False):
            log(f"{site}: 距上次采集不足 {_xhs.COOLDOWN_MIN} 分钟（还差 {left//60} 分 {left%60} 秒）。"
                "频繁访问会触发风控；确需继续请加 --force")
            return 1
    cookies = None
    profile = getattr(args, "profile", "") or f".profiles/{site}"
    # 小红书的会话绑设备，把 Chrome 的 cookie 注进来会被判"设备登录超限"，
    # 因此它只认自己扫码登录过的 profile。
    need_profile = site == "xiaohongshu"
    if getattr(args, "from_chrome", False) and not need_profile:
        cookies = chrome.cookies_from_chrome(domains=(cfg["domain"],))
        log(f"{site}: 复用本机 Chrome 登录态（{len(cookies)} 条 cookie）")
        profile = None
    elif getattr(args, "cookie", ""):
        cookies = xbrowser.load_cookie_file(args.cookie) or None
        log(f"{site}: 用 cookie 文件（{len(cookies or [])} 条）")
        profile = None
    else:
        log(f"{site}: 用持久化 profile {profile}（没有则先运行 login {site}）")

    async def run():
        async with session.page_session(profile=profile, cookies=cookies,
                                        headless=args.headless) as page:
            await page.goto(cfg["home"], wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(1500)
            if site == "bilibili":
                return await bili.collect(page, terms, max_videos=args.max_items,
                                          reply_pages=args.comment_pages,
                                          sub_reply_pages=max(1, args.comment_pages // 2),
                                          search_pages=args.search_pages, log=log)
            if site == "zhihu":
                return await zhihu.collect(page, terms, max_items=args.max_items,
                                           comment_pages=args.comment_pages,
                                           search_pages=args.search_pages, log=log)
            if site == "weibo":
                from oc import weibo
                return await weibo.search(page, terms, limit=args.max_items * 5, log=log)
            if site == "douyin":
                from oc import douyin
                return await douyin.search(page, terms, max_videos=args.max_items,
                                           comment_scrolls=args.comment_pages, log=log)
            return await xhs.collect(page, terms, max_notes=args.max_items,
                                     comment_scrolls=args.comment_pages,
                                     search_scrolls=args.search_pages * 4,
                                     with_comments=getattr(args, "with_comments", False),
                                     log=log)

    rows = asyncio.run(run())
    if site == "xiaohongshu" and hasattr(args, "profile"):
        from oc import xhs as _xhs
        _xhs.mark_run(args.profile)
    merge_jsonl(raw_path(data, site), rows)
    log(f"{site}: {len(rows)} 条记录 -> {raw_path(data, site)}")
    return 0 if rows else 1



# ------------------------------------------------------------------ plan

def cmd_plan(data: Path, args) -> int:
    plan = keywords.build_plan(
        args.query, days=args.days, since=args.since_ts, until=args.until_ts,
        extra_keywords=args.keyword, company=args.company,
        extra_events=args.event, extra_handles=args.handle)
    if args.url:
        plan["official"]["urls"] = list(args.url)
    out = data / "plan.json"
    keywords.save(plan, out)
    print(keywords.plan_markdown(plan))
    print()
    print(f"已写入 {out}")
    print(f"检索词共 {len(keywords.search_terms(plan))} 个")
    return 0


def load_plan(data: Path, explicit: str) -> dict | None:
    path = Path(explicit) if explicit else data / "plan.json"
    if not Path(path).exists():
        return None
    return keywords.load(path)


# ------------------------------------------------------------------ collect

def collect_official(data: Path, args) -> int:
    plan = load_plan(data, args.plan)
    if not plan:
        log("official: 找不到 plan.json，先运行 plan 子命令")
        return 1
    fetch = Fetcher(min_interval=0.8, timeout=40)
    rows = official.collect(fetch, plan, urls=args.url)
    merge_jsonl(raw_path(data, "official"), rows)
    hf = sum(1 for r in rows if r["extra"].get("subsource") == "huggingface")
    gh = sum(1 for r in rows if r["extra"].get("subsource") == "github")
    web = sum(1 for r in rows if r["extra"].get("subsource") == "web")
    log(f"official: HF {hf} 条 / GitHub {gh} 条 / 网页 {web} 条 -> {raw_path(data, 'official')}")
    return 0 if rows else 1


def collect_reddit_plan(data: Path, args) -> int:
    plan = load_plan(data, args.plan)
    queries = keywords.search_terms(plan) if plan else []
    if args.query and args.query not in queries:
        queries.insert(0, args.query)
    if not queries:
        log("reddit: 没有可用检索词，用 --query 或先运行 plan")
        return 1
    fetch = Fetcher(min_interval=1.2, timeout=40)
    subs = args.subreddit or []
    seen: dict[str, dict] = {}
    blocked = bool(getattr(args, "backend", "") == "arctic")
    for q in queries[:args.max_queries]:
        got: list[dict] = []
        if not blocked:
            try:
                got = reddit.search_posts(fetch, q, subreddits=subs,
                                          since=args.since, until=args.until,
                                          limit=args.limit)
            except RuntimeError as e:
                if "429" in str(e):
                    blocked = True
                    log("  reddit: PullPush 限流（429），改用 Arctic Shift 备用通道")
                else:
                    raise
        log(f"  reddit query「{q}」-> {len(got)} posts")
        for p in got:
            seen.setdefault(str(p.get("id")), p)
    if blocked and not seen:
        seen = {str(p["id"]): p for p in
                reddit.arctic_posts(fetch, queries, subs=subs or None)}
        log(f"  reddit: Arctic Shift 命中 {len(seen)} 条")
    posts = list(seen.values())[:args.limit]
    comments: dict[str, list[dict]] = {}
    for i, p in enumerate(posts, 1):
        pid = str(p.get("id"))
        got = reddit.fetch_comments(fetch, pid, max_pages=args.comment_pages) \
            if not blocked else reddit.arctic_comments(fetch, pid)
        comments[pid] = got
        log(f"  [{i}/{len(posts)}] {pid} comments={len(got)} "
            f"(reported {p.get('num_comments')})")
    rows = reddit.to_records(posts, comments)
    merge_jsonl(raw_path(data, "reddit"), rows)
    log(f"wrote {len(rows)} records -> {raw_path(data, 'reddit')}")
    return 0


def collect_reddit(data: Path, args) -> int:
    if args.plan or (not args.query):
        if load_plan(data, args.plan):
            return collect_reddit_plan(data, args)
    if not args.query:
        log("reddit 需要 --query，或先运行 plan")
        return 1
    fetch = Fetcher(min_interval=1.2, timeout=40)
    subs = args.subreddit or []
    posts = reddit.search_posts(fetch, args.query, subreddits=subs,
                                since=args.since, until=args.until,
                                limit=args.limit)
    log(f"reddit: {len(posts)} posts (archive via pullpush)")
    comments: dict[str, list[dict]] = {}
    for i, p in enumerate(posts, 1):
        pid = str(p.get("id"))
        got = reddit.fetch_comments(fetch, pid, max_pages=args.comment_pages) \
            if not blocked else reddit.arctic_comments(fetch, pid)
        comments[pid] = got
        log(f"  [{i}/{len(posts)}] {pid} comments={len(got)} "
            f"(reported {p.get('num_comments')})")
    rows = reddit.to_records(posts, comments)
    merge_jsonl(raw_path(data, "reddit"), rows)
    log(f"wrote {len(rows)} records -> {raw_path(data, 'reddit')}")
    return 0


def collect_wechat_sogou(data: Path, args) -> int:
    """经搜狗微信搜索发现并抓取公众号文章（有头浏览器，可能需要人工过验证码）。"""
    import asyncio
    from oc import session, wechat_sogou

    plan = load_plan(data, args.plan)
    terms = keywords.search_terms(plan) if plan else []
    if args.query:
        terms.insert(0, args.query)
    terms = [x for x in dict.fromkeys(terms) if x][:args.max_queries]
    if not terms:
        log("wechat: 没有检索词，用 --query 或先运行 plan")
        return 1

    profile = getattr(args, "profile", "") or ".profiles/wechat"

    async def run():
        async with session.page_session(profile=profile, headless=False) as page:
            return await wechat_sogou.collect(page, terms,
                                               max_per_query=args.max_items, log=log)

    rows = asyncio.run(run())
    merge_jsonl(raw_path(data, "wechat"), rows)
    log(f"wechat: 新增 {len(rows)} 篇 -> {raw_path(data, 'wechat')}")
    return 0 if rows else 1


def collect_wechat_lingowhale(data: Path, args) -> int:
    """语鲸：按公众号频道取标题 + AI 摘要（无正文）。"""
    import asyncio
    from oc import lingowhale, session

    plan = load_plan(data, args.plan)
    terms = keywords.search_terms(plan) if plan else []
    if args.query:
        terms.insert(0, args.query)
    terms = [x for x in dict.fromkeys(terms) if x][:args.max_queries]
    if not terms:
        log("wechat: 没有检索词，用 --query 或先运行 plan")
        return 1

    channels = list(getattr(args, "channel", []) or [])
    profile = getattr(args, "profile", "") or ".profiles/lingowhale"

    async def run():
        async with session.page_session(profile=profile, headless=True) as page:
            return await lingowhale.collect(page, terms, channels=channels or None,
                                            per_channel=args.max_items, pages=getattr(args,'channel_pages',5), log=log)

    rows = asyncio.run(run())
    merge_jsonl(raw_path(data, "wechat"), rows)
    log(f"wechat: 语鲸通道新增 {len(rows)} 条（标题+摘要）")
    return 0 if rows else 1


def collect_wechat(data: Path, args) -> int:
    if getattr(args, "lingowhale", False):
        return collect_wechat_lingowhale(data, args)
    if getattr(args, "sogou", False):
        return collect_wechat_sogou(data, args)
    if not getattr(args, "profile", ""):
        args.profile = ".profiles/wechat"
    urls = list(getattr(args, "url", []) or [])
    path = getattr(args, "url_file", "")
    if path:
        from pathlib import Path as _P
        fp = _P(path).expanduser()
        if not fp.exists():
            log(f"wechat: 找不到 {fp}")
        else:
            urls += [ln.strip() for ln in fp.read_text(encoding="utf-8").splitlines()
                     if ln.strip() and not ln.strip().startswith("#")]
    if getattr(args, "discover", False):
        from oc import wechat_discover
        found = wechat_discover.tophub_links(Fetcher(min_interval=1.0, retries=2, timeout=25))
        log(f"wechat: 今日热榜发现 {len(found)} 条公众号文章")
        urls += found
    if urls and not getattr(args, "url", None):
        args.url = urls
    # 公众号对请求密度很敏感：并发或连发会直接返回验证页
    gap = max(3.0, float(getattr(args, "gap", 5.0) or 5.0))
    fetch = Fetcher(min_interval=gap, timeout=30, retries=2,
                    cookie_file=args.cookie or None)
    articles: list[dict] = []

    if args.from_playbook:
        src = Path(args.from_playbook).expanduser() / "data" / "raw" / "wechat"
        for f in sorted(src.glob("*.jsonl")):
            for d in read_jsonl(f):
                if d.get("url"):
                    articles.append({"url": d["url"], "title": d.get("title", ""),
                                     "account": d.get("account", ""),
                                     "content": d.get("content", ""),
                                     "time": d.get("time")})
        log(f"wechat: {len(articles)} candidate articles from {src}")

    for url in args.url or []:
        articles.append({"url": url})

    if not articles:
        log("wechat: 没有可抓的链接；用 --url 或 --from-playbook 提供文章地址")
        return 1

    posts, comments, status = [], {}, {}
    failed: list[dict] = []

    browser_pages: dict[str, dict] = {}
    if args.browser:
        from oc import browser as browser_mod
        if not browser_mod.available():
            log("wechat: --browser 需要 playwright，未安装")
            return 1
        urls = [a["url"] for a in articles if a.get("url", "").startswith("http")]
        log(f"wechat: 用浏览器打开 {len(urls)} 个链接（profile={args.profile}）")
        for item in browser_mod.fetch_many(urls, profile_dir=args.profile,
                                           headless=args.headless, on_log=log):
            browser_pages[item["url"]] = item

    import random
    import time

    consecutive_verify = 0
    for i, art in enumerate(articles, 1):
        url = art.get("url", "")
        if consecutive_verify >= 3:
            log(f"wechat: 连续 {consecutive_verify} 篇被要求验证，判定为限流，停止剩余 {len(articles)-i+1} 篇")
            break
        if i > 1:
            time.sleep(random.uniform(gap, gap + 4))
        if not url.startswith("http"):
            continue

        if args.browser:
            page = browser_pages.get(url, {})
            if page.get("html"):
                meta = wechat.parse_article(page["html"])
                st = ("ok" if not meta.get("error") and len(meta.get("content") or "") >= 80
                      else (meta.get("error") or "error:empty-body"))
            else:
                meta, st = {}, f"error:browser-{page.get('error') or 'no-html'}"
        else:
            meta, st = wechat.fetch_article(fetch, url)

        if st != "ok":
            failed.append({"url": url, "status": st,
                           "title_hint": art.get("title", "")})
            log(f"  [{i}/{len(articles)}] FAIL {st} {url[:70]}")
            consecutive_verify = consecutive_verify + 1 if "verify" in st else 0
            continue
        consecutive_verify = 0

        pid = meta["article_id"]
        got, cst = wechat.fetch_comments(fetch, meta, limit=args.comment_limit)
        comments[pid] = got
        status[pid] = cst
        posts.append({
            "id": pid,
            "title": meta.get("title") or art.get("title", ""),
            "nickname": meta.get("nickname") or art.get("account", ""),
            "content": meta.get("content") or "",
            "time": int(meta["ct"]) if meta.get("ct") else art.get("time"),
            "url": url,
        })
        log(f"  [{i}/{len(articles)}] OK {len(meta['content'])}字 "
            f"comments={len(got)} ({cst}) {meta.get('title','')[:26]}")

    rows = wechat.to_records(posts, comments, status)
    merge_jsonl(raw_path(data, "wechat"), rows)
    if failed:
        write_jsonl(data / "raw" / "wechat_failed.jsonl", failed)
        log(f"失败 {len(failed)} 篇，明细见 data/raw/wechat_failed.jsonl")
    log(f"wrote {len(rows)} records -> {raw_path(data, 'wechat')} "
        f"(成功 {len(posts)} 篇 / 共 {len(articles)} 篇)")
    return 0 if posts else 1


def import_playbook(data: Path, platform: str, args) -> int:
    root = Path(args.playbook).expanduser()
    raw_root = root / "data" / "raw"

    if args.run:
        if platform == "x":
            cmds = [["-m", "pipeline.collect.x.search"],
                    ["-m", "pipeline.collect.x.threads"]]
        else:
            cmds = [["-m", "pipeline.collect.media_crawler", platform, "search"]]
        py = sys.executable
        for c in cmds:
            log(f"run: {' '.join([py] + c)}")
            r = subprocess.run([py] + c, cwd=str(root),
                               env={**dict(__import__("os").environ),
                                    "PYTHONPATH": str(root)})
            if r.returncode:
                log(f"  collector exited {r.returncode} (continuing with existing raw)")

    if platform == "x":
        rows = xsource.load(raw_root)
    else:
        rows = bridge.load(platform, raw_root)
    write_jsonl(raw_path(data, platform), rows)
    log(f"wrote {len(rows)} records -> {raw_path(data, platform)}")
    return 0


# ------------------------------------------------------------------ merge

def cmd_normalize(data: Path, args) -> int:
    rows: list[dict] = []
    for p in PLATFORMS:
        got = read_jsonl(raw_path(data, p))
        if got:
            log(f"  {p}: {len(got)}")
        rows.extend(got)
    if not rows:
        log("no raw records; run collect/import first")
        return 1
    rows = resolve_depth(rows)
    out = data / "unified.jsonl"
    write_jsonl(out, rows)
    log(f"wrote {len(rows)} unified records -> {out}")
    return 0


def cmd_audit(data: Path, args) -> int:
    rows = read_jsonl(data / "unified.jsonl")
    if not rows:
        log("unified.jsonl missing; run normalize first")
        return 1
    result = audit(rows)
    print()
    print(audit_markdown(result))
    out = data / "audit.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = [p for p, v in result.items()
           if v["posts"] and not v["has_level2"] and p not in NO_COMMENT_PLATFORMS]
    missing = [p for p, v in result.items() if not v["posts"]]
    print()
    if missing:
        print(f"未采集到数据：{', '.join(missing)}")
    if bad:
        print(f"有主帖但没有任何二级评论：{', '.join(bad)}")
        if "x" in bad:
            print("  注：X 详情页把回复平铺渲染（DOM 无嵌套、接口也不下发 in_reply_to），"
                  "只能建一级评论；这是平台结构限制，不是漏采。")
    if not missing and not bad:
        print("全部平台均有主帖；有评论的平台均含二级评论。")
    return 0


def cmd_export(data: Path, args) -> int:
    from oc import report
    rows = report.read_unified(data)
    if not rows:
        log("unified.jsonl 缺失，先运行 normalize")
        return 1
    plan = report.load_plan(data)
    md, js = report.write(data, rows, plan)
    log(f"已写出 {md}")
    log(f"已写出 {js}")
    return 0






def cmd_harvest(data: Path, args) -> int:
    """错峰采集：不同平台互不影响，按最早可执行时间调度，不空等。"""
    import threading
    import time
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    from types import SimpleNamespace
    from oc import scheduler

    plan = load_plan(data, args.plan)
    terms = keywords.search_terms(plan) if plan else []
    if args.query:
        terms.insert(0, args.query)
    terms = [x for x in dict.fromkeys(terms) if x][:args.max_queries]
    if not terms:
        log("harvest: 没有检索词，先跑 plan 或用 --query")
        return 1

    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
    platforms = [p for p in platforms if p in scheduler.POLICIES]
    jobs = scheduler.build_jobs(platforms, terms, per_job=3)
    state = scheduler.State(data / "harvest_state.json").load()
    for saved in state.jobs:                      # 续跑：恢复已完成标记
        for job in jobs:
            if job.platform == saved.get("platform") and job.terms == saved.get("terms"):
                job.done = saved.get("done", False)
                job.attempts = saved.get("attempts", 0)

    if args.dry_run:
        for job in scheduler.order(jobs):
            ok, why = state.can_run(job.platform)
            print(f"  {job.platform:12s} {job.terms[0][:24]:26s} "
                  f"{'可跑' if ok else '暂缓(' + why + ')'}")
        print(f"共 {len(jobs)} 个任务")
        return 0

    def run_one(job) -> int:
        quota = scheduler.POLICIES[job.platform]["quota"]
        ns = SimpleNamespace(
            query=job.terms[0], plan=args.plan, max_queries=len(job.terms),
            subreddit=[], limit=quota, since=None, until=None,
            comment_pages=2, comment_limit=quota * 20,
            url=[], url_file="", discover=False, gap=6.0,
            from_playbook="", cookie=args.cookie, from_chrome=args.from_chrome,
            cdp="", browser=False, profile=f".profiles/{job.platform}",
            headless=args.headless, max_scrolls=2, with_replies=True,
            max_threads=2, max_items=quota, force=False,
        )
        try:
            if job.platform == "official":
                return collect_official(data, ns)
            if job.platform == "reddit":
                return collect_reddit(data, ns)
            if job.platform in ("hn", "youtube"):
                return collect_plain(data, ns, job.platform)
            if job.platform == "x":
                return collect_x(data, ns)
            return collect_site(data, ns, job.platform)
        except SystemExit:                        # 被风控/未登录
            return 1

    deadline = time.time() + args.minutes * 60
    lock = threading.Lock()
    inflight: set[str] = set()
    done_count = 0
    parallel = max(1, args.parallel)

    with ThreadPoolExecutor(max_workers=parallel) as pool:
        futures: dict = {}
        while time.time() < deadline:
            # 填满空闲槽位：同一平台同时只允许一个任务在跑
            with lock:
                for job in scheduler.order([j for j in jobs if not j.done]):
                    if len(futures) >= parallel:
                        break
                    if job.platform in inflight:
                        continue
                    ok, _ = state.can_run(job.platform)
                    if not ok:
                        continue
                    inflight.add(job.platform)
                    fut = pool.submit(run_one, job)
                    futures[fut] = job

            if not futures:
                job, wait_s = scheduler.next_ready(
                    state, [j for j in jobs if not j.done])
                if job is None and wait_s <= 0:
                    break
                sleep_for = min(wait_s, max(1.0, deadline - time.time()))
                log(f"harvest: 暂无可执行任务，{int(sleep_for)}s 后继续")
                time.sleep(sleep_for)
                continue

            finished, _ = wait(list(futures), timeout=10,
                               return_when=FIRST_COMPLETED)
            for fut in finished:
                job = futures.pop(fut)
                try:
                    rc = fut.result()
                except Exception as e:  # noqa: BLE001
                    log(f"harvest: {job.platform} 异常 {type(e).__name__}")
                    rc = 1
                with lock:
                    state.mark(job.platform, ok=(rc == 0))
                    inflight.discard(job.platform)
                job.attempts += 1
                job.done = True               # 每轮只做一次，避免无节制重复
                with lock:
                    state.jobs = [{"platform": j.platform, "terms": j.terms,
                                   "done": j.done, "attempts": j.attempts} for j in jobs]
                    state.save()
                done_count += 1

        for fut in list(futures):
            fut.cancel()

    left = sum(1 for j in jobs if not j.done)
    log(f"harvest: 本轮完成 {done_count} 个任务，剩余 {left} 个")
    return 0


def cmd_hot(data: Path, args) -> int:
    """热搜/热榜：微博、X、抖音、小红书。"""
    import asyncio
    from oc import hotsearch, session

    sites = [s.strip() for s in (args.platform or "weibo,x,douyin").split(",") if s.strip()]
    out_dir = data / "hot"
    out_dir.mkdir(parents=True, exist_ok=True)
    fetch = Fetcher(min_interval=1.0, retries=2, timeout=30)

    for site in sites:
        rows: list[dict] = []
        try:
            if site == "douyin":
                rows = hotsearch.douyin(fetch, limit=args.limit)
            elif site in ("weibo", "x"):
                async def run(site=site):
                    dom = "x.com" if site == "x" else "weibo.com"
                    try:
                        cks = chrome.cookies_from_chrome(domains=(dom,))
                    except Exception:  # noqa: BLE001
                        cks = None
                    async with session.page_session(cookies=cks or None,
                                                   headless=args.headless) as page:
                        if site == "weibo":
                            return await hotsearch.weibo(page, limit=args.limit)
                        return await hotsearch.x_trending(page, limit=args.limit)
                rows = asyncio.run(run())
            else:
                log(f"hot: {site} 暂不支持")
                continue
        except Exception as e:  # noqa: BLE001
            log(f"hot {site}: 失败 {type(e).__name__} {str(e)[:80]}")
            continue
        write_jsonl(out_dir / f"{site}.jsonl", rows)
        log(f"hot {site}: {len(rows)} 条")
        for r in rows[:5]:
            log(f"    {r['extra'].get('rank','')}. {r['text'][:40]}")
    return 0


def cmd_status(data: Path, args) -> int:
    """一眼看出哪个环节还没准备好。"""
    plan_p = data / "plan.json"
    rows = read_jsonl(data / "unified.jsonl")
    print(f"数据目录：{data}")
    print(f"检索蓝图：{'有 ' + str(plan_p) if plan_p.exists() else '无（先运行 plan）'}")
    print()
    print("| 数据源 | 原始记录 | 状态 |")
    print("|---|---:|---|")
    for p in PLATFORMS:
        n = len(read_jsonl(raw_path(data, p)))
        hint = ""
        if p == "wechat":
            failed = read_jsonl(data / "raw" / "wechat_failed.jsonl")
            if failed:
                hint = f"另有 {len(failed)} 篇抓取失败"
        if p == "x" and n == 0:
            hint = "需先从 crawler-playbook 导入或刷新 cookie"
        print(f"| {p} | {n} | {'✅' if n else '—'} {hint} |")
    print()
    if rows:
        print(f"统一记录 {len(rows)} 条；运行 export 生成报告")
    else:
        print("尚未 normalize")
    return 0


def cmd_run(data: Path, args) -> int:
    """一条命令跑完：plan → 各源采集 → normalize → audit → export。"""
    steps: list[tuple[str, str]] = []  # (名称, 状态)

    # 1. plan
    if not (data / "plan.json").exists() or args.refresh_plan:
        ns = argparse.Namespace(
            query=args.query, days=args.days, since_ts=None, until_ts=None,
            keyword=args.keyword, company=None, event=args.event,
            handle=args.handle, url=[])
        cmd_plan(data, ns)
        steps.append(("plan", "ok"))
    else:
        log("沿用已有 plan.json（--refresh-plan 可重建）")
        steps.append(("plan", "reuse"))

    # 2. 官方物料
    ns = argparse.Namespace(plan="", url=[])
    steps.append(("official", "ok" if collect_official(data, ns) == 0 else "skip"))

    # 3. X
    if "x" in args.skip:
        steps.append(("x", "skipped"))
    else:
        ns = argparse.Namespace(plan="", query="", cookie=args.cookie,
                                from_chrome=True, cdp="",
                                profile=args.x_profile, max_scrolls=args.max_scrolls,
                                headless=args.headless, max_queries=6,
                                with_replies=True, max_threads=args.max_threads,
                                since=None, until=None)
        steps.append(("x", "ok" if collect_x(data, ns) == 0 else "failed"))

    # 4. 小红书 / B站 / 知乎（导入 crawler-playbook）
    if args.playbook:
        for p in ("xiaohongshu", "bilibili", "zhihu"):
            if p in args.skip:
                steps.append((p, "skipped"))
                continue
            ns = argparse.Namespace(platform=p, playbook=args.playbook, run=args.run_collectors)
            steps.append((p, "ok" if import_playbook(data, p, ns) == 0 else "failed"))
    else:
        steps.append(("xiaohongshu/bilibili/zhihu", "未提供 --playbook"))

    # 5. 公众号
    if "wechat" in args.skip or not args.url:
        steps.append(("wechat", "skipped" if "wechat" in args.skip else "未提供 --url"))
    else:
        ns = argparse.Namespace(url=args.url, from_playbook="", cookie=args.cookie,
                                browser=args.browser, profile=args.wechat_profile,
                                headless=args.headless, comment_limit=100)
        steps.append(("wechat", "ok" if collect_wechat(data, ns) == 0 else "failed"))

    # 6. Reddit
    if "reddit" in args.skip:
        steps.append(("reddit", "skipped"))
    else:
        ns = argparse.Namespace(plan="", query="", subreddit=args.subreddit,
                                limit=args.limit, since=None, until=None,
                                comment_pages=args.comment_pages, max_queries=1)
        steps.append(("reddit", "ok" if collect_reddit(data, ns) == 0 else "failed"))

    # 7. 收口
    cmd_normalize(data, argparse.Namespace())
    cmd_audit(data, argparse.Namespace())
    cmd_export(data, argparse.Namespace())

    print()
    print("## 本次运行")
    for name, st in steps:
        mark = {"ok": "✅", "reuse": "✅", "skipped": "—", "failed": "❌"}.get(st, "⚠️")
        print(f"- {mark} {name}: {st}")
    return 0


# ------------------------------------------------------------------ cli

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data", type=Path, help="数据目录（默认 ./data）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="给模型名，扩展关键词与官方源")
    p.add_argument("query", help="模型/产品名，例如 \"Kimi K3\"")
    p.add_argument("--days", type=int, default=14, help="回溯天数（默认 14）")
    p.add_argument("--since", dest="since_ts", type=int, default=None, help="起始 epoch 秒")
    p.add_argument("--until", dest="until_ts", type=int, default=None, help="截止 epoch 秒")
    p.add_argument("--keyword", action="append", default=[], help="手工补充检索词")
    p.add_argument("--event", action="append", default=[], help="补充会议/采访/投资者场合")
    p.add_argument("--handle", action="append", default=[], help="补充 X 账号 handle（可带 @）")
    p.add_argument("--company", default=None, help="指定厂商 key，跳过自动识别")
    p.add_argument("--url", action="append", default=[], help="额外的官方页面 URL")

    c = sub.add_parser("collect", help="实时采集")
    c.add_argument("platform", choices=["reddit", "wechat", "official", "x", "bilibili",
                                        "zhihu", "xiaohongshu", "weibo",
                                        "douyin", "hn", "youtube"])
    c.add_argument("--query", default="")
    c.add_argument("--plan", nargs="?", const="", default="",
                   help="plan.json 路径（默认 data/plan.json）")
    c.add_argument("--max-queries", type=int, default=6, help="最多使用几个扩展词")
    c.add_argument("--subreddit", action="append", default=[])
    c.add_argument("--limit", type=int, default=50)
    c.add_argument("--since", type=int, default=None)
    c.add_argument("--until", type=int, default=None)
    c.add_argument("--comment-pages", type=int, default=6)
    c.add_argument("--comment-limit", type=int, default=100)
    c.add_argument("--url", action="append", default=[],
                   help="公众号文章链接，可重复")
    c.add_argument("--url-file", default="",
                   help="每行一个公众号链接的文本文件（批量）")
    c.add_argument("--discover", action="store_true",
                   help="从今日热榜的微信热文榜自动发现文章链接")
    c.add_argument("--lingowhale", action="store_true",
                   help="经语鲸按公众号频道取标题+AI摘要（无正文）")
    c.add_argument("--channel-pages", type=int, default=5,
                   help="语鲸每个频道往回翻几页（每页 15 条）")
    c.add_argument("--channel", action="append", default=[],
                   help="语鲸频道名，可重复（默认内置一批 AI 媒体）")
    c.add_argument("--sogou", action="store_true",
                   help="经搜狗微信搜索按关键词发现文章（有头浏览器，可能需要人工过验证码）")
    c.add_argument("--gap", type=float, default=5.0,
                   help="公众号两次抓取之间的最小间隔秒数（默认 5）")
    c.add_argument("--from-playbook", default="")
    c.add_argument("--cookie", default="", help="Netscape 格式 cookies.txt，可选")
    c.add_argument("--from-chrome", action="store_true", help="直接复用本机 Chrome 的登录态")
    c.add_argument("--cdp", default="", help="接管已开调试端口的 Chrome，如 http://127.0.0.1:9222")
    c.add_argument("--browser", action="store_true",
                   help="用真实浏览器打开（搜狗跳转链必须用这个）")
    c.add_argument("--profile", default="", help="浏览器持久化配置目录（默认 .profiles/<平台>）")
    c.add_argument("--headless", action="store_true")
    c.add_argument("--max-scrolls", type=int, default=4, help="X 每页滚动次数")
    c.add_argument("--with-replies", action="store_true", help="X 逐条打开推文抓回复")
    c.add_argument("--max-threads", type=int, default=5, help="最多展开多少条推文")
    c.add_argument("--max-items", type=int, default=20,
                   help="每个平台抓多少条主内容（默认 20，对齐 MediaCrawler 的 15）")
    c.add_argument("--search-pages", type=int, default=3,
                   help="搜索结果翻几页（B站/知乎/小红书）")
    c.add_argument("--force", action="store_true", help="跳过小红书采集冷却（可能触发风控）")
    c.add_argument("--backend", default="", help="reddit 指定通道：arctic（PullPush 限流时用）")
    c.add_argument("--with-comments", action="store_true",
                   help="小红书：逐条打开笔记抓评论（会增加请求，默认关闭）")

    lg = sub.add_parser("login", help="打开浏览器人工登录并保存会话")
    lg.add_argument("platform",
                    choices=["x", "bilibili", "zhihu", "xiaohongshu",
                             "weibo", "douyin", "weread"])
    lg.add_argument("--profile", default=".profiles/x")

    i = sub.add_parser("import", help="导入 crawler-playbook 已采数据")
    i.add_argument("platform", choices=list(BRIDGED) + ["x"])
    i.add_argument("--playbook", required=True)
    i.add_argument("--run", action="store_true", help="先调用原采集器再导入")

    sub.add_parser("normalize", help="合并并计算层级")
    sub.add_parser("audit", help="输出层级与覆盖率")
    sub.add_parser("export", help="导出 report.md 与 bundle.json")
    sub.add_parser("status", help="检查各数据源就绪情况")
    hv = sub.add_parser("harvest", help="错峰采集：任务打散到时间轴，避免单站集中请求")
    hv.add_argument("--plan", nargs="?", const="", default="")
    hv.add_argument("--query", default="")
    hv.add_argument("--platforms", default="official,hn,reddit,youtube,bilibili,weibo,x")
    hv.add_argument("--max-queries", type=int, default=12)
    hv.add_argument("--minutes", type=float, default=30)
    hv.add_argument("--parallel", type=int, default=3,
                    help="不同平台可并发数（同平台始终串行）")
    hv.add_argument("--from-chrome", action="store_true")
    hv.add_argument("--cookie", default="")
    hv.add_argument("--headless", action="store_true")
    hv.add_argument("--dry-run", action="store_true")

    h = sub.add_parser("hot", help="抓热搜/热榜（微博、X、抖音）")
    h.add_argument("--platform", default="weibo,x,douyin", help="逗号分隔")
    h.add_argument("--limit", type=int, default=20)
    h.add_argument("--headless", action="store_true")

    r = sub.add_parser("run", help="一条命令跑完整流程")
    r.add_argument("query", help="模型/产品名")
    r.add_argument("--days", type=int, default=21)
    r.add_argument("--playbook", default="", help="crawler-playbook 路径")
    r.add_argument("--run-collectors", action="store_true", help="先调用原采集器")
    r.add_argument("--url", action="append", default=[], help="公众号文章链接")
    r.add_argument("--browser", action="store_true", help="公众号用浏览器打开")
    r.add_argument("--wechat-profile", default=".profiles/wechat")
    r.add_argument("--x-profile", default=".profiles/x")
    r.add_argument("--cookie", default="", help="X cookies.txt（替代持久化 profile）")
    r.add_argument("--handle", action="append", default=[])
    r.add_argument("--keyword", action="append", default=[])
    r.add_argument("--event", action="append", default=[])
    r.add_argument("--subreddit", action="append", default=["LocalLLaMA"])
    r.add_argument("--limit", type=int, default=30)
    r.add_argument("--comment-pages", type=int, default=3)
    r.add_argument("--max-scrolls", type=int, default=4)
    r.add_argument("--max-threads", type=int, default=5)
    r.add_argument("--skip", default="", help="逗号分隔，例如 reddit,wechat")
    r.add_argument("--headless", action="store_true")
    r.add_argument("--refresh-plan", action="store_true")

    a = ap.parse_args()
    data: Path = a.data.expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)

    if a.cmd == "plan":
        return cmd_plan(data, a)
    if a.cmd == "login":
        return cmd_login(a)
    if a.cmd == "collect":
        if a.platform == "official":
            return collect_official(data, a)
        if a.platform == "reddit":
            return collect_reddit(data, a)
        if a.platform == "x":
            return collect_x(data, a)
        if a.platform in SITE_CONF:
            return collect_site(data, a, a.platform)
        if a.platform in ("hn", "youtube"):
            return collect_plain(data, a, a.platform)
        return collect_wechat(data, a)
    if a.cmd == "import":
        return import_playbook(data, a.platform, a)
    if a.cmd == "normalize":
        return cmd_normalize(data, a)
    if a.cmd == "export":
        return cmd_export(data, a)
    if a.cmd == "harvest":
        return cmd_harvest(data, a)
    if a.cmd == "hot":
        return cmd_hot(data, a)
    if a.cmd == "status":
        return cmd_status(data, a)
    if a.cmd == "run":
        a.skip = {s.strip() for s in a.skip.split(",") if s.strip()}
        return cmd_run(data, a)
    return cmd_audit(data, a)


if __name__ == "__main__":
    raise SystemExit(main())
