import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
import pytest
from bridge.policy import COMMON_POLICY,needs_search
from bridge.prompts import instructions
from bridge.local_inference import LocalInference,FAST_TEXT

def test_common_policy_and_search_preserve_short_answers_and_real_verification():
    assert COMMON_POLICY in instructions('OWNER_RULE_TEST')
    assert 'OWNER_RULE_TEST' in instructions('OWNER_RULE_TEST')
    for text in ['Проверь достоверность этой информации','Сколько стоит сейчас видеокарта?','Расписание поездов на завтра','Какая последняя версия Python?']:
        assert needs_search(text)
    assert not needs_search('Сколько будет 2+2?')

@pytest.mark.asyncio
async def test_local_policy_keeps_custom_rules_and_school_context(monkeypatch):
    real=httpx.AsyncClient
    def handle(request):
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        body=json.loads(request.content);system=body['messages'][0]['content']
        assert COMMON_POLICY in system and 'OWNER_RULE_TEST' in system and '10-го класса' in system
        return httpx.Response(200,text=json.dumps({'message':{'content':'4'},'done':True,'done_reason':'stop'}))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handle),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    await runner.generate({'model':FAST_TEXT,'messages':[{'role':'system','content':COMMON_POLICY+'\nOWNER_RULE_TEST'},{'role':'user','content':'2+2?'}]})

@pytest.mark.asyncio
async def test_grade_brief_uses_only_local_model_and_rejects_changed_facts(tmp_path,monkeypatch):
    from bridge.grades import service
    monkeypatch.setattr(service,'data_dir',lambda:tmp_path)
    vault=SimpleNamespace(get=lambda key,default=None:{'ai_brief':True} if key=='grade:settings' else default)
    monitor=service.GradeMonitor(vault,7)
    local=SimpleNamespace(service=SimpleNamespace(ready=True),lock=asyncio.Lock(),generate=AsyncMock(return_value={'text':'Физика: 5'}))
    monitor.local_inference=local
    text='Физика: 4'
    assert await monitor.summarize({},[],text)==text
    assert local.generate.call_args.args[0]['model']==FAST_TEXT
    assert local.generate.call_args.args[0]['search_required'] is False
    local.generate.return_value={'text':text};assert await monitor.summarize({},[],text)==text
    local.service.ready=False;local.generate.reset_mock();assert await monitor.summarize({},[],text)==text;local.generate.assert_not_called()
    monitor.store.close()
