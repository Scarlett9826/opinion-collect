"""共享浏览器会话：持久化 profile 或注入 cookie，二者选一。"""
from __future__ import annotations

import random
import tempfile
from contextlib import asynccontextmanager

def _chrome_major() -> str:
    """读本机 Chrome 主版本，UA 与真实浏览器不一致时容易被风控挑出来。"""
    import re
    import subprocess
    for exe in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "google-chrome", "chromium"):
        try:
            out = subprocess.run([exe, "--version"], capture_output=True,
                                 text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        m = re.search(r"(\d+)\.", out)
        if m:
            return m.group(1)
    return "131"


UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{_chrome_major()}.0.0.0 Safari/537.36")

LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled",
               "--no-first-run", "--no-default-browser-check"]
IGNORE = ["--enable-automation"]

# 常见自动化特征：webdriver 为真、语言只剩 en-US、插件为空、权限查询异常
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});
if (window.chrome === undefined) { window.chrome = {runtime: {}}; }
const origQuery = window.navigator.permissions && window.navigator.permissions.query;
if (origQuery) {
  window.navigator.permissions.query = (p) => (
    p && p.name === 'notifications'
      ? Promise.resolve({state: Notification.permission})
      : origQuery(p));
}
"""


@asynccontextmanager
async def page_session(*, profile: str | None = None, cookies: list[dict] | None = None,
                       headless: bool = True, viewport=(1400, 950),
                       timezone_id: str = "Asia/Shanghai"):
    """给一个已就绪的 page；退出时关闭浏览器。

    有 cookies 时用临时 profile（比一次性 context 更不容易被判自动化），
    否则用给定 profile 目录（可复用人工登录态）。
    """
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        user_dir = profile or tempfile.mkdtemp(prefix="oc-")
        # 窗口尺寸也随机化：固定 1400x950 每次一样，是明显特征
        w = viewport[0] + random.randint(-40, 60)
        h = viewport[1] + random.randint(-50, 50)
        ctx = await pw.chromium.launch_persistent_context(
            user_dir, channel="chrome", headless=headless,
            ignore_default_args=IGNORE, args=LAUNCH_ARGS,
            user_agent=UA, locale="zh-CN", timezone_id=timezone_id,
            viewport={"width": w, "height": h})
        await ctx.add_init_script(STEALTH_JS)
        try:
            if cookies:
                await ctx.add_cookies(cookies)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            yield page
        finally:
            await ctx.close()


async def page_fetch(page, url: str, *, method: str = "GET") -> dict:
    """在页面上下文里发请求，自动带上该站 cookie。"""
    return await page.evaluate(
        """async ([u, m]) => {
            const r = await fetch(u, {credentials: 'include', method: m});
            const t = await r.text();
            let j = null;
            try { j = JSON.parse(t); } catch (e) {}
            return {status: r.status, json: j, text: j ? null : t.slice(0, 400)};
        }""", [url, method])
