import asyncio
import importlib.util
from pathlib import Path
import pytest

from bridge.web_browser.policy import BrowserError,local_origin,require_remote_permission
from bridge.web_browser.storage import BrowserStore
from bridge.web_browser.deepseek import DeepSeekStore,official_chat


def test_live_web_store_isolates_users_connections_and_prevents_replay(tmp_path):
    path=tmp_path/'web.db';store=DeepSeekStore(path)
    url='https://chat.deepseek.com/a/chat/s/test-123'
    store.bind('connection-a',7,'1',url)
    assert store.url('connection-a',7,'1')==url
    assert store.url('connection-a',8,'1') is None
    assert store.url('connection-b',7,'1') is None
    for bad in ('https://evil.test/a/chat/s/id','https://chat.deepseek.com.evil.test/a/chat/s/id','https://chat.deepseek.com/a/chat/s/id?x=1'):
        with pytest.raises(BrowserError):official_chat(bad)
    store.begin('job');store.close();store=DeepSeekStore(path)
    assert store.db.execute('SELECT state FROM operations').fetchone()[0]=='uncertain'
    with pytest.raises(BrowserError):store.begin('job')
    store.close()


def test_remote_gate_and_navigation_are_closed():
    with pytest.raises(BrowserError,match='автоматизация'): require_remote_permission('deepseek')
    for url in ('https://chat.deepseek.com','http://localhost:1234','http://127.0.0.1:1@evil.test:1234','http://127.0.0.1:1234?target=remote'):
        with pytest.raises(BrowserError): local_origin(url)
    assert local_origin('http://127.0.0.1:1234')=='http://127.0.0.1:1234'
    require_remote_permission('deepseek',{'source':'owner_reported_service_permission','scope':['send_messages','read_answers']})
    with pytest.raises(BrowserError): require_remote_permission('deepseek',{'source':'owner_reported_service_permission','scope':['read_answers']})


def test_local_chat_ownership_and_uncertain_work_after_restart(tmp_path):
    path=tmp_path/'browser.db';store=BrowserStore(path)
    assert store.new_chat('account-a',1)==1
    assert store.new_chat('account-a',1)==2
    assert store.new_chat('account-a',2)==1
    with pytest.raises(BrowserError): store.chat('account-a',2,2)
    with pytest.raises(BrowserError): store.chat('account-b',1,1)
    store.enqueue('job','account-a',1,1,'hello');store.state('job','running');store.close()
    store=BrowserStore(path)
    assert store.job('job')['state']=='uncertain'
    assert len(store.chats('account-a',1))==2
    store.close()


@pytest.mark.asyncio
async def test_real_embedded_browser_local_streams_and_profile():
    if not importlib.util.find_spec('playwright'): pytest.skip('Optional Playwright not installed')
    from bridge.web_browser.prototype import self_test
    result=await self_test()
    assert result['ok'] and result['users']==5 and result['max_pages']<=2
    assert result['deepseek_automation_enabled'] is False


@pytest.mark.asyncio
async def test_browser_faults_are_not_replayed_and_next_job_can_run(tmp_path):
    from bridge.web_browser.engine import LocalBrowser,FixtureQueue
    from bridge.web_browser.prototype import fixture
    store=BrowserStore(tmp_path/'browser.db');store.new_chat('test',1)
    try:
        async with fixture() as origin,LocalBrowser(origin,tmp_path/'profile') as browser:
            queue=FixtureQueue(browser,store)
            for state in ('manual_login','captcha','rate_limited','offline'):
                with pytest.raises(BrowserError) as error:
                    await queue.generate(state,'test',1,1,'fixture:'+state)
                assert error.value.code==state
                assert store.job(state)['state']=='uncertain'
                assert queue.waiting==browser.pages==0
            with pytest.raises(TimeoutError):
                await queue.generate('timeout','test',1,1,'fixture:stall',timeout=.4)
            assert store.job('timeout')['state']=='uncertain'
            result=await queue.generate('next','test',1,1,'after failures')
            assert 'after failures' in result['text'] and not queue.dialog_locks
    finally:store.close()
