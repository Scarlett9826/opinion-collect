"""Core: unified record schema, HTTP helper, normalization, audit.

Every source normalizes into one record shape so that "did we get the second
level?" is answered the same way for all six platforms.

Record (dict):
    platform    xiaohongshu | bilibili | zhihu | wechat | x | reddit
    kind        post | comment
    id          platform-local id (string)
    root_id     id of the post this record belongs to
    parent_id   immediate parent: the post id for level 1, a comment id deeper
    relation    root | reply | quote
    text        body text (post body or comment body)
    author      display name (kept only for internal lookup; reports redact)
    time        epoch seconds (int) or None
    like        engagement count or None
    url         canonical URL or ""
    collected_at epoch seconds
    source      which collector produced it
    extra       dict of source-specific fields
"""
from __future__ import annotations

import json
import ssl
import time
import gzip
import http.client
import http.cookiejar
import random
import zlib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

PLATFORMS = ("xiaohongshu", "bilibili", "zhihu", "weibo", "wechat", "douyin",
             "youtube", "x", "reddit", "hn", "official")

# 这些平台天然没有评论层级，或评论取决于对方是否开放，审计时不因“缺二级评论”报警：
#   official —— 官方物料本身没有评论
#   wechat   —— 公众号留言只有部分文章开放，且接口需登录态
NO_COMMENT_PLATFORMS = {"official", "wechat"}


def now() -> float:
    return time.time()


def _ca_file() -> str | None:
    """Prefer certifi; fall back to the OS bundle. Never disable verification."""
    try:
        import certifi
        return certifi.where()
    except ImportError:
        pass
    for p in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if Path(p).is_file():
            return p
    return None


# ---------------------------------------------------------------- storage

def merge_jsonl(path: Path, rows) -> int:
    """按 id 合并写入：一次失败的空结果不会覆盖已有数据。"""
    merged: dict[str, dict] = {}
    if path.exists():
        for r in read_jsonl(path):
            if r.get("id"):
                merged[str(r["id"])] = r
    for r in rows:
        if r.get("id"):
            merged[str(r["id"])] = r
    return write_jsonl(path, list(merged.values()))


def write_jsonl(path: Path, rows) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += 1
    return n


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


# ---------------------------------------------------------------- http

