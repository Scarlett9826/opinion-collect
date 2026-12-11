"""官方物料采集：模型卡、发布说明、官方博客/公告。

这是"舆论"之外的另一半证据：官方自己发了什么、什么时候发的、怎么说的。
数据源都走公开接口，不需要登录：

  * HuggingFace API   —— 模型列表、创建/更新时间、license、下载量、模型卡正文
  * GitHub API        —— release / tag 与发布说明（未认证 60 次/小时）
  * 官方网页          —— 由 plan 里的 domains 或用户给出的 URL 抓正文

每条都会带上 source 与 collected_at，方便和舆论数据对齐时间窗。
"""
from __future__ import annotations

import json
import re

from .core import Fetcher, make_record

HF_API = "https://huggingface.co/api/models"
GH_API = "https://api.github.com"

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"[ \t\r\f\v]+")


def _clean_html(html: str) -> str:
    text = TAG_RE.sub("\n", html)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
            .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    lines = [WS_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _iso_to_ts(s: str | None) -> int | None:
    if not s:
        return None
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


# ------------------------------------------------------------------ HF

def hf_models(fetch: Fetcher, orgs: list[str], *, limit: int = 50) -> list[dict]:
    out: list[dict] = []
    for org in orgs:
        try:
            data = fetch.get_json(HF_API, params={
                "author": org, "sort": "lastModified", "direction": -1, "limit": limit})
        except RuntimeError:
            continue
        for m in data if isinstance(data, list) else []:
            if m.get("id"):
                out.append(m)
    return out


def hf_card(fetch: Fetcher, model_id: str) -> str:
    code, body = fetch.get(f"https://huggingface.co/{model_id}/raw/main/README.md",
                           accept="text/plain")
    return body.decode("utf-8", "replace") if code == 200 else ""


def hf_records(fetch: Fetcher, orgs: list[str], *, since: int, limit: int = 50,
               with_card: bool = True) -> list[dict]:
    recs: list[dict] = []
    for m in hf_models(fetch, orgs, limit=limit):
        created = _iso_to_ts(m.get("createdAt"))
        modified = _iso_to_ts(m.get("lastModified"))
        # 首次发布或最近更新落在窗口内都算这次发布的官方物料
        hits = [t for t in (created, modified) if t and t >= since]
        if not hits:
            continue
        when = created if created and created >= since else min(hits)
        mid = m["id"]
        card = hf_card(fetch, mid) if with_card else ""
        card_data = m.get("cardData") or {}
        recs.append(make_record(
            "official", "post", f"hf:{mid}",
            text=card[:20000],
            author=mid.split("/")[0],
            time=when,
            like=m.get("likes"),
            url=f"https://huggingface.co/{mid}",
            source="official:huggingface",
            extra={
                "title": mid,
                "subsource": "huggingface",
                "created_at": m.get("createdAt"),
                "last_modified": m.get("lastModified"),
                "license": card_data.get("license") if isinstance(card_data, dict) else None,
                "downloads": m.get("downloads"),
                "tags": (m.get("tags") or [])[:12],
                "has_card": bool(card),
            },
        ))
    return recs


# ------------------------------------------------------------------ GitHub

def gh_recent_repos(fetch: Fetcher, org: str, *, since: int, limit: int = 30) -> list[dict]:
    try:
        data = fetch.get_json(f"{GH_API}/orgs/{org}/repos",
                              params={"sort": "updated", "per_page": limit})
    except RuntimeError:
        return []
    if not isinstance(data, list):
        return []
    out = []
    for r in data:
        ts = _iso_to_ts(r.get("pushed_at")) or 0
        if ts >= since:
            out.append(r)
    return out


def gh_releases(fetch: Fetcher, full_name: str, *, limit: int = 3) -> list[dict]:
    try:
        data = fetch.get_json(f"{GH_API}/repos/{full_name}/releases", params={"per_page": limit})
    except RuntimeError:
        return []
    return data if isinstance(data, list) else []


def gh_records(fetch: Fetcher, orgs: list[str], *, since: int,
               max_repos: int = 5) -> list[dict]:
    recs: list[dict] = []
    for org in orgs:
        repos = gh_recent_repos(fetch, org, since=since)[:max_repos]
        for r in repos:
            full = r.get("full_name") or f"{org}/{r.get('name')}"
            pushed = _iso_to_ts(r.get("pushed_at"))
            releases = gh_releases(fetch, full)
            if releases:
                for rel in releases:
                    ts = _iso_to_ts(rel.get("published_at")) or pushed
                    if ts and ts < since:
                        continue
                    name = rel.get("tag_name") or rel.get("name") or ""
                    recs.append(make_record(
                        "official", "post", f"gh:{full}@{name}",
                        text=(rel.get("body") or "")[:20000],
                        author=org, time=ts,
                        url=rel.get("html_url") or "",
                        source="official:github",
                        extra={"title": f"{full} {name}", "subsource": "github",
                               "repo": full, "tag": name},
                    ))
            else:
                recs.append(make_record(
                    "official", "post", f"gh:{full}",
                    text="", author=org, time=pushed,
                    url=r.get("html_url") or "",
                    source="official:github",
                    extra={"title": full, "subsource": "github", "repo": full,
                           "note": "仓库近期有推送，但无 release 说明",
                           "stars": r.get("stargazers_count")},
                ))
    return recs


# ------------------------------------------------------------------ web

def web_record(fetch: Fetcher, url: str, *, title_hint: str = "") -> dict | None:
    try:
        code, body = fetch.get(url, accept="text/html")
    except RuntimeError:
        return None
    if code != 200 or not body:
        return None
    html = body.decode("utf-8", "replace")
    title = title_hint
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        if not m:
            m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', html, re.I)
        title = _clean_html(m.group(1)).replace("\n", " ").strip() if m else url
    # 优先取语义容器，取不到再退回整页
    text = ""
    for pat in (r"<article[^>]*>(.*?)</article>", r"<main[^>]*>(.*?)</main>"):
        m = re.search(pat, html, re.S | re.I)
        if m and len(m.group(1)) > 400:
            text = _clean_html(m.group(1))
            break
    if not text:
        text = _clean_html(html)
    return make_record(
        "official", "post", f"web:{url}",
        text=text[:20000], author="", time=None, url=url,
        source="official:web",
        extra={"title": title, "subsource": "web"},
    )


def collect(fetch: Fetcher, plan: dict, *, urls: list[str] | None = None,
            homepages: bool = True) -> list[dict]:
    """按 plan 收集官方物料：HF → GitHub → 官网/指定页。"""
    since = int(plan.get("window", {}).get("since") or 0)
    off = plan.get("official", {})
    recs: list[dict] = []
    if off.get("hf"):
        recs += hf_records(fetch, off["hf"], since=since)
    if off.get("github"):
        recs += gh_records(fetch, off["github"], since=since)

    targets = list(urls or []) + list(off.get("urls") or [])
    if homepages:
        targets += list(off.get("homepages") or [])
    for url in dict.fromkeys(t for t in targets if t):
        r = web_record(fetch, url)
        # 首页常是 JS 壳，正文过短就不入库，避免用空壳冒充物料
        if r and len(r["text"]) >= 200:
            recs.append(r)
    return recs
