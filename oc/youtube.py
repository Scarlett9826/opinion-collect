"""YouTube：yt-dlp 搜视频与取元数据，youtube-comment-downloader 取评论。

两者都不需要 API key；评论下载器会带回 parent 字段，可重建二级回复。
"""
from __future__ import annotations

import json
import subprocess

from .core import make_record


def _yt_search(query: str, limit: int) -> list[dict]:
    cmd = ["yt-dlp", f"ytsearch{limit}:{query}", "--dump-json", "--no-warnings",
           "--skip-download", "--flat-playlist"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=180).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        rows.append(d)
    return rows


def collect(terms: list[str], *, per_term: int = 10, max_videos: int = 6,
            max_comments: int = 300, log=print) -> list[dict]:
    videos: dict[str, dict] = {}
    for t in terms:
        got = _yt_search(t, per_term)
        log(f"  youtube 搜索「{t}」→ {len(got)} 条")
        for v in got:
            if v.get("id"):
                videos.setdefault(v["id"], v)
    recs: list[dict] = []
    for v in list(videos.values())[:max_videos]:
        vid = v["id"]
        recs.append(make_record(
            "youtube", "post", vid,
            text=(v.get("description") or "")[:8000],
            author=v.get("uploader") or v.get("channel") or "",
            time=int(v["timestamp"]) if v.get("timestamp") else None,
            like=v.get("view_count"),
            url=f"https://www.youtube.com/watch?v={vid}",
            source="youtube:ytdlp",
            extra={"title": v.get("title") or "", "view": v.get("view_count"),
                   "comment_count": v.get("comment_count") or 0},
        ))
        try:
            from youtube_comment_downloader import YoutubeCommentDownloader
        except ImportError:
            log("  youtube: 未安装 youtube-comment-downloader，跳过评论")
            break
        dl = YoutubeCommentDownloader()
        n = 0
        try:
            for c in dl.get_comments(vid, sort_by=0):
                if n >= max_comments:
                    break
                cid = str(c.get("cid") or "")
                if not cid:
                    continue
                parent = str(c.get("parent") or "root")
                recs.append(make_record(
                    "youtube", "comment", cid, root_id=vid,
                    parent_id=vid if parent in ("root", "", "None") else parent,
                    relation="reply", text=c.get("text") or "",
                    author=c.get("author") or "", time=c.get("time_parsed"),
                    like=c.get("votes"), url=f"https://www.youtube.com/watch?v={vid}&lc={cid}",
                    source="youtube:ycd",
                    extra={"reply": bool(c.get("replies"))},
                ))
                n += 1
        except Exception as e:  # noqa: BLE001
            log(f"  youtube {vid} 评论失败 {type(e).__name__}")
        log(f"  youtube {vid} 评论 {n}")
    return recs