class Fetcher:
    """Polite HTTP: fixed UA, retry with backoff, minimum interval per host."""

    def __init__(self, min_interval: float = 1.0, retries: int = 3,
                 timeout: int = 30, proxy: str | None = None,
                 cookie_file: str | None = None):
        self.min_interval = min_interval
        self.retries = retries
        self.timeout = timeout
        self._last: dict[str, float] = {}
        handlers = []
        ca = _ca_file()
        try:
            ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
        except ssl.SSLError:
            ctx = ssl.create_default_context()
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        if cookie_file:
            jar = http.cookiejar.MozillaCookieJar(cookie_file)
            jar.load(ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        self.opener = urllib.request.build_opener(*handlers)

    def _wait(self, host: str) -> None:
        """固定间隔本身就是机器特征，这里加 ±40% 抖动。"""
        target = self.min_interval * random.uniform(0.6, 1.4)
        gap = time.time() - self._last.get(host, 0)
        if gap < target:
            time.sleep(target - gap)
        self._last[host] = time.time()

    def get(self, url: str, *, accept: str = "application/json",
            params: dict | None = None) -> tuple[int, bytes]:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        host = urllib.parse.urlsplit(url).netloc
        last_err = ""
        for attempt in range(self.retries):
            self._wait(host)
            req = urllib.request.Request(url, headers=self._headers(accept, url))
            try:
                with self.opener.open(req, timeout=self.timeout) as r:
                    raw = r.read()
                    enc = (r.headers.get("Content-Encoding") or "").lower()
                    if "gzip" in enc:
                        raw = gzip.decompress(raw)
                    elif "deflate" in enc:
                        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                    return r.status, raw
            except urllib.error.HTTPError as e:
                last_err = f"HTTP {e.code}"
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(2 * (attempt + 1))
                    continue
                return e.code, b""
            except (urllib.error.URLError, TimeoutError, OSError,
                    http.client.HTTPException) as e:
                last_err = type(e).__name__
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{url} failed after {self.retries} tries: {last_err}")

    @staticmethod
    def _headers(accept: str, url: str) -> dict:
        """浏览器会带的头都带上；缺 sec-ch-ua 这类比 UA 更容易暴露。"""
        major = "158"
        try:
            from .session import _chrome_major
            major = _chrome_major()
        except Exception:  # noqa: BLE001
            pass
        host = urllib.parse.urlsplit(url).netloc
        doc = "document" if "html" in accept else "empty"
        return {
            "User-Agent": UA,
            "Accept": accept,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "sec-ch-ua": f'"Chromium";v="{major}", "Google Chrome";v="{major}", "Not?A_Brand";v="99"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"',
            "sec-fetch-site": "none",
            "sec-fetch-mode": "navigate" if doc == "document" else "cors",
            "sec-fetch-dest": doc,
            "Upgrade-Insecure-Requests": "1",
            "Referer": f"https://{host}/",
        }

    def get_json(self, url: str, *, params: dict | None = None) -> dict:
        status, body = self.get(url, params=params)
        if status != 200 or not body:
            raise RuntimeError(f"{url} -> HTTP {status}")
        return json.loads(body)


# ---------------------------------------------------------------- normalize

def make_record(platform: str, kind: str, id: str, *, root_id: str = "",
                parent_id: str = "", relation: str = "root", text: str = "",
                author: str = "", time: int | None = None, like: int | None = None,
                url: str = "", source: str = "", extra: dict | None = None) -> dict:
    return {
        "platform": platform, "kind": kind, "id": str(id),
        "root_id": str(root_id or (id if kind == "post" else "")),
        "parent_id": str(parent_id), "relation": relation,
        "text": text or "", "author": author or "",
        "time": int(time) if time else None, "like": like,
        "url": url or "", "collected_at": int(now()),
        "source": source, "extra": extra or {},
    }


def resolve_depth(records: list[dict]) -> list[dict]:
    """Fill depth for every record by walking parent links to a post.

    depth 0 = post, 1 = level-1 comment, 2+ = nested reply.
    Unreachable parents leave depth = -1 and reason = 'orphan' so the audit can
    count them instead of silently promoting them to level 1.
    """
    by_key = {(r["platform"], r["id"]): r for r in records}
    posts = {(r["platform"], r["id"]) for r in records if r["kind"] == "post"}

    cache: dict[tuple[str, str], int] = {}

    def depth_of(key: tuple[str, str]) -> int:
        if key in cache:
            return cache[key]
        path: list[tuple[str, str]] = []
        cur = key
        seen: set[tuple[str, str]] = set()
        while True:
            if cur in cache:
                base = cache[cur]
                break
            if cur in posts:
                cache[cur] = 0
                base = 0
                break
            if cur in seen or cur not in by_key:
                for k in path:
                    cache[k] = -1
                cache[cur] = -1
                return -1
            seen.add(cur)
            node = by_key[cur]
            parent = node.get("parent_id") or ""
            if not parent:
                for k in path:
                    cache[k] = -1
                return -1
            path.append(cur)
            cur = (node["platform"], parent)
        for k in reversed(path):
            base = base + 1 if base >= 0 else -1
            cache[k] = base
        return cache[key]

    for r in records:
        if r["kind"] == "post":
            r["depth"] = 0
        else:
            d = depth_of((r["platform"], r["id"]))
            r["depth"] = d
            if d < 0:
                r["extra"]["depth_reason"] = "orphan"
    return records


# ---------------------------------------------------------------- audit

def audit(records: list[dict]) -> dict:
    per = {p: {"posts": 0, "level1": 0, "level2": 0, "deeper": 0,
               "orphan": 0, "quote_edges": 0, "authors": set(),
               "reported_comments": 0} for p in PLATFORMS}

    for r in records:
        p = r.get("platform")
        if p not in per:
            continue
        a = per[p]
        if r["kind"] == "post":
            a["posts"] += 1
            a["reported_comments"] += int(r["extra"].get("comment_count") or 0)
        else:
            d = r.get("depth", -1)
            if d == 1:
                a["level1"] += 1
            elif d == 2:
                a["level2"] += 1
            elif d and d > 2:
                a["deeper"] += 1
            else:
                a["orphan"] += 1
        if r.get("relation") == "quote":
            a["quote_edges"] += 1
        if r.get("author"):
            a["authors"].add(r["author"])

    out = {}
    for p, a in per.items():
        coverage = (a["level1"] / a["reported_comments"]) if a["reported_comments"] else None
        out[p] = {
            "posts": a["posts"],
            "level1": a["level1"],
            "level2": a["level2"],
            "deeper": a["deeper"],
            "unresolved": a["orphan"],
            "quote_edges": a["quote_edges"],
            "distinct_authors": len(a["authors"]),
            "reported_comments": a["reported_comments"],
            "level1_coverage": round(coverage, 4) if coverage is not None else None,
            "has_level2": a["level2"] + a["deeper"] > 0,
        }
    return out


def audit_markdown(result: dict) -> str:
    lines = ["| 平台 | 主帖 | 一级评论 | 二级评论 | 更深 | 未解析 | 引用 | 独立作者 | 一级覆盖率 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for p, v in result.items():
        cov = "—" if v["level1_coverage"] is None else f"{v['level1_coverage']:.0%}"
        lines.append(
            f"| {p} | {v['posts']} | {v['level1']} | {v['level2']} | {v['deeper']} | "
            f"{v['unresolved']} | {v['quote_edges']} | {v['distinct_authors']} | {cov} |")
    return "\n".join(lines)
