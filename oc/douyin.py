"""抖音：热榜 + 搜索（需登录）。

限制说明：抖音的搜索与评论接口需要 a_bogus 签名，这里不内置签名破解，
改为在已登录的浏览器里读 DOM。未登录时搜索页只返回访客壳，会如实报错。
"""
from __future__ import annotations

from .core import make_record

VIDEO_JS = """() => {
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/video/"]')) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/\\/video\\/(\\d{8,})/);
    if (!m || seen.has(m[1])) continue;
    seen.add(m[1]);
    const card = a.closest('li, div');
    out.push({id: m[1], text: ((card ? card.innerText : a.innerText) || '').trim().slice(0, 200)});
  }
  return out;
}"""

COMMENT_JS = """() => {
  const nodes = [...document.querySelectorAll('[data-e2e="comment-item"], div[class*="comment-item"]')];
  return nodes.map(el => (el.innerText || '').trim().slice(0, 400)).filter(Boolean);
}"""


def _logged_in(text: str) -> bool:
    return "登录" not in text[:400]


async def search(page, terms: list[str], *, max_videos: int = 6,
                 comment_scrolls: int = 3, log=print) -> list[dict]:
    import urllib.parse
    videos: dict[str, dict] = {}
    for t in terms:
        url = "https://www.douyin.com/search/" + urllib.parse.quote(t)
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(6000)
        body = await page.evaluate("document.body.innerText")
        got = await page.evaluate(VIDEO_JS)
        if not got:
            if "登录" in body:
                log("  douyin: 未登录（页面出现登录入口），先运行 login douyin")
            else:
                log(f"  douyin: 没有解析到视频，页面文本 {len(body)} 字，可能改版或需要验证")
            continue
        for _ in range(2):
            await page.mouse.wheel(0, 2200)
            await page.wait_for_timeout(1500)
        got = await page.evaluate(VIDEO_JS)
        log(f"  douyin 搜索「{t}」→ {len(got)} 条")
        for g in got:
            videos.setdefault(g["id"], g)
        if len(videos) >= max_videos:
            break

    recs: list[dict] = []
    for v in list(videos.values())[:max_videos]:
        lines = [x for x in v["text"].split("\n") if x.strip()]
        recs.append(make_record(
            "douyin", "post", v["id"],
            text=v["text"], author="", time=None, like=None,
            url=f"https://www.douyin.com/video/{v['id']}",
            source="douyin:dom",
            extra={"title": lines[0] if lines else ""},
        ))
        try:
            await page.goto(f"https://www.douyin.com/video/{v['id']}", wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(5000)
            for _ in range(comment_scrolls):
                await page.mouse.wheel(0, 1800)
                await page.wait_for_timeout(1200)
            comments = await page.evaluate(COMMENT_JS)
        except Exception:  # noqa: BLE001
            comments = []
        for j, text in enumerate(comments):
            recs.append(make_record(
                "douyin", "comment", f'{v["id"]}-c{j}', root_id=v["id"], parent_id=v["id"],
                relation="reply", text=text, author="", time=None, like=None,
                url=f"https://www.douyin.com/video/{v['id']}",
                source="douyin:dom",
                extra={"flat": True, "note": "DOM 无稳定父评论 id，按平铺记录"},
            ))
        log(f"  douyin {v['id']} 评论 {len(comments)}")
    return recs
