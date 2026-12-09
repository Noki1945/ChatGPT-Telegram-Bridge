"""One manual login in a dedicated local profile; never imports browser cookies."""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bridge.storage import data_dir


async def main():
    from playwright.async_api import async_playwright
    directory=data_dir()/'deepseek-web'
    directory.mkdir(parents=True,exist_ok=True)
    status=directory/'setup-status.json'
    status.write_text(json.dumps({'state':'opening'}),encoding='utf-8')
    try:
        async with async_playwright() as playwright:
            context=await playwright.chromium.launch_persistent_context(
                str(directory/'profile'),headless=False,viewport={'width':1200,'height':800})
            try:
                page=context.pages[0] if context.pages else await context.new_page()
                await page.goto('https://chat.deepseek.com/',wait_until='domcontentloaded',timeout=60000)
                status.write_text(json.dumps({'state':'manual_login','message':'Sign in manually, then close this browser window.'}),encoding='utf-8')
                # The user controls login, CAPTCHA and verification codes.
                await context.wait_for_event('close',timeout=0)
                status.write_text(json.dumps({'state':'closed','verified':False}),encoding='utf-8')
            finally:
                await context.close()
    except Exception as error:
        # Browser errors may contain session-bearing URLs; save only the class.
        status.write_text(json.dumps({'state':'error','kind':type(error).__name__}),encoding='utf-8')
        raise SystemExit(1) from None


if __name__=='__main__': asyncio.run(main())
