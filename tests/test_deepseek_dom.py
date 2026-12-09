import asyncio
import pytest
from bridge.web_browser.deepseek import DeepSeekWeb
from bridge.web_browser.engine import LocalBrowser
from bridge.web_browser.prototype import fixture


@pytest.mark.asyncio
async def test_dom_stream_waits_for_new_completion_and_preserves_tables_links(tmp_path):
    async with fixture() as origin,LocalBrowser(origin,tmp_path/'profile') as browser:
        page=await browser.context.new_page()
        await page.set_content('''<textarea></textarea><div data-virtual-list-item-key="2"><div class="ds-assistant-message-main-content">old</div>
          <button role="button"></button><button role="button"></button><button role="button"></button><button role="button"></button></div>
          <div data-virtual-list-item-key="4"><div class="ds-assistant-message-main-content" id="new">partial</div></div>''')
        adapter=DeepSeekWeb(tmp_path/'service')
        task=asyncio.create_task(adapter.wait_answer(page,['2']))
        try:
            await asyncio.sleep(.4)
            assert not task.done(), 'Copy button for an older answer must not finish the new answer'
            await page.evaluate('''()=>{
              document.querySelector('#new').innerHTML='<p>done</p><table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table><a href="https://example.org/source">Source</a>';
              for(let i=0;i<4;i++){const b=document.createElement('button');b.setAttribute('role','button');document.querySelector('#new').parentElement.append(b);}
            }''')
            text=await asyncio.wait_for(task,3)
            assert 'partial' not in text and '| A | B |' in text and '[Source](https://example.org/source)' in text
        finally:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
            await page.close();await adapter.close()


@pytest.mark.asyncio
async def test_toggle_reads_control_state_instead_of_child_label(tmp_path):
    async with fixture() as origin,LocalBrowser(origin,tmp_path/'profile') as browser:
        page=await browser.context.new_page()
        await page.set_content('''<div class="ds-toggle-button" aria-pressed="true" onclick="this.setAttribute('aria-pressed',String(this.getAttribute('aria-pressed')!=='true'))"><span>Search</span></div>''')
        await DeepSeekWeb.toggle(page,'Search',False)
        assert await page.locator('.ds-toggle-button').get_attribute('aria-pressed')=='false'
        await DeepSeekWeb.toggle(page,'Search',True)
        assert await page.locator('.ds-toggle-button').get_attribute('aria-pressed')=='true'
        await page.close()
