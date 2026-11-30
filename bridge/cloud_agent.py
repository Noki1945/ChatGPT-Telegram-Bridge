"""Desktop executor. The cloud owns Telegram, history, quotas and OAuth refresh."""
import asyncio
import json
import logging
from urllib.parse import urlparse
import httpx


class CloudAgent:
    def __init__(self, vault, notify):
        self.vault, self.notify = vault, notify
        self.running = False
        self.jobs = {}

    async def run(self):
        connection = self.vault.get('cloud:connection')
        if not connection:
            raise ValueError('Облачное подключение не настроено.')
        base = connection['url'].rstrip('/')
        if urlparse(base).scheme != 'https' or not urlparse(base).hostname.endswith('.workers.dev'):
            raise ValueError('Нужен защищённый адрес Cloudflare Worker.')
        self.running = True
        try:
            async with httpx.AsyncClient(base_url=base, headers={'Authorization': 'Bearer ' + connection['desktop_secret']}, timeout=15) as client:
                while True:
                    try:
                        r = await client.post('/desktop/heartbeat', json={})
                        r.raise_for_status()
                        payload = r.json()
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
            result = await self.generate(spec)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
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
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)

    @staticmethod
    async def generate(spec):
        # Fixed official destination; the server supplies only a short-lived access token.
        async with httpx.AsyncClient(timeout=httpx.Timeout(720, connect=20)) as client:
            async with client.stream('POST', 'https://api.openai.com/v1/responses',
                    headers={'Authorization': 'Bearer ' + spec['access']}, json=spec['body']) as response:
                response.raise_for_status()
                lines = []
                buffered = ''
                async for line in response.aiter_lines():
                    if line.startswith('data:'):
                        lines.append(line[5:].lstrip())
                    elif not line:
                        raw, lines = '\n'.join(lines), []
                        if not raw or raw == '[DONE]':
                            continue
                        event = json.loads(raw)
                        if event.get('type') == 'response.output_text.delta':
                            buffered += event.get('delta', '')
                        if event.get('type') in ('response.failed', 'response.incomplete', 'error'):
                            code = event.get('response', {}).get('error', {}).get('code') or event.get('error', {}).get('code') or 'unknown'
                            if isinstance(code, str) and len(code) < 100 and all(ch.isascii() and (ch.isalnum() or ch == '_') for ch in code):
                                logging.getLogger('bridge').warning('OpenAI inference event code: %s', code)
                            raise ValueError('Inference failed')
                        if event.get('type') == 'response.completed':
                            data = event['response']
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
                            return {'text': answer, 'usage': data.get('usage')}
                raise ValueError('Incomplete stream')
