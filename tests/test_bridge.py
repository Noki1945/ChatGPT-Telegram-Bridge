import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from bridge.auth import validate_id, AuthError, AUTH
from bridge.storage import Store
from bridge.bot import authorized, split_text, BridgeBot
from bridge.inference import Inference, InferenceError, context_window
from bridge.media import document_parts, image_part
from bridge.secrets import Vault
from bridge.media import BoundedBuffer, MAX_BYTES


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'test.db')


def test_access_control():
    def msg(uid=7, cid=7, typ='private'):
        return {'from': {'id': uid}, 'chat': {'id': cid, 'type': typ}}
    assert authorized(msg(), 7, -10)
    assert authorized(msg(cid=-10, typ='supergroup'), 7, -10)
    assert not authorized(msg(uid=8), 7, -10)
    assert not authorized(msg(cid=-11, typ='group'), 7, -10)
    assert not authorized(dict(msg(), sender_chat={'id': -10}), 7, -10)
    assert not authorized(msg(cid=8), 7, -10)


def test_unicode_split():
    text = '🙂я\n' * 4000
    chunks = split_text(text)
    assert ''.join(chunks) == text
    assert all(len(c.encode('utf-16-le')) // 2 <= 3900 for c in chunks)


def test_storage_isolation_persistence_and_export(store, tmp_path):
    a, b = store.create(7, 'a'), store.create(7, 'b')
    store.append(a, 'user', 'private a')
    store.append(b, 'user', 'private b')
    store.link(7, 100, a)
    assert store.current(7, 'a') == a
    assert store.linked(8, 100) is None
    with pytest.raises(ValueError):
        store.dialog(a, 7, 'b')
    reopened = Store(tmp_path / 'test.db')
    assert reopened.current(7, 'a') == a
    assert reopened.history(b)[0]['content'] == 'private b'
    for suffix in ('json', 'md'):
        path = tmp_path / ('export.' + suffix)
        store.export(a, path)
        assert 'private a' in path.read_text(encoding='utf-8')
    store.delete(a)
    assert store.linked(7, 100) is None
    assert store.history(b)


def test_durable_dedup_and_interruption(store, tmp_path):
    assert store.enqueue(12, {'text': 'hi'})
    assert not store.enqueue(12, {'text': 'hi'})
    store.execute("UPDATE inbox SET status='running' WHERE id=12")
    reopened = Store(tmp_path / 'test.db')
    assert reopened.rows('SELECT status FROM inbox')[0]['status'] == 'interrupted'


def test_context_complete_turns():
    hist = [{'role': 'user', 'content': 'old' * 100}, {'role': 'assistant', 'content': 'answer'},
            {'role': 'user', 'content': 'new'}, {'role': 'assistant', 'content': 'ok'}]
    assert context_window(hist, 120) == hist[-2:]


def test_jwt_signature_nonce_audience_identity():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk['kid'] = 'test'
    payload = dict(sub='subject', iss=AUTH, aud='issued', exp=time.time()+100, iat=time.time(), nonce='nonce')
    token = jwt.encode(payload, key, algorithm='RS256', headers={'kid': 'test'})
    assert validate_id(token, {'keys': [jwk]}, 'issued', 'nonce')['sub'] == 'subject'
    with pytest.raises(AuthError):
        validate_id(token, {'keys': [jwk]}, 'issued', 'wrong')
    with pytest.raises(AuthError):
        validate_id(token, {'keys': [jwk]}, 'issued', 'nonce', 'other')
    with pytest.raises(jwt.InvalidAudienceError):
        validate_id(token, {'keys': [jwk]}, 'wrong', 'nonce')


def test_dpapi_roundtrip(tmp_path):
    vault = Vault(tmp_path / 'secrets.dpapi')
    vault.set('test', 'sensitive-value')
    assert vault.get('test') == 'sensitive-value'
    assert b'sensitive-value' not in vault.path.read_bytes()
    vault.set('second', {'value': 42})
    assert vault.get('test') == 'sensitive-value'


def test_documents_and_image_validation():
    assert document_parts('Привет'.encode(), 'a.txt')[0]['text'].endswith('Привет')
    with pytest.raises(ValueError):
        document_parts(b'bad', 'a.pdf')
    with pytest.raises(ValueError):
        document_parts(b'bad', 'a.exe')
    with pytest.raises(Exception):
        image_part(b'not an image')


def test_download_buffer_is_bounded():
    buf = BoundedBuffer()
    buf.seek(MAX_BYTES - 1)
    with pytest.raises(ValueError):
        buf.write(b'xx')


@pytest.mark.asyncio
async def test_oauth_loopback_registration_pkce_and_scopes(store, tmp_path, monkeypatch):
    import httpx
    import bridge.auth as module
    from urllib.parse import urlsplit, parse_qs
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk['kid'] = 'test'
    captured = {}
    class MemoryVault:
        def __init__(self): self.data = {}
        def get(self, k, default=None): return self.data.get(k, default)
        def set(self, k, v): self.data[k] = v
    vault = MemoryVault()
    async def return_callback(url):
        params = parse_qs(urlsplit(url).query)
        captured.update({k: v[0] for k, v in params.items()})
        redirect = urlsplit(captured['redirect_uri'])
        reader, writer = await asyncio.open_connection(redirect.hostname, redirect.port)
        writer.write(f'GET {redirect.path}?state={captured["state"]}&code=test-code&client_id=issued HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n'.encode())
        await writer.drain()
        await reader.read()
        writer.close()
    monkeypatch.setattr(module.webbrowser, 'open', lambda url: asyncio.create_task(return_callback(url)))
    real_client = httpx.AsyncClient
    def handler(request):
        if request.url.path.endswith('openid-configuration'):
            return httpx.Response(200, json={'jwks_uri': AUTH + '/jwks'})
        if request.url.path.endswith('/jwks'):
            return httpx.Response(200, json={'keys': [jwk]})
        form = parse_qs(request.content.decode())
        assert form['client_id'] == ['issued']
        assert form['redirect_uri'] == [captured['redirect_uri']]
        import hashlib, base64
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form['code_verifier'][0].encode()).digest()).decode().rstrip('=')
        assert challenge == captured['code_challenge']
        token = jwt.encode(dict(iss=AUTH, aud='issued', sub='person', nonce=captured['nonce'],
            iat=time.time(), exp=time.time()+3600), key, algorithm='RS256', headers={'kid': 'test'})
        return httpx.Response(200, json=dict(id_token=token, access_token='access', refresh_token='refresh',
            expires_in=3600, scope=module.SCOPES))
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    auth = module.Auth(store, vault)
    pid = await auth.sign_in()
    assert captured['client_id'] == 'dynamic_agent_client'
    assert captured['agent_name_hint'] == 'ChatGPT Telegram Bridge'
    assert auth.active() == pid
    assert await auth.token() == 'access'
    assert auth.profiles()[0]['subject'] == 'person'


