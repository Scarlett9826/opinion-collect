"""各站点人工登录：打开真实浏览器，**验证登录态真的生效**后再保存。

早先只检查 cookie 是否存在，结果游客也会被下发 `web_session`，
导致窗口秒关、人来不及扫码。现在改为调用各站"我是谁"的接口做判定。
"""
from __future__ import annotations

from pathlib import Path

SITES = {
    "x": {
        "url": "https://x.com/login",
        "verify": "https://x.com/i/api/1.1/account/settings.json",
        "ok": lambda j: bool((j or {}).get("screen_name")),
    },
    "bilibili": {
        "url": "https://passport.bilibili.com/login",
        "verify": "https://api.bilibili.com/x/web-interface/nav",
        "ok": lambda j: bool(((j or {}).get("data") or {}).get("isLogin")),
    },
    "zhihu": {
        "url": "https://www.zhihu.com/signin",
        "verify": "https://www.zhihu.com/api/v4/me",
        "ok": lambda j: bool((j or {}).get("id")),
    },
    "xiaohongshu": {
        "url": "https://www.xiaohongshu.com",
        "verify": "https://edith.xiaohongshu.com/api/sns/web/v2/user/me",
        "ok": lambda j: ((j or {}).get("data") or {}).get("guest") is False,
    },
    "weibo": {
        "url": "https://weibo.com/login.php",
        "verify": "https://weibo.com/ajax/profile/info",
        "ok": lambda j: bool(((j or {}).get("data") or {}).get("user")),
    },
    "weread": {
        "url": "https://weread.qq.com/",
        "verify": "https://weread.qq.com/web/shelf/sync",
        # 书架接口在有登录态时返回 books，未登录返回 400/errcode
        "ok": lambda j: isinstance((j or {}).get("books"), list),
    },
    "douyin": {
        "url": "https://www.douyin.com/",
        "verify": "https://www.douyin.com/aweme/v1/web/im/user/info/",
        "ok": lambda j: bool(((j or {}).get("data") or {}).get("user_id")),
    },
}


async def _whoami(page, conf: dict) -> tuple[bool, str]:
    from .session import page_fetch
    try:
        r = await page_fetch(page, conf["verify"])
        data = r.get("json") or {}
        if conf["ok"](data):
            return True, str(data)[:120]
    except Exception:  # noqa: BLE001
        pass
    return False, ""


async def login(profile_dir: str, site: str, *, timeout_s: int = 900,
                log=print) -> bool:
    from .session import page_session

    conf = SITES.get(site)
    if not conf:
        raise SystemExit(f"不支持的站点：{site}（可选：{', '.join(SITES)}）")

    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    async with page_session(profile=profile_dir, headless=False) as page:
        await page.goto(conf["url"], wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)
        # 小红书首页不会自动弹登录框，主动点一下
        if site == "xiaohongshu":
            for sel in ('text=登录', '.login-btn', 'button:has-text("登录")'):
                try:
                    el = page.locator(sel).first
                    if await el.count():
                        await el.click(timeout=3000)
                        break
                except Exception:  # noqa: BLE001
                    continue
        log(f"请在窗口里完成 {site} 登录并扫码，我会一直等到成功（上限 {timeout_s//60} 分钟）…")

        waited = 0
        while waited < timeout_s:
            await page.wait_for_timeout(3000)
            waited += 3
            ok, info = await _whoami(page, conf)
            if ok:
                log(f"登录成功：{info}")
                log(f"会话已保存到 {profile_dir}")
                return True
            if waited % 30 == 0:
                log(f"  仍在等待… {waited}s（扫完码请别关窗口）")
        log("超时：未检测到有效登录态")
        return False
