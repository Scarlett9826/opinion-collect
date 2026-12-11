"""Browser fallback for pages that refuse plain HTTP.

The upstream playbook documents the reason: 公众号文章经搜狗跳转后，
"必须在真实浏览器里打开，直接请求会被拦"。So a real Chrome session is the
reliable path for那些链接, while plain HTTP remains the fast path for永久链接.

The browser is driven by Playwright and keeps a persistent profile, so a
captcha solved once is remembered for later runs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Markers that mean "a human has to act before the page will render".
BLOCK_MARKERS = ("环境异常", "完成验证后即可继续访问", "antispider", "验证码")


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def fetch_many(urls: list[str], *, profile_dir: str, headless: bool = False,
               timeout_ms: int = 30000, verify_wait_s: int = 180,
               on_log: Callable[[str], None] | None = None) -> list[dict]:
    """Open each URL in one browser session; return html + final url per input."""
    from playwright.sync_api import sync_playwright

    log = on_log or (lambda _m: None)
    out: list[dict] = []
    Path(profile_dir).mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            profile_dir, channel="chrome", headless=headless,
            user_agent=UA, locale="zh-CN", viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        for url in urls:
            item = {"url": url, "final_url": url, "html": "", "error": None}
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                html = page.content()
                if any(m in page.url or m in html[:4000] for m in BLOCK_MARKERS):
                    log(f"检测到验证页，请在浏览器窗口完成后等待（最多 {verify_wait_s}s）")
                    waited = 0
                    while waited < verify_wait_s:
                        page.wait_for_timeout(3000)
                        waited += 3
                        html = page.content()
                        if not any(m in page.url or m in html[:4000] for m in BLOCK_MARKERS):
                            break
                item["html"] = html
                item["final_url"] = page.url
            except Exception as e:  # noqa: BLE001 - report, never abort the batch
                item["error"] = f"{type(e).__name__}"
            out.append(item)
            log(f"  browser: {item['final_url'][:80]} len={len(item['html'])} err={item['error']}")

        ctx.close()
    return out
