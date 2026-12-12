import asyncio,json
from types import SimpleNamespace
import httpx
import pytest
from bridge.local_inference import LocalInference,LocalError,plain_math,context,image_messages,FAST_MODEL,FAST_TEXT,FAST_VISION,LOCAL_MODEL,STRONG_PHOTO,PHOTO_SOLVER
from bridge.local_ai import LocalAIService
from bridge.web_tools import WebTools,WebError,public_url


def test_qwen27_gpu_split_keeps_headroom_and_adapts_to_free_vram():
    from bridge.local_inference import qwen27_gpu_layers
    assert qwen27_gpu_layers(10000)==30
    assert qwen27_gpu_layers(8500)==24
    assert qwen27_gpu_layers(12000)==32
    assert qwen27_gpu_layers(0)==12


def test_photos_are_validated_resized_and_only_current_turn_is_sent():
    import base64,io
    from PIL import Image
    data=io.BytesIO();Image.new('RGB',(2000,1000),'white').save(data,format='PNG')
    part={'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(data.getvalue()).decode()}}
    old={'role':'user','content':[part,{'type':'text','text':'old photo'}]}
    latest={'role':'user','content':[part,{'type':'text','text':'read it'}]}
    messages,images=image_messages([old,{'role':'assistant','content':'old answer'},latest],'qwen3.5:9b')
    assert len(images)==1 and messages[-1]['content']=='read it'
    with Image.open(io.BytesIO(base64.b64decode(images[0]))) as image:assert image.size==(2000,1000)
    with pytest.raises(LocalError,match='local_vision'):image_messages([latest],FAST_MODEL)
    with pytest.raises(LocalError,match='input_limit'):image_messages([{'role':'user','content':[part,part]}],'qwen3.5:9b')
    with pytest.raises(LocalError,match='input_limit'):image_messages([{'role':'user','content':[{'type':'image_url','image_url':{'url':'https://private/photo'}}]}],'qwen3.5:9b')


def test_large_photo_is_accepted_only_with_slow_mode_limits():
    import base64,io
    from PIL import Image
    raw=io.BytesIO();Image.effect_noise((1600,2000),100).convert('RGB').save(raw,format='JPEG',quality=95)
    photo={'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/jpeg;base64,'+base64.b64encode(raw.getvalue()).decode()}}]}
    assert len(photo['content'][0]['image_url']['url'])>800000
    with pytest.raises(LocalError,match='input_limit'):image_messages([photo],LOCAL_MODEL)
    _,images=image_messages([photo],LOCAL_MODEL,large=True)
    assert len(images)==1


def test_plain_math_preserves_code_and_context_is_bounded():
    assert plain_math(r'\(x=\frac{5\pm\sqrt{1}}{2}\)')=='x=(5±√(1))/(2)'
    assert plain_math('```latex\n\\frac{1}{2}\n```')=='```latex\n\\frac{1}{2}\n```'
    assert plain_math(r'$\boxed{\frac{1}{2}}$')=='(1)/(2)'
    assert plain_math('Цены $5 и $10')=='Цены $5 и $10'
    result=context([{'role':'user','content':'x'*30000},{'role':'assistant','content':'old'},{'role':'user','content':'new'}],'system','new')
    assert result[-1]['content']=='new' and len(json.dumps(result))<11000
    long=context([{'role':'user','content':'previous question'},{'role':'assistant','content':'answer '*3000},{'role':'user','content':'only answers'}],'system','only answers')
    assert long[1]['content']=='previous question' and long[2]['role']=='assistant'


