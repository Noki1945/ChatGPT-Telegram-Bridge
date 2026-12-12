import asyncio
import concurrent.futures
import logging
import threading
from logging.handlers import RotatingFileHandler
from .auth import Auth
from .inference import Inference
from .bot import BridgeBot
from .storage import Store, data_dir
from .secrets import Vault
from .cloud_agent import CloudAgent


class Runtime:
    def __init__(self, notify):
        path = data_dir()
        self.store = Store(path / 'bridge.db')
        self.vault = Vault(path / 'secrets.dpapi')
        handler = RotatingFileHandler(path / 'events.log', maxBytes=1_000_000, backupCount=3, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger = logging.getLogger('bridge')
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.auth = Auth(self.store, self.vault)
        self.inference = Inference(self.auth, self.store)
        self.bot = BridgeBot(self.store, self.vault, self.auth, self.inference, notify)
        from .grades.service import GradeMonitor
        self.grade_monitor = GradeMonitor(self.vault, self.store.get('user_id'), self.auth, self.inference)
        self.bot.grade_monitor = self.grade_monitor
        self.cloud_agent = CloudAgent(self.vault, notify)
        from .local_ai import LocalAIService
        self.local_ai = LocalAIService(fast_mode=self.store.get('local_ai_fast_mode',True))
        from .local_inference import LocalInference
        self.cloud_agent.local_ai=self.local_ai
        self.cloud_agent.local_inference=LocalInference(self.local_ai)
        self.grade_monitor.local_inference=self.cloud_agent.local_inference
        self.bot_future = None

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def start(self):
        if self.bot_future and not self.bot_future.done():
            raise ValueError('Бот уже запущен.')
        async def run():
            self.grade_monitor.owner = self.store.get('user_id')
            async def reconnect():
                delay = 5
                while True:
                    try:
                        await (self.cloud_agent.run() if self.vault.get('cloud:connection') else self.bot.run())
                    except asyncio.CancelledError: raise
                    except Exception:
                        self.grade_monitor.last_error = 'unavailable'
                    await asyncio.sleep(delay)
                    delay = min(delay*2, 60)
            tasks = [asyncio.create_task(reconnect()),
                     asyncio.create_task(self.grade_monitor.run())]
            if self.store.get('local_ai_enabled',False):
                tasks.append(asyncio.create_task(self.local_ai.run()))
                tasks.append(asyncio.create_task(self.cloud_agent.local_inference.standby()))
            try: await asyncio.gather(*tasks)
            finally:
                for task in tasks: task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        self.bot_future = self.submit(run())
        return self.bot_future

    def stop(self):
        if self.bot_future:
            self.bot_future.cancel()

    def close(self):
        async def shutdown():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            self.submit(shutdown()).result(10)
        except (TimeoutError, concurrent.futures.CancelledError):
            pass
        finally:
            self.local_ai.force_close()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(3)


def autostart(enabled):
    import sys
    import winreg
    from pathlib import Path
    executable = str(Path(sys.executable).resolve())
    if getattr(sys, 'frozen', False):
        command = f'"{executable}" --minimized'
    else:
        command = f'"{executable}" "{Path(__file__).resolve().parent.parent / "main.py"}" --minimized'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run', 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, 'ChatGPTTelegramBridge', 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, 'ChatGPTTelegramBridge')
            except FileNotFoundError:
                pass
