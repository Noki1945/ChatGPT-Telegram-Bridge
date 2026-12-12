import asyncio,copy,hashlib,io,json,zipfile
from types import SimpleNamespace
from email.parser import BytesParser
from email.policy import default
import httpx,pytest
from PySide6.QtWidgets import QApplication
from bridge.setup_service import SetupService,SetupError,safe_zip_members
from bridge.cloud_provision import CloudProvision

@pytest.mark.asyncio
async def test_openrouter_public_catalog_does_not_validate_an_invalid_key(tmp_path):
    setup=SetupService(runtime(tmp_path));paths=[]
    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(401,json={'error':'invalid'}) if request.url.path.endswith('/key') else httpx.Response(200,json={'data':[{'id':'public-model'}]})
    setup.client=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw)
    with pytest.raises(SetupError):await setup.catalog('openrouter','invalid-test-key')
    assert paths==['/api/v1/key']


@pytest.mark.asyncio
async def test_starting_executor_does_not_close_engine_started_by_wizard(tmp_path):
    from bridge.local_ai import LocalAIService
    service=LocalAIService(tmp_path);owned=object();service.process=owned;service.ready=True
    await service.run()
    assert service.process is owned and service.ready

class Store:
    def __init__(self):self.values={'user_id':7,'group_id':-10}
    def get(self,key,default=None):return copy.deepcopy(self.values.get(key,default))
    def set(self,key,value):self.values[key]=copy.deepcopy(value)

def runtime(tmp_path):
    return SimpleNamespace(store=Store(),vault=Store(),bot=SimpleNamespace(running=False),auth=SimpleNamespace(active=lambda:''),local_ai=SimpleNamespace(root=tmp_path,ready=False))

@pytest.mark.asyncio
async def test_bot_owner_requires_private_challenge_and_never_changes_webhook(tmp_path):
    rt=runtime(tmp_path);setup=SetupService(rt);calls=[]
    token='123456789:'+('A'*30)
    def handler(request):
        method=request.url.path.rsplit('/',1)[1];calls.append(method)
        if method=='getWebhookInfo':return httpx.Response(200,json={'ok':True,'result':{}})
        if method=='getUpdates':return httpx.Response(200,json={'ok':True,'result':[
            {'message':{'from':{'id':99},'chat':{'type':'private','id':99},'text':'/start wrong'}},
            {'message':{'from':{'id':7},'chat':{'type':'supergroup','id':-10},'text':'/start@example_test_bot '+setup.challenge}},
            {'message':{'from':{'id':7},'chat':{'type':'private','id':7},'text':'/start '+setup.challenge}}]})
        return httpx.Response(200,json={'ok':True,'result':{'username':'example_test_bot'}})
    setup.client=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw)
    assert await setup.detect_owner(token)==7
    await setup.save_bot(token,7,-10)
    assert rt.vault.get('telegram')==token and rt.store.get('group_id')==-10
    assert calls==['getWebhookInfo','getUpdates','getMe']
    assert await setup.detect_group(token,7)==-10
    assert '?startgroup='+setup.challenge in await setup.bot_link(token,group=True)

@pytest.mark.asyncio
async def test_engine_download_resumes_verifies_and_extracts_without_execution(tmp_path):
    rt=runtime(tmp_path);setup=SetupService(rt)
    binary=io.BytesIO()
    with zipfile.ZipFile(binary,'w') as archive:archive.writestr('ollama.exe',b'MZ-test-fixture')
    raw=binary.getvalue();digest=hashlib.sha256(raw).hexdigest();(tmp_path/'ollama-download.zip.part').write_bytes(raw[:12])
    def handler(request):
        if request.url.host=='api.github.com':return httpx.Response(200,json={'assets':[{'name':'ollama-windows-amd64.zip','size':len(raw),'digest':'sha256:'+digest,'browser_download_url':'https://github.com/ollama/ollama/releases/download/v0.40.21/ollama-windows-amd64.zip'}]})
        assert request.headers['Range']=='bytes=12-'
        return httpx.Response(206,headers={'Content-Range':f'bytes 12-{len(raw)-1}/{len(raw)}'},content=raw[12:])
    setup.client=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw)
    await setup.install_engine()
    assert (tmp_path/'ollama/ollama.exe').read_bytes()==b'MZ-test-fixture'
    assert not (tmp_path/'ollama-download.zip.part').exists() and not rt.local_ai.ready