@pytest.mark.asyncio
async def test_photo_transcription_cache_is_scoped_and_truncation_never_succeeds(monkeypatch):
    real=httpx.AsyncClient;calls=[];truncated=False
    def handler(request):
        calls.append(request.url.path)
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        return httpx.Response(200,json={'done':True,'done_reason':'length' if truncated else 'stop','message':{'content':'1. question; A and B'}})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(url='http://127.0.0.1:11434'))
    assert await runner.read_image(['AA=='],'user1:dialog1')=='1. question; A and B'
    await runner.read_image(['AA=='],'user1:dialog1')
    assert calls.count('/api/chat')==1
    await runner.read_image(['AA=='],'user2:dialog2')
    assert calls.count('/api/chat')==2
    truncated=True
    with pytest.raises(LocalError,match='local_image_long'):await runner.read_image(['BB=='],'user1:dialog1')
    assert calls[-1]=='/api/generate'


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',[FAST_VISION,LOCAL_MODEL])
async def test_fast_photo_bypasses_ocr_and_slow_photo_solves_transcribed_text(monkeypatch,mode):
    import base64,io
    from PIL import Image
    raw=io.BytesIO();Image.new('RGB',(30,40),'white').save(raw,format='PNG')
    photo={'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(raw.getvalue()).decode()}}
    real=httpx.AsyncClient;calls=[];ocr=[]
    def handler(request):
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        body=json.loads(request.content);calls.append(body)
        assert body['model']==LOCAL_MODEL and body['keep_alive']==0
        assert bool(body['messages'][-1].get('images'))==(mode==FAST_VISION)
        if mode==LOCAL_MODEL:assert 'Recognized question' in body['messages'][-1]['content']
        return httpx.Response(200,text=json.dumps({'message':{'content':'1 — А'},'done':True}))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    async def read(images,scope):ocr.append(scope);return 'Recognized question'
    runner.read_image=read
    await runner.generate({'model':mode,'dialog_scope':'user:dialog','messages':[{'role':'user','content':[{'type':'text','text':'solve'},photo]}]})
    assert len(calls)==1 and bool(ocr)==(mode==LOCAL_MODEL)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,reasoning',[(STRONG_PHOTO,'low'),('gpt-oss:20b-ocr-medium','medium'),('gpt-oss:20b-ocr-high','high')])
async def test_strong_solver_uses_transcription_and_automatic_cpu_offload(monkeypatch,mode,reasoning):
    import base64,io
    from PIL import Image
    raw=io.BytesIO();Image.new('RGB',(30,40),'white').save(raw,format='PNG')
    photo={'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(raw.getvalue()).decode()}}
    real=httpx.AsyncClient;calls=[]
    def handler(request):
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        body=json.loads(request.content);calls.append(body)
        assert body['model']==PHOTO_SOLVER and body['think']==reasoning
        assert body['options']['temperature']==0 and body['options']['num_predict']==-1
        assert body['options']['num_gpu']==16 and body['options']['use_mmap'] is True
        assert body['options']['num_thread']==6
        assert 'images' not in body['messages'][-1] and 'recognized' in body['messages'][-1]['content']
        return httpx.Response(200,text=json.dumps({'message':{'content':'3'},'done':True}))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    async def read(images,scope):return 'recognized'
    runner.read_image=read
    await runner.generate({'model':mode,'messages':[{'role':'user','content':[{'type':'text','text':'solve'},photo]}]})
    assert len(calls)==1
    with pytest.raises(LocalError,match='local_vision'):await runner.generate({'model':FAST_TEXT,'messages':[{'role':'user','content':[photo]}]})


@pytest.mark.asyncio
async def test_local_generation_has_no_wall_clock_deadline(monkeypatch):
    import asyncio
    import bridge.local_inference as module
    original=asyncio.timeout
    def budget(seconds):
        assert seconds==18  # Only the independent web lookup has a timeout.
        return original(seconds)
    monkeypatch.setattr(asyncio,'timeout',budget)
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    async def delayed(*args):
        await asyncio.sleep(.02)
        raise LocalError('test_reached_inference')
    runner.evidence=delayed
    with pytest.raises(LocalError,match='test_reached_inference'):
        await runner.generate({'model':STRONG_PHOTO,'messages':[{'role':'user','content':'solve'}]})
    assert runner.pending==0 and not runner.lock.locked()


@pytest.mark.parametrize('url',['file:///C:/private','http://127.0.0.1','http://[::1]','http://169.254.169.254','http://10.0.0.1','https://user:password@example.org','http://localhost','http://router.local','http://example.org:22'])
def test_web_reader_rejects_internal_and_credential_urls(url):
    with pytest.raises(WebError):public_url(url)


@pytest.mark.asyncio
async def test_search_rejects_irrelevant_evidence_and_caches_public_results():
    tools=WebTools();calls=[]
    async def fetch(url):
        calls.append(url)
        return url,'<rss><channel><item><title>Theresa May</title><link>https://example.org/politics</link><description>Politics</description></item><item><title>Python official</title><link>https://www.python.org/</link><description>Python language</description></item></channel></rss>'
    tools.fetch=fetch
    first=await tools.search('Найди официальный сайт Python и кратко скажи, для чего он. Дай ссылку.')
    second=await tools.search('Найди официальный сайт Python и кратко скажи, для чего он. Дай ссылку.')
    assert len(calls)==1 and first==second and len(first)==1 and 'python.org' in first[0]['url']


@pytest.mark.asyncio
@pytest.mark.parametrize('complete',[True,False])
async def test_local_stream_requires_completion_and_always_unloads(monkeypatch,complete):
    calls=[];real=httpx.AsyncClient
    def handler(request):
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        body=json.loads(request.content);calls.append((request.url.path,body))
        assert request.url.host=='127.0.0.1'
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        assert body['keep_alive']==0 and body['think'] is False and body['options']['num_ctx']==8192
        events=[{'message':{'content':'x = 6'}}]
        if complete:events.append({'done':True,'eval_count':5,'prompt_eval_count':10,'eval_duration':100000000})
        return httpx.Response(200,text='\n'.join(json.dumps(x) for x in events))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    spec={'messages':[{'role':'user','content':'2x + 5 = 17'}]}
    if complete:assert (await runner.generate(spec))['text']=='x = 6'
    else:
        with pytest.raises(LocalError,match='local_incomplete'):await runner.generate(spec)
    assert calls[-1][0]=='/api/generate' and calls[-1][1]['keep_alive']==0 and runner.pending==0


@pytest.mark.asyncio
async def test_fast_mode_reuses_success_but_unloads_broken_stream(monkeypatch):
    real=httpx.AsyncClient;calls=[];complete=True
    def handler(request):
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        body=json.loads(request.content);calls.append((request.url.path,body))
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        assert body['keep_alive']==-1
        events=[{'message':{'content':'6'}}]
        if complete:events.append({'done':True,'eval_count':1})
        return httpx.Response(200,text='\n'.join(json.dumps(x) for x in events))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,fast_mode=True,url='http://127.0.0.1:11434'))
    spec={'messages':[{'role':'user','content':'2+4'}]}
    assert (await runner.generate(spec))['text']=='6'
    assert all(path!='/api/generate' for path,_ in calls)
    complete=False
    with pytest.raises(LocalError,match='local_incomplete'):await runner.generate(spec)
    assert calls[-1][0]=='/api/generate' and calls[-1][1]['keep_alive']==0