class FakeAuth:
    def active(self):
        return 'account'

    async def token(self):
        return 'fake-token'


@pytest.mark.asyncio
async def test_routing_reply_forward_and_numeric(store):
    store.set('user_id', 7)
    store.set('model', 'server-model')
    inference = AsyncMock()
    inference.models.return_value = [{'slug': 'server-model', 'supported_reasoning_levels': [{'effort': 'low'}]}]
    async def generate(*args):
        yield 'answer'
    inference.generate = generate
    bot = BridgeBot(store, None, FakeAuth(), inference)
    bot.send = AsyncMock()
    def msg(text, mid, **kw):
        return dict({'from': {'id': 7}, 'chat': {'id': 7, 'type': 'private'}, 'message_id': mid, 'text': text}, **kw)
    await bot.handle([msg('/0 first', 1)])
    a = store.current(7, 'account')
    store.link(7, 101, a)
    await bot.handle([msg('/0 second', 2)])
    b = store.current(7, 'account')
    assert a != b
    await bot.handle([msg('reply', 3, reply_to_message={'message_id': 101})])
    assert store.history(a)[-2]['content'][0]['text'] == 'reply'
    assert store.current(7, 'account') == b
    await bot.handle([msg('forward', 4, forward_origin={'type': 'hidden_user'})])
    c = store.current(7, 'account')
    assert c == b
    await bot.handle([msg(f'/{a} again', 5)])
    assert store.current(7, 'account') == a


@pytest.mark.asyncio
async def test_stream_success_failure_and_payload(monkeypatch):
    import httpx
    real_client = httpx.AsyncClient
    requests = []
    ending = {'type': 'response.completed'}
    def handler(request):
        requests.append(json.loads(request.content))
        body = 'data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': 'hello'}) + '\n\n'
        body += 'data: ' + json.dumps(ending) + '\n\n'
        return httpx.Response(200, text=body)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    inference = Inference(FakeAuth())
    assert ''.join([s async for s in inference.generate('catalog-model', [])]) == 'hello'
    assert requests[0]['store'] is False and requests[0]['stream'] is True
    assert 'max_output_tokens' not in requests[0]
    ending.clear()
    ending.update({'type': 'response.failed', 'response': {'error': {'code': 'subscription_sharing_usage_limit_exceeded'}}})
    with pytest.raises(InferenceError, match='лимит'):
        _ = [s async for s in inference.generate('catalog-model', [])]


