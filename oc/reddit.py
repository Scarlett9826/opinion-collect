"""Reddit collector.

Reddit's own JSON endpoints answer 403 from this network, so public data is
read through the PullPush archive (api.pullpush.io), which exposes the same
submission/comment fields including `parent_id`, so level-2 replies are
reconstructable.

Limits that are reported rather than hidden:
  * archive may lag behind live Reddit for very recent posts;
  * archive may not hold every comment of a thread;
  * `size` per request is capped (100), so pagination walks backwards in time.
"""
from __future__ import annotations

from .core import Fetcher, make_record

BASE = "https://api.pullpush.io/reddit"
PAGE = 100


def _author(d: dict) -> str:
    a = d.get("author")
    return a if isinstance(a, str) else ""


def search_posts(fetch: Fetcher, query: str, *, subreddits: list[str] | None = None,
                 since: int | None = None, until: int | None = None,
                 limit: int = 100) -> list[dict]:
    """Keyword search over submissions; one request per subreddit when given."""
    targets = subreddits or [None]
    seen: dict[str, dict] = {}
    for sub in targets:
        before = until
        while len(seen) < limit:
            params = {"q": query, "size": PAGE, "sort": "desc", "sort_type": "created_utc"}
            if sub:
                params["subreddit"] = sub
            if since:
                params["after"] = int(since)
            if before:
                params["before"] = int(before)
            try:
                payload = fetch.get_json(f"{BASE}/search/submission/", params=params)
            except RuntimeError:
                break
            batch = payload.get("data") or []
            if not batch:
                break
            for d in batch:
                if d.get("id"):
                    seen[d["id"]] = d
            oldest = min((d.get("created_utc") or 0) for d in batch)
            if not oldest or (since and oldest <= since):
                break
            before = int(oldest)
    return list(seen.values())[:limit]


def fetch_comments(fetch: Fetcher, link_id: str, *, max_pages: int = 6) -> list[dict]:
    """All archive comments for one submission, newest page first then backwards."""
    out: dict[str, dict] = {}
    before = None
    for _ in range(max_pages):
        params = {"link_id": link_id, "size": PAGE}
        if before:
            params["before"] = int(before)
        try:
            payload = fetch.get_json(f"{BASE}/search/comment/", params=params)
        except RuntimeError:
            break
        batch = payload.get("data") or []
        if not batch:
            break
        for d in batch:
            if d.get("id"):
                out[d["id"]] = d
        oldest = min((d.get("created_utc") or 0) for d in batch)
        if not oldest:
            break
        before = int(oldest) - 1
    return list(out.values())


def _parent_of(raw_parent: str) -> str:
    """t3_<id> -> post id; t1_<id> -> comment id; plain id kept as-is."""
    if not raw_parent:
        return ""
    if raw_parent.startswith("t3_"):
        return raw_parent[3:]
    if raw_parent.startswith("t1_"):
        return raw_parent[3:]
    return raw_parent


def to_records(posts: list[dict], comments_by_post: dict[str, list[dict]],
               *, source: str = "pullpush") -> list[dict]:
    recs: list[dict] = []
    for p in posts:
        pid = str(p.get("id"))
        sub = p.get("subreddit") or ""
        recs.append(make_record(
            "reddit", "post", pid,
            text=(p.get("selftext") or "")[:8000],
            author=_author(p),
            time=int(p["created_utc"]) if p.get("created_utc") else None,
            like=p.get("score"),
            url=f"https://www.reddit.com{p.get('permalink','')}" if p.get("permalink") else "",
            source=source,
            extra={"title": p.get("title", ""), "subreddit": sub,
                   "comment_count": p.get("num_comments") or 0},
        ))
        for c in comments_by_post.get(pid, []):
            recs.append(make_record(
                "reddit", "comment", str(c.get("id")),
                root_id=pid,
                parent_id=_parent_of(c.get("parent_id") or ""),
                text=(c.get("body") or "")[:8000],
                author=_author(c),
                time=int(c["created_utc"]) if c.get("created_utc") else None,
                like=c.get("score"),
                url=f"https://www.reddit.com{c.get('permalink','')}" if c.get("permalink") else "",
                source=source,
                extra={"subreddit": c.get("subreddit", "")},
            ))
    return recs