@pytest.mark.asyncio
async def test_resident_memory_is_reusable_and_other_model_released(monkeypatch):
    real=httpx.AsyncClient;unloaded=[]
    def handler(request):
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[
            {'name':'qwen3.5:27b','size_vram':9000*1048576,'size':18000*1048576},
            {'name':'other','size_vram':1000*1048576}]})
        unloaded.append(json.loads(request.content));return httpx.Response(200,json={'done':True})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    service=LocalAIService(fast_mode=True)
    async def free():return 1500
    service.gpu_free_mb=free
    assert await service.available_memory('qwen3.5:27b')==(10500,9000)
    assert unloaded==[{'model':'other','keep_alive':0}]


@pytest.mark.asyncio
async def test_search_query_does_not_include_private_attachment_content(monkeypatch):
    real=httpx.AsyncClient;searched=[]
    def handler(request):
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        return httpx.Response(200,text=json.dumps({'message':{'content':'Ответ'},'done':True}))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    async def evidence(text,required,domains):searched.append(text);return []
    runner.evidence=evidence
    await runner.generate({'messages':[{'role':'user','content':'Private attachment: confidential text'}],'search_required':True,'search_query':'public question'})
    assert searched==['public question']


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,think',[(FAST_TEXT,False),(STRONG_PHOTO,'low')])
async def test_manual_warm_retains_weights_without_full_generation_or_history(monkeypatch,mode,think):
    calls=[];real=httpx.AsyncClient
    def handler(request):
        body=json.loads(request.content);calls.append((request.url.path,body))
        assert request.url.path=='/api/chat'
        assert body['keep_alive']==-1 and body['options']['num_predict']==1 and body['think']==think
        return httpx.Response(200,text=json.dumps({'done':True,'done_reason':'length','message':{'content':''}}))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    service=SimpleNamespace(ready=True,fast_mode=False,url='http://127.0.0.1:11434')
    runner=LocalInference(service)
    result=await runner.warm(mode)
    assert service.fast_mode and runner.warmed and runner.pending==0
    assert 'готова' in result['text'] and len(calls)==1
    service.ready=False;service.fast_mode=False
    with pytest.raises(LocalError):await runner.warm(FAST_TEXT)
    assert service.fast_mode is False


