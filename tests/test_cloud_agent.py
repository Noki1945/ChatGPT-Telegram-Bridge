import json
import httpx
import pytest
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
    assert result == {'text': 'works', 'usage': {'total_tokens': 8}}


@pytest.mark.asyncio
async def test_desktop_does_not_accept_unfinished_stream(monkeypatch):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"partial"}\n\n'))
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=transport, **kw))
    with pytest.raises(ValueError, match='Incomplete stream'):
        await CloudAgent.generate({'access': 'temporary-test-token', 'body': {}})
