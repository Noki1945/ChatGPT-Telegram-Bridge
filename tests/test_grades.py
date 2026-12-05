import copy
import json
import time
from datetime import date
from unittest.mock import AsyncMock
import httpx
import pytest
from bridge.grades.core import stats, changes, report, model_payload, verified_summary
from bridge.grades.storage import GradeStore
from bridge.grades.client import SchoolClient, ManualLogin, GradeError, IncompleteReport
from bridge.grades.reports import period_counts, period_averages, reconcile
from bridge.grades.service import select_model


class Vault:
    def __init__(self, data=None): self.data = data or {}
    def get(self, k, default=None): return copy.deepcopy(self.data.get(k, default))
    def set(self, k, v): self.data[k] = copy.deepcopy(v)


def test_shared_settings_sync_preserves_local_secrets_and_browser_preferences():
    from bridge.grades.status import sync_settings
    v=Vault({'grade:settings':{'browser_fallback':True,'interval':900,'five_weight':'1'},'grade:credentials':{'password':'private-test-password'}})
    result=sync_settings(v,{'interval':1800,'five_weight':'10','mode':'cloud','enabled':False,'ai_brief':True,'config_revision':5,'password':'untrusted'})
    assert result['interval']==1800 and result['mode']=='cloud' and result['enabled'] is False
    assert result['browser_fallback'] is True and result['config_revision']==5
    assert 'password' not in result and v.get('grade:credentials')['password']=='private-test-password'


def test_status_distinguishes_stale_delayed_running_and_report_pause():
    from bridge.grades.status import status_text
    state={'enabled':True,'checked':100,'last_attempt':200,'next_check':1000,'interval':900,'active_executor':'cloud'}
    text=status_text(state,now=36000)
    assert 'Данные устарели' in text and 'задерживается' in text and 'облако' in text and 'МСК' in text
    state.update(checked=35990,checking=True,reports_after=37000)
    text=status_text(state,now=36000)
    assert 'устарели' not in text and 'выполняется' in text and 'ограничил' in text


def snapshot(values=(4, 4), weights=('1', '1')):
    return {'period': '2026-09-01/2027-01-10', 'complete': True, 'warnings': [], 'subjects': [{
        'name': 'Математика', 'official_weighted': '4', 'finals': [], 'marks': [
            {'key': 'm:'+str(i), 'id': i, 'assignment_id': i+100, 'value': str(v), 'weight': w,
             'lesson_date': '2026-12-01', 'set_date': None, 'type': 'Работа'} for i, (v, w) in enumerate(zip(values, weights), 1)]}]}


@pytest.mark.parametrize('values,weights,future,needed', [((4,4),('1','1'),'1',2), ((4,5),('1','1'),'1',0),
    ((3,5),('1.3','1'),'1',3), ((4,),('1.3',),'1.3',1), ((5,),('1',),'1',0)])
def test_exact_weighted_projection(values, weights, future, needed):
    assert stats(snapshot(values,weights)['subjects'][0], future)['needed'] == needed


def test_unknown_weights_are_not_assumed_and_discrepancies_are_reported():
    s = snapshot((3,5), (None,'1'))
    assert stats(s['subjects'][0])['needed'] is None
    assert stats(s['subjects'][0])['weighted'] is None
    s['subjects'][0]['marks'][0]['weight'] = '2'
    assert stats(s['subjects'][0])['discrepancy']
    assert 'расхождение' in report(s)


def test_diff_new_corrected_deleted_weight_and_dates_only():
    old = snapshot(); new = copy.deepcopy(old)
    new['subjects'][0]['marks'][0]['set_date'] = '2026-12-02'
    assert changes(old,new) == []
    new['subjects'][0]['marks'][0]['id'] = None
    assert changes(old,new) == []
    new['subjects'][0]['marks'][0]['weight'] = '1.3'
    assert changes(old,new)[0]['kind'] == 'corrected'
    new['subjects'][0]['marks'].pop()
    assert any(d['kind']=='deleted' for d in changes(old,new))
    assert changes(None,new)[0]['kind'] == 'baseline'


def test_strict_threshold_and_anonymized_input():
    s = snapshot((4,5),('1','1')); assert 'Математика' not in report(s)
    payload = json.dumps(model_payload(s,changes(None,s),report(s)),ensure_ascii=False)
    assert 'assignment_id' not in payload and 'lesson_date' not in payload and 'm:1' not in payload
    assert verified_summary('Подменённый ответ 999', 'Оценка 4') == 'Оценка 4'
    assert select_model([{'slug':'gpt-6-luna','supported_reasoning_levels':['none']}]) == 'gpt-6-luna'
    assert select_model([{'slug':'gpt-6-sol','supported_reasoning_levels':['high']}]) is None