def test_engine_zip_rejects_escape_and_windows_drive(tmp_path):
    for name in ('../bad.exe','C:/bad.exe','..\\bad.exe'):
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w') as archive:archive.writestr(name,b'x')
        with zipfile.ZipFile(data) as archive,pytest.raises(SetupError):safe_zip_members(archive,tmp_path)

@pytest.mark.asyncio
async def test_cloud_provision_resumes_after_failure_without_cloning_or_overwriting(tmp_path,monkeypatch):
    rt=runtime(tmp_path);rt.vault.set('telegram','123456789:'+('A'*30));rt.vault.set('setup:provider',{'provider':'workers_ai','model':'free-model','key':'','password':''})
    setup=SetupService(rt);payload=tmp_path/'payload';payload.mkdir();(payload/'worker.mjs').write_text('export default {}');(payload/'schema.sql').write_text('CREATE TABLE test(id INTEGER);')
    monkeypatch.setattr('bridge.cloud_provision.cloud_payload',lambda:payload)
    creates=[];bindings=[];fail=True;configured=False
    def ok(value):return httpx.Response(200,json={'success':True,'result':value})
    def handler(request):
        nonlocal bindings,fail,configured
        path=request.url.path
        if request.url.host=='api.cloudflare.com':
            assert request.headers['Authorization']=='Bearer test-cf-token'
            if path.endswith('/workers/subdomain'):return ok({'subdomain':'testing'})
            if path.endswith('/settings'):return ok({'bindings':bindings}) if bindings else httpx.Response(404,json={'success':False})
            if path.endswith('/d1/database'):
                if request.method=='GET':return ok([])
                creates.append('db');return ok({'uuid':'db-uuid'})
            if path.endswith('/query'):return ok([{'success':True}])
            if path.endswith('/queues'):
                if request.method=='GET':return ok([])
                name=json.loads(request.content)['queue_name'];creates.append(name);return ok({'queue_id':name+'-id'})
            if path.endswith('/consumers'):
                if request.method=='GET':return ok([])
                if fail:fail=False;return httpx.Response(503,json={'success':False,'errors':[{'code':1000}]})
                return ok({'consumer_id':'consumer'})
            if '/workers/scripts/' in path and request.method=='PUT' and not path.endswith('/schedules'):
                message=BytesParser(policy=default).parsebytes(('Content-Type: '+request.headers['Content-Type']+'\r\n\r\n').encode()+request.content)
                parts={part.get_param('name',header='content-disposition'):part.get_payload(decode=True) for part in message.iter_parts()}
                metadata=json.loads(parts['metadata']);bindings=metadata['bindings'];assert b'export default' in parts['worker.mjs'];return ok({})
            if path.endswith(('/schedules','/subdomain')):return ok({})
            raise AssertionError(path)
        assert request.headers.get('Authorization')!='Bearer test-cf-token'
        if request.url.host=='api.telegram.org':
            data=json.loads(request.content);assert data['drop_pending_updates'] is False;return httpx.Response(200,json={'ok':True,'result':True})
        if path=='/admin/status':return httpx.Response(200,json={'cloud_ready':configured})
        if path=='/admin/bootstrap':
            data=json.loads(request.content);assert data['credentials'] is None and data['config']['provider_only'];configured=True
        return httpx.Response(200,json={'ok':True})
    setup.client=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(handler),**kw)
    provision=CloudProvision(setup)
    with pytest.raises(SetupError):await provision.deploy('a'*32,'test-cf-token','test-bridge')
    assert rt.vault.get('cloud:connection') is None
    await provision.deploy('a'*32,'test-cf-token','test-bridge')
    assert creates==['db','test-bridge-jobs','test-bridge-diary']
    assert rt.vault.get('cloud:connection')['url']=='https://test-bridge.testing.workers.dev'

def test_setup_wizard_renders_all_steps_without_exposing_secrets(tmp_path):
    from bridge.setup_wizard import SetupWizard
    app=QApplication.instance() or QApplication([])
    rt=runtime(tmp_path);rt.vault.set('telegram','stored-private-value')
    widget=SetupWizard(rt)
    assert widget.pages.count()==5 and widget.token.text()=='' and widget.api_key.text()=='' and widget.cf_token.text()==''
    assert widget.token.echoMode()==widget.token.EchoMode.Password
    widget.close()
