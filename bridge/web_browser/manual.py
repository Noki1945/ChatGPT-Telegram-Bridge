"""User-driven login window. Does not fill credentials or read site replies."""
import asyncio
from pathlib import Path

from ..storage import data_dir
from .engine import configure_bundled_engine


async def open_manual_session():
    configure_bundled_engine()
    from playwright.async_api import async_playwright
    profile=data_dir()/'deepseek-web'/'embedded-profile'
    profile.mkdir(parents=True,exist_ok=True)
    async with async_playwright() as playwright:
        context=await playwright.chromium.launch_persistent_context(str(profile),
            channel='chromium',headless=False,viewport={'width':1100,'height':760},
            accept_downloads=False)
        try:
            page=context.pages[0] if context.pages else await context.new_page()
            # Navigation only. User performs sign-in, MFA and any CAPTCHA.
            await page.goto('https://chat.deepseek.com/',wait_until='domcontentloaded',timeout=60000)
            # Closing the login tab releases this app-owned profile even if an
            # OAuth flow left another blank tab/window behind.
            await page.wait_for_event('close',timeout=0)
            return {'closed':True,'authenticated':'not_verified'}
        finally: await context.close()
