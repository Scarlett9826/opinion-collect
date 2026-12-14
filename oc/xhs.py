"""小红书：搜索笔记 + 笔记评论（一级/楼下回复）。

小红书把会话绑在设备上，注入别处的 cookie 通常会触发"电脑设备登录超限"，
因此推荐用 `login xiaohongshu --profile .profiles/xhs` 扫码登录一次，
之后复用同一个 profile。

页面结构变化频繁，这里用多组候选选择器，取不到就如实返回 0 并说明。
"""
from __future__ import annotations

import random
import time

from .core import make_record

# 小红书风控很敏感：单次会话里控制请求密度，绝不并发
MIN_GAP = 2.5          # 两个动作之间的最小间隔（秒）
MAX_GAP = 6.0
MAX_NOTES_PER_RUN = 8  # 单次最多看几条笔记
COOLDOWN_MIN = 30      # 两次采集之间至少隔多久（分钟）


def _human_pause(extra: float = 0.0) -> None:
    time.sleep(random.uniform(MIN_GAP, MAX_GAP) + extra)


def cooldown_left(profile: str) -> int:
    """距离上次采集还差多少秒；0 表示可以跑。"""
    from pathlib import Path as _P
    stamp = _P(profile) / ".last_run"
    if not stamp.exists():
        return 0
    try:
        last = float(stamp.read_text().strip())
    except (ValueError, OSError):
        return 0
    return max(0, int(COOLDOWN_MIN * 60 - (time.time() - last)))


def mark_run(profile: str) -> None:
    from pathlib import Path as _P
    try:
        (_P(profile) / ".last_run").write_text(str(time.time()))
    except OSError:
        pass

NOTE_LINK_JS = r"""() => {
  const best = new Map();
  for (const a of document.querySelectorAll('a[href*="/explore/"], a[href*="/search_result/"]')) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/(?:explore|search_result)\/([0-9a-f]{16,})/);
    if (!m) continue;
    const id = m[1];
    const hasToken = href.includes('xsec_token');
    const prev = best.get(id);
    // 同一篇笔记可能出现多个链接，优先保留带 xsec_token 的那个
    if (!prev || (hasToken && !prev.hasToken)) {
      const card = a.closest('section, li, div');
      const text = (card ? card.innerText : a.innerText) || '';
      best.set(id, {id, href, hasToken, text: text.trim().slice(0, 300)});
    }
  }
  return [...best.values()];
}"""

COMMENT_JS = """() => {
  const pick = (sel) => [...document.querySelectorAll(sel)];
  let items = pick('.comment-item');
  if (!items.length) items = pick('[class*="comment-item"]');
  const rows = items.map(el => {
    const txt = (el.innerText || '').trim();
    const lines = txt.split('\\n').filter(Boolean);
    return {text: txt.slice(0, 500), lines: lines.slice(0, 4)};
  });
  return rows;
}"""


RISK_MARKERS = ("安全限制", "300012", "当前网络存在风险", "设备登录超限")


async def _blocked(page) -> str:
    """返回拦截原因；正常页面返回空串。"""
    try:
        text = await page.evaluate("document.body.innerText")
    except Exception:  # noqa: BLE001
        return ""
    for m in RISK_MARKERS:
        if m in (text or ""):
            return m
    return ""


async def _notes(page, keyword: str, *, limit: int = 20,
                 search_scrolls: int = 8) -> list[dict]:
    import urllib.parse
    url = ("https://www.xiaohongshu.com/search_result?keyword="
           + urllib.parse.quote(keyword))
    await page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(5000)
    blocked = await _blocked(page)
    if blocked:
        raise SystemExit(f"xiaohongshu: 页面被拦截（{blocked}）。这不是登录问题，"
                         "换一个网络再试，或稍后重试。")
    for _ in range(max(2, search_scrolls)):
        await page.mouse.wheel(0, random.randint(1600, 2600))
        await page.wait_for_timeout(random.randint(1800, 3500))
    notes = await page.evaluate(NOTE_LINK_JS)
    return notes[:limit]


async def _note_comments(page, note: dict, *, max_scrolls: int = 4) -> list[dict]:
    href = note["href"].replace("&amp;", "&")
    url = href if href.startswith("http") else f"https://www.xiaohongshu.com{href}"
    if "xsec_token" not in url:
        url += ("&" if "?" in url else "?") + "xsec_source=pc_search"
    try:
        _human_pause()
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(random.randint(4000, 7000))
        for _ in range(max_scrolls):
            await page.mouse.wheel(0, random.randint(1200, 2000))
            await page.wait_for_timeout(random.randint(1500, 3000))
        return await page.evaluate(COMMENT_JS)
    except Exception:  # noqa: BLE001
        return []


async def collect(page, keywords: list[str], *, per_keyword: int = 20,
                  max_notes: int = 15, comment_scrolls: int = 6,
                  with_comments: bool = False, search_scrolls: int = 8,
                  log=print) -> list[dict]:
    notes: dict[str, dict] = {}
    for kw in keywords:
        got = await _notes(page, kw, limit=per_keyword, search_scrolls=search_scrolls)
        log(f"  xhs 搜索「{kw}」→ {len(got)} 条")
        for n in got:
            notes.setdefault(n["id"], n)
        if len(notes) >= max_notes:
            break

    picked = list(notes.values())[:min(max_notes, MAX_NOTES_PER_RUN)]
    recs: list[dict] = []
    for i, n in enumerate(picked, 1):
        lines = [ln for ln in (n.get("text") or "").split("\n") if ln.strip()]
        title = lines[0] if lines else ""
        body = "\n".join(lines[1:]) if len(lines) > 1 else ""
        recs.append(make_record(
            "xiaohongshu", "post", n["id"],
            text=body, author="", time=None, like=None,
            url=f"https://www.xiaohongshu.com{n['href']}",
            source="xiaohongshu:dom",
            extra={"title": title},
        ))
        comments = []
        if with_comments:   # 默认不开笔记页：打不开的页面反复去开只会加重风控
            comments = await _note_comments(page, n, max_scrolls=comment_scrolls)
        for j, c in enumerate(comments):
            cid = f'{n["id"]}-c{j}'
            recs.append(make_record(
                "xiaohongshu", "comment", cid, root_id=n["id"], parent_id=n["id"],
                relation="reply", text=c.get("text") or "", author="", time=None,
                like=None, url=f"https://www.xiaohongshu.com{n['href']}",
                source="xiaohongshu:dom",
                extra={"flat": True,
                       "note": "DOM 未提供稳定父评论 id，楼中楼按平铺记录"},
            ))
        log(f"  [{i}/{len(picked)}] {n['id']} 评论 {len(comments)}")
    return recs