@pytest.mark.asyncio
async def test_unterminated_stream_rejected(monkeypatch):
    import httpx
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"partial"}\n\n'))))
    with pytest.raises(InferenceError, match='прерван'):
        _ = [s async for s in Inference(FakeAuth()).generate('catalog-model', [])]


@pytest.mark.asyncio
async def test_refresh_serialized_and_rotation_saved(store, monkeypatch):
    import httpx
    from bridge.auth import Auth
    class MemoryVault:
        record = dict(access_token='old', refresh_token='old-refresh', client_id='issued',
                      expires_at=0, scopes=['chatgpt.tokens.use.direct'])
        def get(self, key, default=None): return dict(self.record) if key.startswith('account:') else default
        def set(self, key, value): self.record = value
    vault = MemoryVault()
    store.set('account', 'account')
    count = 0
    def handler(request):
        nonlocal count
        count += 1
        assert b'client_id=issued' in request.content
        assert b'old-refresh' in request.content
        return httpx.Response(200, json=dict(access_token='new', refresh_token='rotated', expires_in=3600))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    auth = Auth(store, vault)
    assert await asyncio.gather(auth.token(), auth.token()) == ['new', 'new']
    assert count == 1 and vault.record['refresh_token'] == 'rotated'


@pytest.mark.asyncio
async def test_worker_batches_album_and_cancel_state(store):
    bot = BridgeBot(store, None, FakeAuth(), None)
    for uid in (1, 2):
        store.enqueue(uid, {'chat': {'id': 7}, 'message_id': uid, 'media_group_id': 'album'})
    handled = []
    ready = asyncio.Event()
    async def handle(messages):
        handled.extend(messages)
        ready.set()
    bot.handle = handle
    worker = asyncio.create_task(bot.worker())
    await asyncio.wait_for(ready.wait(), 4)
    await asyncio.sleep(.05)
    assert len(handled) == 2
    assert all(r['status'] == 'done' for r in store.rows('SELECT status FROM inbox'))
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    store.enqueue(3, {'chat': {'id': 7}, 'message_id': 3})
    started = asyncio.Event()
    async def blocked(messages):
        started.set()
        await asyncio.Event().wait()
    bot.handle = blocked
    worker = asyncio.create_task(bot.worker())
    await asyncio.wait_for(started.wait(), 2)
    bot.active_task.cancel()
    await asyncio.sleep(.05)
    assert store.rows('SELECT status FROM inbox WHERE id=3')[0]['status'] == 'cancelled'
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_wait_caption_combines_and_isolates(store):
    store.set('user_id', 7)
    store.set('model', 'server-model')
    store.set('wait_caption', True)
    captured = []
    class FakeInference:
        async def models(self, **kwargs):
            return [{'slug': 'server-model', 'supported_reasoning_levels': [{'effort': 'low'}]}]
        async def generate(self, model, history, *args):
            captured.extend(history)
            yield 'answer'
    bot = BridgeBot(store, None, FakeAuth(), FakeInference())
    bot.send = AsyncMock()
    bot.media.parts = AsyncMock(return_value=[{'type': 'input_image', 'image_url': 'data:image/jpeg;base64,AA=='}])
    base = {'from': {'id': 7}, 'chat': {'id': 7, 'type': 'private'}, 'message_id': 1, 'photo': [{}]}
    await bot.handle([base])
    assert not captured
    bot.media.parts = AsyncMock(return_value=[])
    await bot.handle([dict(base, message_id=2, photo=[], text='Что на фото?')])
    assert captured[-1]['content'][0]['text'] == 'Что на фото?'
    assert captured[-1]['content'][1]['type'] == 'input_image'
    assert store.get('pending_media:7:account') is None


def test_group_all_is_scoped_to_one_group():
    msg = {'from': {'id': 8}, 'chat': {'id': -10, 'type': 'supergroup'}}
    assert authorized(msg, 7, -10, True)
    assert not authorized(msg, 7, -10, False)
    assert not authorized(msg, 7, -11, True)
    assert not authorized(dict(msg, chat={'id': 8, 'type': 'private'}), 7, -10, True)
    assert not authorized(dict(msg, sender_chat={'id': -10}), 7, -10, True)
    assert not authorized(dict(msg, **{'from': {'id': 8, 'is_bot': True}}), 7, -10, True)


