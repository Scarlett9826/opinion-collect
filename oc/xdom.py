"""从已渲染的 X 页面 DOM 提取推文。

背景：2026-12 起 X 的 Web 端不再通过可拦截的 GraphQL 响应下发时间线，
但页面照常渲染。因此改为直接读 DOM：`article` 元素里含作者、正文、
状态链接（可取出 tweet id）和相对时间。

相对时间（"9h" / "Dec 2"）精度低于接口时间，记录里标 `time_approx`。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from .core import make_record

EXTRACT_JS = """() => {
  const arts = [...document.querySelectorAll('article')];
  return arts.map(a => {
    const links = [...a.querySelectorAll('a[href*="/status/"]')]
      .map(x => x.getAttribute('href') || '');
    const hit = links.find(h => /\\/status\\/\\d+/.test(h)) || '';
    const m = hit.match(/^\\/([^/]+)\\/status\\/(\\d+)/);
    const txt = (a.innerText || '').trim();
    return {
      id: m ? m[2] : '',
      author: m ? m[1] : '',
      text: txt,
      href: hit,
      pinned: txt.startsWith('Pinned'),
    };
  }).filter(x => x.id);
}"""


def parse_relative(label: str, now: int | None = None) -> int | None:
    """'9h' / '12m' / '3d' / 'Dec 2' / 'Dec 2, 2025' -> epoch（近似）。"""
    if not label:
        return None
    now = int(now or datetime.now(timezone.utc).timestamp())
    s = label.strip()
    m = re.fullmatch(r"(\d+)\s*([smhd])", s)
    if m:
        n = int(m.group(1))
        unit = {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
        return now - n * unit
    m = re.fullmatch(r"([A-Z][a-z]{2})\s+(\d{1,2})(?:,\s*(\d{4}))?", s)
    if m:
        month = datetime.strptime(m.group(1), "%b").month
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else datetime.now(timezone.utc).year
        try:
            dt = datetime(year, month, day, 12, tzinfo=timezone.utc)
        except ValueError:
            return None
        ts = int(dt.timestamp())
        return ts if ts <= now else ts - 365 * 86400
    return None


TIME_RE = re.compile(r"^(Pinned\s+)?(.+?)\n@[\w]+", re.S)
LINE_TIME = re.compile(r"^(?:\d+[smhd]|[A-Z][a-z]{2} \d{1,2}(?:, \d{4})?)$")


def split_article(raw: dict) -> dict:
    """把 article.innerText 拆成 名称/时间/正文/互动数。"""
    text = raw.get("text") or ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines and lines[0] == "Pinned":
        lines = lines[1:]

    handle_line = next((i for i, ln in enumerate(lines) if ln.startswith("@")), -1)
    time_label = ""
    if 0 <= handle_line < len(lines) - 1 and LINE_TIME.match(lines[handle_line + 1]):
        time_label = lines[handle_line + 1]

    start = handle_line + 1 if handle_line >= 0 else 0
    if time_label and start < len(lines) and lines[start] == time_label:
        start += 1
    body: list[str] = []
    for ln in lines[start:]:
        if re.fullmatch(r"[\d.]+[KMB]?", ln):  # 互动数字行，正文到此为止
            break
        if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", ln):  # 视频时长
            continue
        body.append(ln)

    return {
        "name": lines[0] if lines else "",
        "handle": lines[handle_line].lstrip("@") if handle_line >= 0 else raw.get("author", ""),
        "time_label": time_label,
        "body": "\n".join(body).strip(),
        "pinned": raw.get("pinned", False),
    }


def to_records(items: list[dict], *, parent: str = "", relation: str = "root",
               now: int | None = None) -> list[dict]:
    """items 来自 extract_articles + split_article 的结果。"""
    recs: list[dict] = []
    for raw in items:
        parts = split_article(raw)
        tid = str(raw.get("id") or "")
        if not tid:
            continue
        ts = parse_relative(parts["time_label"], now)
        handle = parts["handle"] or raw.get("author") or ""
        kind = "comment" if parent else "post"
        recs.append(make_record(
            "x", kind, tid,
            root_id=parent or tid,
            parent_id=parent or "",
            relation=relation if parent else "root",
            text=parts["body"],
            author=handle,
            time=ts,
            like=None,
            url=f"https://x.com/{handle or 'i'}/status/{tid}",
            source="x:dom",
            extra={
                "name": parts["name"],
                "time_label": parts["time_label"],
                "time_approx": ts is not None,
                "pinned": parts["pinned"],
            },
        ))
    return recs