def test_compact_summary_subscript_coefficients_and_numbered_commands():
    from bridge.commands import parse_command
    old = snapshot((4,4), ('10','10')); new = copy.deepcopy(old)
    new['subjects'][0]['marks'].append(dict(new['subjects'][0]['marks'][0], key='a:103', assignment_id=103, id=3, value='5'))
    text = report(new, changes(old,new))
    assert '+5₁₀' in text and '1 × 5₁₀' in text
    assert '4₁₀ 4₁₀' not in text
    assert '4₁₀ 4₁₀' in report(old, all_subjects=True)
    assert parse_command('/g1') == ('g1','')
    assert parse_command('/1') == ('1','')
    assert stats(old['subjects'][0])['needed'] == 2


def test_storage_restart_outbox_fencing_and_no_changes(tmp_path):
    path = tmp_path/'grades.db'; a = GradeStore(path); b = GradeStore(path)
    token = a.claim(); assert token and b.claim(True) is None
    a.commit(token,snapshot()); assert len(a.history())==1 and a.pending()
    first = a.pending()[0]; a.delivery(first['id'],'sent',123)
    a.close(); a=GradeStore(path)
    token=a.claim(True); result=a.commit(token,snapshot())
    assert result['changed'] is False and len(a.history())==1 and not a.pending()
    token=a.claim(True)
    with b.lock,b.db: b.db.execute('UPDATE grade_lease SET expires=0')
    fresh=b.claim(True)
    with pytest.raises(ValueError,match='Lease lost'):a.commit(token,snapshot((5,5)))
    b.fail(fresh,'incomplete_report')
    assert b.status()['snapshot']==snapshot()
    a.close();b.close()


def test_interrupted_delivery_is_not_blindly_duplicated(tmp_path):
    s=GradeStore(tmp_path/'grades.db');s.commit(s.claim(),snapshot());key=s.pending()[0]['id'];s.delivery(key,'sending');s.close()
    s=GradeStore(tmp_path/'grades.db');assert not s.pending();assert s.status()['pending']==1;s.close()


def test_incomplete_report_is_not_a_deletion():
    html='<tr><th>Предмет</th><th>Средн. оценка</th></tr><tr><td>Математика/10А</td><td>4 5</td><td>4,5</td><td></td></tr>'
    assert period_averages(html,['Математика'])=={'Математика':'4.5'}
    assert period_counts(html,['Математика'])['Математика']=={'4':1,'5':1}
    with pytest.raises(IncompleteReport):reconcile(snapshot()['subjects'][0]['marks'],[])


@pytest.mark.asyncio
async def test_session_reused_and_server_failure_does_not_trigger_login():
    v=Vault({'grade:session':{'at':'saved'},'grade:credentials':{'login':'test','password':'test'}})
    calls=[]
    def handle(request):
        calls.append(request.url.path)
        if request.url.path.endswith('init'):return httpx.Response(200,json={'students':[{'studentId':17}]})
        return httpx.Response(200,json={'id':2})
    async with SchoolClient(v,{'school':1},httpx.MockTransport(handle)) as c:await c.authorize()
    assert not any(p.endswith('/login') for p in calls)
    async with SchoolClient(v,{'school':1},httpx.MockTransport(lambda r:httpx.Response(503))) as c:
        with pytest.raises(GradeError):await c.authorize()
    assert v.get('grade:session')['at']=='saved'


@pytest.mark.asyncio
async def test_expired_session_one_login_bad_password_pauses():
    v=Vault({'grade:session':{'at':'expired'},'grade:credentials':{'login':'test','password':'test'}});logins=[]
    def handle(r):
        path=r.url.path
        if path.endswith('/init'):return httpx.Response(401)
        if path.endswith('logindata'):return httpx.Response(200,json={})
        if path.endswith('getdata'):return httpx.Response(200,json={'salt':'salt','lt':'v','ver':'v'})
        if path.endswith('/login'):logins.append(1);return httpx.Response(409,json={'message':'CAPTCHA or invalid password'})
        raise AssertionError(path)
    async with SchoolClient(v,{'school':1},httpx.MockTransport(handle)) as c:
        with pytest.raises(ManualLogin):await c.authorize()
        with pytest.raises(ManualLogin):await c.authorize()
    assert len(logins)==1 and v.get('grade:blocked') is True


@pytest.mark.asyncio
async def test_unchanged_monitor_does_not_call_openai(tmp_path,monkeypatch):
    from bridge.grades import service
    monkeypatch.setattr(service,'data_dir',lambda:tmp_path)
    v=Vault({'grade:settings':{'enabled':True,'school':1}})
    monitor=service.GradeMonitor(v,7);monitor.store.commit(monitor.store.claim(),snapshot())
    class Client:
        def __init__(self,*args):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def snapshot(self):return snapshot()
    monkeypatch.setattr(service,'SchoolClient',Client);monitor.summarize=AsyncMock()
    result=await monitor.check(True)
    assert not result['changed'];monitor.summarize.assert_not_called();monitor.store.close()