@pytest.mark.asyncio
async def test_manual_unload_releases_weights_but_keeps_owned_server(monkeypatch):
    real=httpx.AsyncClient;loaded=True;unloads=[]
    def handler(request):
        nonlocal loaded
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[{'name':'qwen3.5:9b'}] if loaded else []})
        unloads.append(json.loads(request.content));loaded=False
        return httpx.Response(200,json={'done':True})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    service=LocalAIService(fast_mode=True);process=object();service.process=process;service.ready=True
    runner=LocalInference(service);runner.warmed=True
    await runner.unload()
    assert unloads==[{'model':'qwen3.5:9b','keep_alive':0}]
    assert not service.fast_mode and not runner.warmed and service.ready and service.process is process
    service.process=None
    assert await service.unload_models() is False


@pytest.mark.asyncio
async def test_unload_waits_for_inference_lock_and_disables_retention_first():
    calls=[]
    async def release():calls.append('released');return True
    service=SimpleNamespace(ready=True,fast_mode=True,unload_models=release)
    runner=LocalInference(service)
    await runner.lock.acquire()
    task=asyncio.create_task(runner.unload())
    await asyncio.sleep(0)
    assert not service.fast_mode and not calls and not task.done()
    runner.lock.release();await task
    assert calls==['released'] and not runner.warmed


@pytest.mark.asyncio
async def test_startup_monitor_does_not_preload_even_when_fast_mode_is_enabled():
    service=SimpleNamespace(ready=True,fast_mode=True)
    runner=LocalInference(service);checked=asyncio.Event();calls=[]
    async def check():checked.set()
    async def warm(*args):calls.append(args)
    runner.thermal.check=check;runner.warm=warm
    task=asyncio.create_task(runner.standby())
    try:
        await asyncio.wait_for(checked.wait(),6)
        await asyncio.sleep(0)
        assert calls==[] and not runner.warmed
    finally:
        task.cancel();await asyncio.gather(task,return_exceptions=True)


@pytest.mark.asyncio
async def test_existing_independent_server_is_not_taken_over(tmp_path,monkeypatch):
    (tmp_path/'ollama').mkdir();(tmp_path/'ollama/ollama.exe').touch()
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'version':'external'})),**kw))
    service=LocalAIService(tmp_path)
    service.start_process=lambda:pytest.fail('must not spawn or take ownership')
    await service.run()
    assert service.process is None and service.ready is False


@pytest.mark.asyncio
async def test_simultaneous_chats_are_fifo_and_do_not_share_messages(monkeypatch):
    entered=asyncio.Event();release=asyncio.Event();questions=[];real=httpx.AsyncClient
    def handler(request):
        if request.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
        if request.url.path=='/api/generate':return httpx.Response(200,json={'done':True})
        d=json.loads(request.content);question=d['messages'][-1]['content'];questions.append(question)
        assert len(d['messages'])<=16
        return httpx.Response(200,text=json.dumps({'message':{'content':question}})+'\n'+json.dumps({'done':True,'eval_count':1,'eval_duration':1000000}))
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    runner=LocalInference(SimpleNamespace(ready=True,url='http://127.0.0.1:11434'))
    async def evidence(text,required,domains):
        if text=='first':entered.set();await release.wait()
        return []
    runner.evidence=evidence
    a=asyncio.create_task(runner.generate({'messages':[{'role':'user','content':'first'}]}));await entered.wait()
    b=asyncio.create_task(runner.generate({'messages':[{'role':'user','content':'second'}]}));await asyncio.sleep(.02)
    assert not questions
    release.set();x,y=await asyncio.gather(a,b)
    assert questions==['first','second'] and x['text']=='first' and y['text']=='second' and runner.pending==0
