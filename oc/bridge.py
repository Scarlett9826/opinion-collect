"""Adapter for the already-working MediaCrawler collectors (小红书 / B站 / 知乎).

MediaCrawler is invoked by crawler-playbook with
`--get_comment yes --get_sub_comment yes`, so its raw JSONL already contains
`parent_comment_id`. This module maps that raw output into the unified schema
instead of re-implementing the crawler.

Raw layout: <crawler-playbook>/data/raw/<platform>/<code>/jsonl/*.jsonl
"""
from __future__ import annotations

import glob
from pathlib import Path

from .core import make_record

# platform -> (post id field, body field, title field, author field, like field)
POST_FIELDS = {
    "xiaohongshu": ("note_id", "desc", "title", "nickname", "liked_count"),
    "bilibili": ("video_id", "", "title", "nickname", "liked_count"),
    "zhihu": ("content_id", "content_text", "", "user_nickname", "voteup_count"),
}
COMMENT_AUTHOR = {"zhihu": "user_nickname"}


def _num(v):
    """'1.2万' -> 12000; '' -> None."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    try:
        if s.endswith("万"):
            return int(float(s[:-1]) * 10000)
        if s.endswith("亿"):
            return int(float(s[:-1]) * 100000000)
        return int(float(s))
    except ValueError:
        return None


def _sec(v, *, ms: bool = False):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return n // 1000 if ms or n > 10 ** 11 else n


def find_raw(root: Path, platform: str) -> list[Path]:
    return sorted(glob.glob(str(root / platform / "**" / "*.jsonl"), recursive=True))


def load(platform: str, raw_root: Path) -> list[dict]:
    """Read every raw JSONL for a platform and emit unified records."""
    rows: list[dict] = []
    seen: set[str] = set()
    id_field, body_field, title_field, author_field, like_field = POST_FIELDS[platform]

    for path in find_raw(raw_root, platform):
        name = Path(path).name
        is_comment = "comment" in name
        try:
            fh = Path(path).open(encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                import json
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if is_comment:
                    cid = str(d.get("comment_id") or "")
                    if not cid or cid in seen:
                        continue
                    seen.add(cid)
                    parent = str(d.get("parent_comment_id") or "").strip()
                    if parent in ("", "0"):
                        parent = ""
                    root = str(d.get("note_id") or d.get("video_id") or d.get("content_id") or "")
                    rows.append(make_record(
                        platform, "comment", cid,
                        root_id=root, parent_id=parent or root,
                        text=d.get("content") or "",
                        author=d.get(COMMENT_AUTHOR.get(platform, "nickname")) or "",
                        time=_sec(d.get("create_time") or d.get("publish_time"),
                                  ms=(platform == "xiaohongshu")),
                        like=_num(d.get("like_count")),
                        url="",
                        source=f"media_crawler:{platform}",
                        extra={"sub_comment_count": d.get("sub_comment_count")},
                    ))
                else:
                    pid = str(d.get(id_field) or "")
                    if not pid or pid in seen:
                        continue
                    seen.add(pid)
                    rows.append(make_record(
                        platform, "post", pid,
                        text=d.get(body_field) or "",
                        author=d.get(author_field) or "",
                        time=_sec(d.get("time") or d.get("create_time") or d.get("created_time"),
                                  ms=(platform == "xiaohongshu")),
                        like=_num(d.get(like_field)),
                        url=d.get("note_url") or d.get("video_url") or d.get("content_url") or "",
                        source=f"media_crawler:{platform}",
                        extra={"title": d.get(title_field) or "",
                               "comment_count": _num(d.get("comment_count")
                                                     or d.get("video_comment")) or 0},
                    ))
    return rows
