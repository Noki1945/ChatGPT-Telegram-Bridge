"""Optional headed, manual sign-in. No CAPTCHA/MFA solving or password logging."""
import asyncio
from .client import SchoolClient, ManualLogin


async def manual_browser_login(vault, settings):
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise ManualLogin() from None
    url = settings.get('url', 'https://sgo.spb-school.gazprom.ru').rstrip('/')
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        found = asyncio.get_running_loop().create_future()
        async def request(request):
            if request.method == 'GET' and request.url.startswith(url+'/webapi/'):
                headers = await request.all_headers()
                if headers.get('at') and not found.done():
                    found.set_result(headers['at'])
        page.on('request', request)
        try:
            await page.goto(url, wait_until='domcontentloaded')
            token = await asyncio.wait_for(found, 300)
            cookies = {c['name']: c['value'] for c in await context.cookies(url)}
            async with SchoolClient(vault, settings) as client:
                client.session = {'at': token}; client.http.headers['at'] = token
                for name, value in cookies.items(): client.http.cookies.set(name, value)
                await client.identify(); client.save_session()
            vault.set('grade:blocked', False)
        except Exception:
            vault.set('grade:blocked', True)
            raise ManualLogin() from None
        finally:
            await context.close(); await browser.close()
