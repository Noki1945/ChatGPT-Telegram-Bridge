import json
import time
import httpx
from .auth import RESOURCE
from .prompts import instructions


class InferenceError(Exception):
    def __init__(self, code, status=None, request_id=None):
        self.code, self.status, self.request_id = code, status, request_id
        messages = {
            'subscription_sharing_usage_limit_exceeded': 'Достигнут лимит приложения или подписки. Проверьте chatgpt.com/settings/usage.',
            'subscription_sharing_user_not_eligible': 'Подписка недоступна для этого аккаунта, региона или рабочего пространства.',
            'subscription_sharing_usage_unavailable': 'Проверка лимита временно недоступна. Повторите позже.',
            'subscription_sharing_unsupported_capability': 'Выбранная модель или функция не поддерживается этим подключением.',
            'incomplete': 'Ответ не завершён. Попробуйте сократить запрос.',
            'interrupted': 'Поток ответа прерван. Автоматический повтор отключён во избежание двойного запроса.',
        }
        super().__init__(messages.get(code, f'Ошибка OpenAI: {code}' + (f' (HTTP {status})' if status else '')))


def context_window(history, budget=24000):
    """Conservative byte budget; retain complete user/assistant turns, never cut content."""
    turns = []
    for item in history:
        if item['role'] == 'user' or not turns:
            turns.append([])
        turns[-1].append(item)
    selected, size = [], 0
    for turn in reversed(turns):
        cost = len(json.dumps(turn, ensure_ascii=False).encode())
        if cost + size > budget:
            break
        selected = turn + selected
        size += cost
    return selected


class Inference:
    def __init__(self, auth, store=None):
        self.auth = auth
        self.store = store
        self.catalog = {}

    async def models(self, cached=False):
        key = self.auth.active()
        saved = self.catalog.get(key)
        if cached and saved and time.monotonic() - saved[0] < 60:
            return saved[1]
        token = await self.auth.token()
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(RESOURCE + '/models', headers={'Authorization': 'Bearer ' + token})
            if r.status_code != 200:
                raise InferenceError('model_catalog', r.status_code, r.headers.get('x-request-id'))
            models = [m for m in r.json()['models'] if m.get('visibility') == 'list']
            self.catalog[key] = (time.monotonic(), models)
            return models

    async def generate(self, model, history, watch=True, effort='', web=False):
        token = await self.auth.token()
        body = dict(model=model, input=history, store=False, stream=True,
                    instructions=instructions(self.store.get('global_prompt') if self.store else None, watch))
        if effort:
            body['reasoning'] = {'effort': effort}
        if web:
            body['tools'] = [{'type': 'web_search'}]
        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=20)) as client:
            async with client.stream('POST', RESOURCE + '/responses', headers={'Authorization': 'Bearer ' + token}, json=body) as r:
                if r.status_code != 200:
                    raw = await r.aread()
                    try:
                        payload = json.loads(raw)
                        code = payload.get('error', {}).get('code') or 'admission_failed'
                    except (ValueError, AttributeError):
                        code = 'admission_failed'
                    raise InferenceError(code, r.status_code, r.headers.get('x-request-id'))
                data = []
                completed = False

                def event(lines):
                    if not lines:
                        return None
                    text = '\n'.join(lines)
                    return None if text == '[DONE]' else json.loads(text)

                async for line in r.aiter_lines():
                    if line.startswith('data:'):
                        data.append(line[5:].lstrip())
                    elif not line:
                        item, data = event(data), []
                        if not item:
                            continue
                        kind = item.get('type')
                        if kind == 'response.output_text.delta':
                            yield item['delta']
                        elif kind == 'response.completed':
                            completed = True
                            sources = []
                            for output in item.get('response', {}).get('output', []):
                                for content in output.get('content', []):
                                    for annotation in content.get('annotations', []):
                                        if annotation.get('type') == 'url_citation' and annotation.get('url', '').startswith(('https://', 'http://')):
                                            url = annotation['url']
                                            if url not in sources:
                                                sources.append(url)
                            if sources:
                                yield '\n\nИсточники:\n' + '\n'.join(sources)
                        elif kind in ('response.failed', 'response.incomplete', 'error'):
                            error = item.get('response', {}).get('error') or item.get('error') or {}
                            raise InferenceError(error.get('code') or ('incomplete' if kind == 'response.incomplete' else 'response_failed'))
                if not completed:
                    raise InferenceError('interrupted')
