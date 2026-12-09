"""End-to-end local DOM/streaming prototype. No requests to DeepSeek."""
import asyncio
import json
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from .engine import FixtureQueue, LocalBrowser
from .storage import BrowserStore

HTML = br'''<!doctype html><meta charset="utf-8"><title>Local browser fixture</title>
<textarea aria-label="Message"></textarea><label><input type="checkbox" id="search">Search</label>
<label><input type="checkbox" id="thinking">Thinking</label><button>Send</button>
<div data-testid="previous"></div><div data-testid="answer" data-state="idle"></div>
<script>
const key=location.pathname,old=JSON.parse(localStorage.getItem(key)||'[]');
document.querySelector('[data-testid=previous]').textContent=JSON.stringify(old);
document.querySelector('button').onclick=()=>{
 const prompt=document.querySelector('textarea').value,out=document.querySelector('[data-testid=answer]');
 out.dataset.state='generating';out.textContent='partial';
 const special=prompt.match(/^fixture:(manual_login|captcha|rate_limited|offline|stall)$/);
 if(special){if(special[1]!=='stall')out.dataset.state=special[1];return;}
 const text=key+' | turn='+(old.length+1)+' | search='+document.querySelector('#search').checked+' | thinking='+document.querySelector('#thinking').checked+'\n'+prompt+'\nA | B\n1 | 2\nhttps://example.invalid/source';
 let i=0;out.textContent='';
 const timer=setInterval(()=>{out.textContent=text.slice(0,i+=20);if(i>=text.length){clearInterval(timer);old.push(prompt);localStorage.setItem(key,JSON.stringify(old));out.dataset.state='done';}},15);
};</script>'''


@asynccontextmanager
async def fixture():
    async def handler(reader,writer):
        try:
            await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'),3)
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: '+str(len(HTML)).encode()+b'\r\nConnection: close\r\n\r\n'+HTML)
            await writer.drain()
        except (asyncio.TimeoutError,asyncio.IncompleteReadError,ConnectionError): pass
        finally:
            writer.close()
            try: await writer.wait_closed()
            except ConnectionError: pass
    server=await asyncio.start_server(handler,'127.0.0.1',0)
    try: yield 'http://127.0.0.1:'+str(server.sockets[0].getsockname()[1])
    finally:
        server.close();await server.wait_closed()


async def self_test():
    started=time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='bridge-browser-prototype-') as folder:
        path=Path(folder);store=BrowserStore(path/'browser.db')
        try:
            for user in range(1,6): assert store.new_chat('test',user)==1
            async with fixture() as origin:
                async with LocalBrowser(origin,path/'profile') as browser:
                    queue=FixtureQueue(browser,store)
                    results=await asyncio.gather(*(queue.generate('job-'+str(u),'test',u,1,'hello-'+str(u),search=u==1,thinking=u==2) for u in range(1,6)))
                    for user,result in enumerate(results,1):
                        assert '/chat/'+str(user)+'/1' in result['text']
                        assert 'hello-'+str(user) in result['text']
                        assert 'partial' not in result['text'] and 'https://example.invalid/source' in result['text']
                    peak=browser.peak_pages;assert 1<=peak<=2 and browser.pages==0
                    assert store.new_chat('test',1)==2
                    await queue.generate('new-chat','test',1,2,'new dialog')
                    restored=await queue.generate('old-chat','test',1,1,'old dialog')
                    assert 'turn=2' in restored['text']
                # Persisted browser profile must survive a real process restart.
                async with LocalBrowser(origin,path/'profile') as browser:
                    queue=FixtureQueue(browser,store)
                    resumed=await queue.generate('restart','test',1,1,'after restart')
                    assert 'turn=3' in resumed['text']
                return {'ok':True,'mode':'local-fixture','users':5,'max_pages':peak,
                    'profile_persisted':True,'dialog_restore':True,'stream_completed':True,
                    'deepseek_automation_enabled':False,'seconds':round(time.perf_counter()-started,2)}
        finally: store.close()
