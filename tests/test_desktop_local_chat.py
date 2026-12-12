import asyncio
import concurrent.futures
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from bridge.local_chat_panel import LocalChatPanel
from bridge.local_inference import LARGE_FAST,FAST_TEXT
from bridge.local_ai import LocalAIService

def test_enter_sends_and_shift_enter_inserts_newline():
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest,QSignalSpy
    from bridge.local_chat_panel import ChatInput
    app=QApplication.instance() or QApplication([])
    field=ChatInput();sent=QSignalSpy(field.sendRequested)
    field.setPlainText('Вопрос')
    QTest.keyClick(field,Qt.Key.Key_Return)
    assert sent.count()==1 and field.toPlainText()=='Вопрос'
    QTest.keyClick(field,Qt.Key.Key_Return,Qt.KeyboardModifier.ShiftModifier)
    assert sent.count()==1 and '\n' in field.toPlainText()
    field.close()

def test_multiple_attachments_are_sequential_and_document_text_is_not_lost(tmp_path):
    from PIL import Image
    from bridge.local_inference import FAST_VISION
    app=QApplication.instance() or QApplication([])
    calls=[]
    async def generate(spec):
        calls.append(spec)
        return {'text':'Ответ '+str(len(calls))}
    runtime=SimpleNamespace(cloud_agent=SimpleNamespace(local_inference=SimpleNamespace(generate=generate)))
    panel=LocalChatPanel(runtime);paths=[]
    for name in ('first.png','second.png'):
        path=tmp_path/name;Image.new('RGB',(10,20),'white').save(path);paths.append(str(path))
    path=tmp_path/'text.txt';path.write_text('Ж'*5000,encoding='utf-8');paths.append(str(path))
    result=asyncio.run(panel.answer(FAST_TEXT,'Реши',[],paths,False))
    assert len(calls)>3 and all(c['model']==FAST_VISION for c in calls[:2])
    assert all(c['messages'][-1]['content'][1]['type']=='image_url' for c in calls[:2])
    chunks=[c['messages'][-1]['content'] for c in calls[2:]]
    assert all(len(c.encode('utf-8'))<=4000 for c in chunks)
    assert sum(c.count('Ж') for c in chunks)==5000
    assert all(PathName in result['text'] for PathName in ('first.png','second.png','text.txt'))
    panel.close()

def test_search_failure_is_explicit_and_does_not_block_plain_answer():
    from bridge.local_inference import LocalError
    app=QApplication.instance() or QApplication([])
    calls=[]
    async def generate(spec):
        calls.append(dict(spec))
        if spec['search_required']:raise LocalError('web_unavailable')
        return {'text':'Без подтверждения актуальных данных.'}
    runtime=SimpleNamespace(cloud_agent=SimpleNamespace(local_inference=SimpleNamespace(generate=generate)))
    panel=LocalChatPanel(runtime)
    result=asyncio.run(panel.answer(LARGE_FAST,'Найди свежие новости',[],[],True))
    assert [c['search_required'] for c in calls]==[True,False]
    assert 'Поиск недоступен' in result['text']
    calls.clear();asyncio.run(panel.answer(LARGE_FAST,'Привет',[],[],True))
    assert len(calls)==1 and not calls[0]['search_required']
    panel.close()

def test_desktop_chat_keeps_profiles_separate_and_cancellation_does_not_commit():
    app=QApplication.instance() or QApplication([])
    calls=[];futures=[]
    async def generate(spec):calls.append(spec);return {'text':'6','timing':{}}
    def submit(coro):
        f=concurrent.futures.Future();futures.append(f)
        f.coro=coro;return f
    runtime=SimpleNamespace(submit=submit,cloud_agent=SimpleNamespace(local_inference=SimpleNamespace(generate=generate)))
    panel=LocalChatPanel(runtime)
    panel.finished('models',{'qwen3.5:27b','qwen3.5:9b'})
    panel.web.setChecked(False);panel.input.setPlainText('2+4');panel.send_message()
    f=futures[-1];f.set_result(asyncio.run(f.coro));app.processEvents()
    assert panel.histories[LARGE_FAST][-1]['content']=='6'
    panel.models.setCurrentIndex(panel.models.findData(FAST_TEXT))
    assert panel.output.toPlainText()==''
    panel.input.setPlainText('Вопрос');panel.send_message()
    f=futures[-1];panel.cancel_request();f.coro.close();app.processEvents()
    assert FAST_TEXT not in panel.histories and not panel.cancel.isEnabled()
    panel.models.setCurrentIndex(panel.models.findData(LARGE_FAST));panel.clear_chat()
    assert not panel.histories
    assert calls[0]['search_required'] is False and calls[0]['dialog_scope']=='desktop-private'
    panel.close()

def test_shutdown_does_not_touch_external_server_and_closes_owned_job():
    service=LocalAIService();closed=[]
    service.force_close()
    service.process=SimpleNamespace(pid=42)
    service.job=SimpleNamespace(Close=lambda:closed.append(True))
    service.force_close()
    assert closed==[True] and service.process is None and service.job is None and not service.ready

def test_windows_owned_job_releases_parent_and_descendant():
    import subprocess,sys,uuid
    import win32api,win32job,win32event
    job=win32job.CreateJobObject(None,'Bridge.Test.'+uuid.uuid4().hex)
    info=win32job.QueryInformationJobObject(job,win32job.JobObjectExtendedLimitInformation)
    info['BasicLimitInformation']['LimitFlags']|=win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job,win32job.JobObjectExtendedLimitInformation,info)
    code="import sys,subprocess,time;sys.stdin.readline();p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);print(p.pid,flush=True);time.sleep(60)"
    process=subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,creationflags=subprocess.CREATE_NO_WINDOW)
    service=LocalAIService();service.process=process;service.job=job
    child=None
    try:
        win32job.AssignProcessToJobObject(job,int(process._handle))
        process.stdin.write('\n');process.stdin.flush()
        child=win32api.OpenProcess(0x100000,False,int(process.stdout.readline()))
        service.force_close()
        process.wait(timeout=3)
        assert win32event.WaitForSingleObject(child,3000)==0
    finally:
        service.force_close()
        process.stdin.close();process.stdout.close()
        if child:child.Close()
