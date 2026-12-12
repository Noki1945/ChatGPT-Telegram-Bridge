"""Optional local Ollama service, owned by the application, never Windows startup."""
import asyncio
import logging
import os
import subprocess
import uuid
from pathlib import Path

import httpx
from .network import internet_proxy
from .local_inference import LOCAL_MODEL


class LocalAIService:
    def __init__(self,root=None,fast_mode=False):
        self.root=Path(root) if root else Path.home()/'LocalAI'
        self.process=None
        self.job=None
        self.ready=False
        self.fast_mode=fast_mode
        self.gpu_layers={}
        self.last_model=LOCAL_MODEL
        self.url='http://127.0.0.1:11434'

    def start_process(self):
        executable=self.root/'ollama'/'ollama.exe'
        env=os.environ.copy()
        env.update(OLLAMA_HOST='127.0.0.1:11434',OLLAMA_MODELS=str(self.root/'models'),
            OLLAMA_CONTEXT_LENGTH='4096',OLLAMA_NUM_PARALLEL='1',OLLAMA_KEEP_ALIVE='0',
            OLLAMA_MAX_LOADED_MODELS='1',OLLAMA_FLASH_ATTENTION='1',OLLAMA_KV_CACHE_TYPE='q8_0',OLLAMA_GPU_OVERHEAD='1073741824')
        proxy=internet_proxy()
        if proxy:env['HTTPS_PROXY']=proxy
        log=(self.root/'application-server.log').open('ab')
        try:
            self.process=subprocess.Popen([str(executable),'serve'],cwd=self.root,env=env,
                stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW|subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        finally:log.close()
        (self.root/'server.pid').write_text(str(self.process.pid),encoding='ascii')
        # Only this spawned process and its descendants join the job. Windows
        # closes the job handle even after a crash, freeing the model's GPU RAM.
        try:
            import win32api,win32job
            job=win32job.CreateJobObject(None,'TelegramBridge.LocalAI.'+uuid.uuid4().hex)
            info=win32job.QueryInformationJobObject(job,win32job.JobObjectExtendedLimitInformation)
            info['BasicLimitInformation']['LimitFlags']|=win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job,win32job.JobObjectExtendedLimitInformation,info)
            win32job.AssignProcessToJobObject(job,int(self.process._handle))
            self.job=job
        except Exception as exc:
            logging.getLogger('bridge').warning('Local model process job unavailable (%s, code %s); normal shutdown remains enabled',type(exc).__name__,getattr(exc,'winerror',None))

    async def run(self):
        # The setup wizard may already own this engine. A second caller must
        # neither take over its lifetime nor close it in the probe's finally.
        if self.process is not None:return
        if not (self.root/'ollama'/'ollama.exe').is_file():return
        async with httpx.AsyncClient(timeout=3,trust_env=False) as client:
            try:
                try:
                    response=await client.get(self.url+'/api/version')
                    # An existing independent Ollama is never taken over or killed.
                    if response.is_success:return
                    logging.getLogger('bridge').warning('Local model port is occupied');return
                except (httpx.ConnectError,httpx.ConnectTimeout):pass
                self.start_process()
                for _ in range(60):
                    if self.process.poll() is not None:raise RuntimeError('Local model server exited')
                    try:
                        response=await client.get(self.url+'/api/version')
                        if response.is_success:break
                    except httpx.HTTPError:pass
                    await asyncio.sleep(.5)
                else:raise RuntimeError('Local model server unavailable')
                logging.getLogger('bridge').info('Local model server ready; fast mode: %s',self.fast_mode)
                self.ready=True
                await asyncio.Event().wait()
            except asyncio.CancelledError:raise
            except Exception as exc:
                logging.getLogger('bridge').warning('Optional local model service unavailable: %s',type(exc).__name__)
            finally:
                await self.close()

    async def close(self):
        self.ready=False
        if self.process is None:return
        if self.job:
            self.job.Close();self.job=None;self.process=None;return
        try:
            async with httpx.AsyncClient(timeout=3,trust_env=False) as client:
                await client.post(self.url+'/api/generate',json={'model':self.last_model,'keep_alive':0})
        except httpx.HTTPError:pass
        finally:
            self.force_close()

    def force_close(self):
        """Bounded shutdown of our process tree only, never an external Ollama."""
        self.ready=False
        if self.job:
            self.job.Close();self.job=None
        elif self.process is not None and self.process.poll() is None:
            try:
                subprocess.run(['taskkill','/PID',str(self.process.pid),'/T','/F'],capture_output=True,timeout=3,creationflags=subprocess.CREATE_NO_WINDOW)
            except (OSError,subprocess.TimeoutExpired):self.process.kill()
        self.process=None

    async def gpu_free_mb(self):
        def read():
            executable=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'/'nvidia-smi.exe'
            if not executable.is_file():return None
            try:
                result=subprocess.run([str(executable),'--query-gpu=memory.free','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=3,creationflags=subprocess.CREATE_NO_WINDOW)
                return int(result.stdout.strip().splitlines()[0]) if result.returncode==0 else None
            except (OSError,ValueError,subprocess.TimeoutExpired):return None
        return await asyncio.to_thread(read)

    async def available_memory(self,model):
        """Reuse our resident allocation; release a different model before loading."""
        async with httpx.AsyncClient(trust_env=False,timeout=10) as client:
            status=await client.get(self.url+'/api/ps');status.raise_for_status()
            names={m.get('name') for m in status.json().get('models',[])}
            self.gpu_layers={name:layers for name,layers in self.gpu_layers.items() if name in names}
            resident=0;ram=0
            for loaded in status.json().get('models',[]):
                if loaded.get('name')==model:
                    resident+=loaded.get('size_vram',0)//1048576
                    ram+=max(0,loaded.get('size',0)-loaded.get('size_vram',0))//1048576
                else:
                    self.gpu_layers.pop(loaded.get('name'),None)
                    response=await client.post(self.url+'/api/generate',json={'model':loaded['name'],'keep_alive':0})
                    response.raise_for_status()
            free=await self.gpu_free_mb()
            return (None if free is None else free+resident),ram

    async def gpu_temperature(self):
        def read():
            executable=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'/'nvidia-smi.exe'
            if not executable.is_file():return None
            try:
                result=subprocess.run([str(executable),'--query-gpu=temperature.gpu','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=3,creationflags=subprocess.CREATE_NO_WINDOW)
                return float(result.stdout.strip().splitlines()[0]) if result.returncode==0 else None
            except (OSError,ValueError,subprocess.TimeoutExpired):return None
        return await asyncio.to_thread(read)

    async def emergency_unload(self):
        """Kill only our owned server if the normal unload cannot be verified."""
        if self.process is None:return
        try:
            async with httpx.AsyncClient(trust_env=False,timeout=3) as client:
                response=await client.post(self.url+'/api/generate',json={'model':self.last_model,'keep_alive':0})
                response.raise_for_status()
                status=await client.get(self.url+'/api/ps');status.raise_for_status()
                if not status.json().get('models'):return
        except (httpx.HTTPError,ValueError):pass
        await self.close()

    async def unload_models(self):
        """Release weights without stopping our server or touching external engines."""
        if self.process is None or not self.ready:return False
        async with httpx.AsyncClient(trust_env=False,timeout=30) as client:
            status=await client.get(self.url+'/api/ps');status.raise_for_status()
            for model in status.json().get('models',[]):
                response=await client.post(self.url+'/api/generate',json={'model':model['name'],'keep_alive':0})
                response.raise_for_status()
            status=await client.get(self.url+'/api/ps');status.raise_for_status()
            released=not status.json().get('models')
            if released:self.gpu_layers.clear()
            return released

    def ram_free_mb(self):
        import ctypes
        class Status(ctypes.Structure):
            _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong),*[(name,ctypes.c_ulonglong) for name in ('total','available','page_total','page_available','virtual_total','virtual_available','extended')]]
        status=Status();status.length=ctypes.sizeof(status)
        return status.available//1048576 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
