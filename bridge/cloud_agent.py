"""Desktop executor. The cloud owns Telegram, history, quotas and OAuth refresh."""
import asyncio
import json
import logging
import time
from urllib.parse import urlparse
import httpx
from .network import internet_proxy


class CloudAgent:
    def __init__(self, vault, notify):
        self.vault, self.notify = vault, notify
        self.running = False
        self.jobs = {}
        self.model_client = None
        self.local_ai=self.local_inference=None

    async def run(self):
        connection = self.vault.get('cloud:connection')
        if not connection:
            raise ValueError('Облачное подключение не настроено.')
        base = connection['url'].rstrip('/')
        if urlparse(base).scheme != 'https' or not urlparse(base).hostname.endswith('.workers.dev'):
            raise ValueError('Нужен защищённый адрес Cloudflare Worker.')
        self.running = True
        try:
            proxy=internet_proxy()
            async with httpx.AsyncClient(base_url=base, headers={'Authorization': 'Bearer ' + connection['desktop_secret']}, timeout=25,proxy=proxy,trust_env=False) as client, httpx.AsyncClient(timeout=httpx.Timeout(720, connect=20), limits=httpx.Limits(max_connections=2, max_keepalive_connections=2, keepalive_expiry=60),proxy=proxy,trust_env=False) as model_client:
                self.model_client = model_client
                async def heartbeat():
                    while True:
                        try:
                            thermal=getattr(self.local_inference,'thermal',None)
                            r = await client.post('/desktop/heartbeat', json={'local_ai_ready':bool(self.local_ai and self.local_ai.ready),'local_ai_cooling':bool(thermal and thermal.blocked),'gpu_temperature':getattr(thermal,'temperature',None)}, timeout=4)
                            r.raise_for_status()
                            payload = r.json()
                            if payload.get('local_ai_cooling') and thermal and not thermal.blocked:
                                thermal.blocked=True;thermal.start_cooldown()
                            for job in payload.get('cancelled', []):
                                if job in self.jobs:
                                    self.jobs[job].cancel()
                            job = payload.get('job')
                            if job is not None and job not in self.jobs:
                                task = asyncio.create_task(self.execute(client, job))
                                self.jobs[job] = task
                                task.add_done_callback(lambda task, job=job: self.jobs.pop(job, None))
                            self.notify(telegram='Компьютер на связи с облачным резервом')
                        except (httpx.HTTPError, ValueError, KeyError):
                            self.notify(telegram='Нет связи с облаком; резерв принимает новые запросы через 15 с')
                        await asyncio.sleep(5)
                async def intake():
                    while True:
                        try:
                            response = await client.post('/desktop/next', json={})
                            response.raise_for_status()
                            job = response.json().get('job')
                            if job is not None and job not in self.jobs:
                                task = asyncio.create_task(self.execute(client, job))
                                self.jobs[job] = task
                                task.add_done_callback(lambda task, job=job: self.jobs.pop(job, None))
                            if job is not None: await asyncio.sleep(.1)
                        except (httpx.HTTPError, ValueError, KeyError):
                            await asyncio.sleep(1)
                workers = [asyncio.create_task(heartbeat()), asyncio.create_task(intake())]
                try:
                    await asyncio.gather(*workers)
                finally:
                    for worker in workers: worker.cancel()
                    await asyncio.gather(*workers, return_exceptions=True)
                    try:
                        await client.post('/desktop/offline',json={},timeout=2)
                    except httpx.HTTPError:pass
        finally:
            self.running = False
            tasks = list(self.jobs.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def execute(self, client, job):
        result = {'error': True}
        claimed = False
        try:
            response = await client.post('/desktop/claim', json={'id': job})
            if response.status_code == 409:
                return
            response.raise_for_status()
            spec = response.json()
            claimed = True
            if spec.get('kind')=='local_warm':
                if self.local_inference is None:result={'error':True,'code':'local_unavailable'}
                else:result=await self.local_inference.warm(spec.get('model'),spec.get('effort'))
            elif spec.get('kind')=='local':
                if self.local_inference is None:
                    result={'error':True,'code':'local_unavailable'}
                elif getattr(getattr(self.local_inference,'thermal',None),'blocked',False):result={'error':True,'code':'local_thermal'}
                else:
                    spec=await self.local_media(client,spec,job)
                    result=await self.local_inference.generate(spec)
            elif spec.get('kind') == 'deepseek_web':
                result={'error':True,'code':'provider_removed'}
            else:
                result = await self.generate(spec, self.model_client)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            from .local_inference import LocalError
            if isinstance(exc,LocalError):result={'error':True,'code':exc.code}
            # Never report native exceptions: they can contain credential-bearing URLs.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            reason = str(exc) if type(exc) is ValueError and str(exc) in ('Inference failed', 'No text', 'Incomplete stream') else 'unknown'
            logging.getLogger('bridge').warning('Desktop inference failed: %s HTTP %s reason %s', type(exc).__name__, status, reason)
        finally:
            if claimed:
                for attempt in range(3):
                    try:
                        response = await client.post('/desktop/result', json={'id': job, 'result': result})
                        if response.status_code in (200, 409):
                            break
                    except (httpx.HTTPError, RuntimeError):
                        pass
                    await asyncio.sleep(1)

    @staticmethod
    async def local_media(client,spec,job):
        import base64
        from .local_inference import LocalError
        messages=spec.get('messages',[])
        latest=messages[-1] if messages else {}
        content=latest.get('content')
        if not isinstance(content,list) or not any(p.get('type')=='image_ref' for p in content):return spec
        from .local_inference import OCR_MODES
        if spec.get('model') not in OCR_MODES or sum(p.get('type')=='image_ref' for p in content)!=1:raise LocalError('input_limit')
        parts=[]
        for part in content:
            if part.get('type')!='image_ref':parts.append(part);continue
            if part.get('mime') not in ('image/jpeg','image/png','image/webp'):raise LocalError('input_limit')
            data=bytearray()
            async with client.stream('POST','/desktop/media',json={'id':job,'file_id':part['file_id']},timeout=90) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data)>10*1024*1024:raise LocalError('input_limit')
            parts.append({'type':'image_url','image_url':{'url':'data:'+part['mime']+';base64,'+base64.b64encode(data).decode('ascii')}})
        return {**spec,'messages':[*messages[:-1],{**latest,'content':parts}]}

    @staticmethod
    async def generate(spec, client=None):
        # Fixed official destination; the server supplies only a short-lived access token.
        if client is None:
            async with httpx.AsyncClient(timeout=httpx.Timeout(720, connect=20)) as owned:
                return await CloudAgent.generate(spec, owned)
        if spec.get('kind') == 'api':
            destinations = {'openai':'https://api.openai.com/v1', 'deepseek':'https://api.deepseek.com',
                            'groq':'https://api.groq.com/openai/v1', 'openrouter':'https://openrouter.ai/api/v1'}
            base = destinations.get(spec.get('provider'))
            if not base: raise ValueError('Unsupported API provider')
            started = time.perf_counter()
            responses=spec.get('format')=='responses'
            async with asyncio.timeout(120), client.stream('POST', base+('/responses' if responses else '/chat/completions'), headers={
                    'Authorization':'Bearer '+spec['api_key']}, json=spec['body'], timeout=120) as response:
                response.raise_for_status()
                parts=[]; size=0
                async for part in response.aiter_bytes():
                    size += len(part)
                    if size > 1_000_000: raise ValueError('API response too large')
                    parts.append(part)
                data=json.loads(b''.join(parts))
            answer='\n'.join(p.get('text','') for item in data.get('output',[]) for p in item.get('content',[]) if p.get('type')=='output_text') if responses else data.get('choices',[{}])[0].get('message',{}).get('content')
            search_required=spec['body'].get('tool_choice')=='required'
            web_used=any(item.get('type')=='web_search_call' for item in data.get('output',[])) if responses else search_required and any(t.get('type')=='browser_search' for t in spec['body'].get('tools',[]))
            if search_required and not web_used: raise ValueError('Web search was not confirmed')
            if not isinstance(answer,str) or not answer.strip(): raise ValueError('No text')
            return {'text':answer,'usage':data.get('usage'),'web_used':bool(web_used),
                    'timing':{'first_token_ms':None,'inference_ms':round((time.perf_counter()-started)*1000)}}
        started = time.perf_counter()
        async with client.stream('POST', 'https://api.openai.com/v1/responses',
                headers={'Authorization': 'Bearer ' + spec['access']}, json=spec['body']) as response:
            response.raise_for_status()
            lines = []
            buffered = ''
            first_token = None
            web_used = False
            async for line in response.aiter_lines():
                if line.startswith('data:'):
                    lines.append(line[5:].lstrip())
                elif not line:
                    raw, lines = '\n'.join(lines), []
                    if not raw or raw == '[DONE]':
                        continue
                    event = json.loads(raw)
                    if 'web_search_call' in event.get('type', '') or event.get('item', {}).get('type') == 'web_search_call':
                        web_used = True
                    if event.get('type') == 'response.output_text.delta':
                        if first_token is None and event.get('delta'):
                            first_token = round((time.perf_counter() - started) * 1000)
                        buffered += event.get('delta', '')
                    if event.get('type') in ('response.failed', 'response.incomplete', 'error'):
                        code = event.get('response', {}).get('error', {}).get('code') or event.get('error', {}).get('code') or 'unknown'
                        if isinstance(code, str) and len(code) < 100 and all(ch.isascii() and (ch.isalnum() or ch == '_') for ch in code):
                            logging.getLogger('bridge').warning('OpenAI inference event code: %s', code)
                        raise ValueError('Inference failed')
                    if event.get('type') == 'response.completed':
                        data = event['response']
                        web_used = web_used or any(item.get('type') == 'web_search_call' for item in data.get('output', []))
                        texts = []
                        for item in data.get('output', []):
                            for part in item.get('content', []):
                                if part.get('type') != 'output_text':
                                    continue
                                text = part.get('text', '')
                                sources = []
                                for annotation in part.get('annotations', []):
                                    url = annotation.get('url', '')
                                    if annotation.get('type') == 'url_citation' and url.startswith(('https://', 'http://')) and url not in sources:
                                        sources.append(url)
                                texts.append(text + ('\n' + '\n'.join(sources) if sources else ''))
                        answer = '\n'.join(texts) or buffered
                        if not answer.strip():
                            raise ValueError('No text')
                        return {'text': answer, 'usage': data.get('usage'), 'web_used': web_used, 'timing': {'first_token_ms': first_token, 'inference_ms': round((time.perf_counter() - started) * 1000)}}
            raise ValueError('Incomplete stream')
