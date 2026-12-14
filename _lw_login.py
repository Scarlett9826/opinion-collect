import asyncio
from oc.session import page_session
async def main():
    async with page_session(profile=".profiles/lingowhale", headless=False) as page:
        await page.goto("https://lingowhale.com/home", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)
        # 主动点开登录弹窗
        for sel in ("立即登录", "登录"):
            try:
                loc = page.get_by_text(sel, exact=True).first
                if await loc.count():
                    await loc.click(timeout=5000)
                    print(f"已点击「{sel}」，请扫码", flush=True)
                    break
            except Exception:
                continue
        for i in range(240):
            await asyncio.sleep(3)
            try:
                t = await page.evaluate("document.body.innerText")
            except Exception:
                continue
            if "立即登录" not in t and len(t) > 200:
                print("登录成功（页面不再显示「立即登录」）", flush=True)
                print("TEXT:", t[:150].replace("\n"," | "), flush=True)
                return
            if i % 10 == 0:
                print(f"  等待中 {i*3}s", flush=True)
        print("超时", flush=True)
asyncio.run(main())
