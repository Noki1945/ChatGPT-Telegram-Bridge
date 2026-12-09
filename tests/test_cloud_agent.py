import json
import httpx
import pytest
import asyncio
import time
from types import SimpleNamespace
from bridge.cloud_agent import CloudAgent


@pytest.mark.asyncio
async def test_large_photo_download_uses_claimed_job_proxy_only():
    import base64
    calls=[]
    def handler(request):
        calls.append(json.loads(request.content))
        assert request.url.path=='/desktop/media'
        return httpx.Response(200,content=b'image-bytes')
    spec={'model':'qwen3.5:9b','messages':[{'role':'user','content':[{'type':'text','text':'read'},{'type':'image_ref','file_id':'photo-file','mime':'image/jpeg'}]}]}
    async with httpx.AsyncClient(base_url='https://test.workers.dev',transport=httpx.MockTransport(handler)) as client:
        result=await CloudAgent.local_media(client,spec,42)
        assert calls==[{'id':42,'file_id':'photo-file'}]
        assert result['messages'][-1]['content'][-1]['image_url']['url']=='data:image/jpeg;base64,'+base64.b64encode(b'image-bytes').decode()
        assert spec['messages'][-1]['content'][-1]['type']=='image_ref'
        with pytest.raises(ValueError):await CloudAgent.local_media(client,{**spec,'model':'qwen3.5:9b-fast'},42)


@pytest.mark.asyncio
async def test_removed_web_jobs_do_not_start_a_browser_or_model():
    results=[]
    def handler(request):
        if request.url.path=='/desktop/claim':return httpx.Response(200,json={'kind':'deepseek_web','user_id':8})
        assert request.url.path=='/desktop/result'
        results.append(json.loads(request.content)['result']);return httpx.Response(200)
    agent=CloudAgent(SimpleNamespace(get=lambda key:True),lambda **kwargs:None)
    async with httpx.AsyncClient(base_url='https://test.workers.dev',transport=httpx.MockTransport(handler)) as client:
        await agent.execute(client,51)
    assert results==[{'error':True,'code':'provider_removed'}]


@pytest.mark.asyncio
async def test_api_key_executor_has_fixed_destination_and_no_web_claim():
    def handler(request):
        assert str(request.url)=='https://api.groq.com/openai/v1/chat/completions'
        assert request.headers['Authorization']=='Bearer private-test-key'
        return httpx.Response(200,json={'choices':[{'message':{'content':'API answer'}}],'usage':{'total_tokens':3}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result=await CloudAgent.generate({'kind':'api','provider':'groq','api_key':'private-test-key','body':{'model':'test','messages':[]}},client)
        assert result['text']=='API answer' and result['web_used'] is False
        with pytest.raises(ValueError,match='Unsupported API provider'):
            await CloudAgent.generate({'kind':'api','provider':'https://127.0.0.1','api_key':'private-test-key','body':{}},client)


@pytest.mark.asyncio
async def test_desktop_stream_without_repeated_final_text(monkeypatch):
    events = [{'type': 'response.output_text.delta', 'delta': 'works'},
              {'type': 'response.completed', 'response': {'output': [], 'usage': {'total_tokens': 8}}}]
    def handler(request):
        assert request.url == 'https://api.openai.com/v1/responses'
        assert request.headers['Authorization'] == 'Bearer temporary-test-token'
        return httpx.Response(200, text=''.join('data: ' + json.dumps(e) + '\n\n' for e in events))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    result = await CloudAgent.generate({'access': 'temporary-test-token', 'body': {'model': 'test'}})
    assert result['text'] == 'works' and result['usage'] == {'total_tokens': 8}
    assert 0 <= result['timing']['first_token_ms'] <= result['timing']['inference_ms']


@pytest.mark.asyncio
async def test_desktop_does_not_accept_unfinished_stream(monkeypatch):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"partial"}\n\n'))
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=transport, **kw))
    with pytest.raises(ValueError, match='Incomplete stream'):
        await CloudAgent.generate({'access': 'temporary-test-token', 'body': {}})


@pytest.mark.asyncio
async def test_job_arrives_without_waiting_for_next_heartbeat(monkeypatch):
    counts = {'heartbeat': 0, 'next': 0}
    received = asyncio.Event()
    class FakeClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, path, **kwargs):
            if path == '/desktop/heartbeat':
                counts['heartbeat'] += 1; data = {'cancelled': [], 'job': None}
            else:
                counts['next'] += 1
                await asyncio.sleep(.01)
                data = {'job': 41 if counts['next'] == 1 else None}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    vault = SimpleNamespace(get=lambda key: {'url': 'https://test.workers.dev', 'desktop_secret': 'test'})
    agent = CloudAgent(vault, lambda **kwargs: None)
    async def execute(client, job):
        assert job == 41; received.set()
    agent.execute = execute
    monkeypatch.setattr(httpx, 'AsyncClient', FakeClient)
    started = time.perf_counter(); task = asyncio.create_task(agent.run())
    try:
        await asyncio.wait_for(received.wait(), 1)
        assert counts['heartbeat'] == 1
        assert time.perf_counter() - started < 1
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
