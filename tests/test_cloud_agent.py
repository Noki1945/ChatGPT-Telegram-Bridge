import json
import httpx
import pytest
import asyncio
import time
from types import SimpleNamespace
from bridge.cloud_agent import CloudAgent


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