def test_named_dialog_lookup_and_command_parser(store):
    from bridge.commands import parse_command
    did = store.create(7, 'account', 'Мой проект')
    assert store.find_title('  МОЙ   проект ', 7, 'account') == did
    with pytest.raises(ValueError):
        store.find_title('Мой проект', -10, 'account')
    with pytest.raises(ValueError):
        store.find_title('Мой проект', 7, 'other')
    store.create(7, 'account', 'Мой проект')
    with pytest.raises(ValueError, match='одинаковые'):
        store.find_title('Мой проект', 7, 'account')
    assert parse_command('/Мой проект') == ('title', ('Мой проект', ''))
    assert parse_command('/Мой проект | вопрос') == ('title', ('Мой проект', 'вопрос'))
    assert parse_command('/0 вопрос') == ('0', 'вопрос')
    assert parse_command('/t low') == ('t', 'low')
    assert parse_command('обычный текст') is None


@pytest.mark.asyncio
async def test_named_routing_ordinary_continuation_and_low_default(store):
    store.set('user_id', 7)
    store.set('model', 'server-model')
    captured = []
    class Provider:
        async def models(self, **kwargs):
            return [{'slug': 'server-model', 'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'high'}]}]
        async def generate(self, model, history, watch, effort, web):
            captured.append((history, effort))
            yield 'ok'
    bot = BridgeBot(store, None, FakeAuth(), Provider())
    bot.send = AsyncMock()
    def msg(text):
        return {'from': {'id': 7}, 'chat': {'id': 7, 'type': 'private'}, 'message_id': 1, 'text': text}
    await bot.handle([msg('/0')])
    a = store.current(7, 'account')
    await bot.handle([msg('/n Проект')])
    await bot.handle([msg('вопрос')])
    assert store.dialog(a)['title'] == 'Проект'
    assert captured[-1][1] == 'low'
    await bot.handle([msg('/0 второй')])
    assert store.current(7, 'account') != a
    await bot.handle([msg('/Проект')])
    assert store.current(7, 'account') == a
    await bot.handle([msg('продолжение')])
    assert len(store.history(a)) == 4
    await bot.handle([msg('/t high')])
    await bot.handle([msg('сложный вопрос')])
    assert captured[-1][1] == 'high'


def test_effort_catalog_shapes_and_fallback():
    from bridge.commands import reasoning_levels, resolve_effort
    model = {'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'high'}]}
    assert reasoning_levels(model) == ['low', 'high']
    assert resolve_effort(model) == 'low'
    assert resolve_effort(model, 'nonexistent') == ''
    assert resolve_effort({}) == ''


@pytest.mark.asyncio
async def test_global_instructions_in_every_request_without_merging_history(store, monkeypatch):
    import httpx
    from bridge.prompts import DEFAULT_PROMPT
    store.set('global_prompt', DEFAULT_PROMPT + '\nОбщий тестовый стиль.')
    requests = []
    real_client = httpx.AsyncClient
    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"ok"}\n\ndata: {"type":"response.completed"}\n\n')
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(transport=httpx.MockTransport(handler)))
    provider = Inference(FakeAuth(), store)
    for text in ('Диалог А', 'Диалог Б'):
        _ = [part async for part in provider.generate('catalog-model', [{'role': 'user', 'content': text}])]
    for request in requests:
        assert 'Общий тестовый стиль' in request['instructions']
        assert '/0' in request['instructions'] and '/t low' in request['instructions']
        assert 'подробно' in request['instructions']
        assert not any(tool['type'] == 'image_generation' for tool in request.get('tools', []))
    assert requests[0]['input'] == [{'role': 'user', 'content': 'Диалог А'}]
    assert requests[1]['input'] == [{'role': 'user', 'content': 'Диалог Б'}]


@pytest.mark.asyncio
async def test_web_tool_and_clickable_citations(monkeypatch):
    import httpx
    real_client = httpx.AsyncClient
    captured = []
    def handler(request):
        captured.append(json.loads(request.content))
        result = {'type': 'response.completed', 'response': {'output': [
            {'type': 'web_search_call', 'status': 'completed'},
            {'type': 'message', 'content': [{'text': 'Fact [1]', 'annotations': [
                {'type': 'url_citation', 'url': 'https://example.org/', 'start_index': 5, 'end_index': 8}]}]}]}}
        return httpx.Response(200, text='data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': 'Fact [1]'}) + '\n\ndata: ' + json.dumps(result) + '\n\n')
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    provider = Inference(FakeAuth())
    answer = ''.join([s async for s in provider.generate('catalog-model', [], web=True)])
    assert captured[0]['tools'] == [{'type': 'web_search'}]
    assert provider.last_web_used
    assert answer == 'Fact  (https://example.org/)'
    assert '[1]' not in answer
