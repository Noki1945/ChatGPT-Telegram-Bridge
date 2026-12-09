"""Conservative application guard, independent of NVIDIA hardware protection."""
import asyncio
import time
from contextlib import asynccontextmanager


class ThermalError(ValueError):
    def __init__(self,code):super().__init__(code);self.code=code


class ThermalGuard:
    def __init__(self,service,clock=time.monotonic):
        self.service=service;self.clock=clock;self.hot_since=None;self.cool_since=None
        self.blocked=False;self.temperature=None;self.cool_task=None;self.interval=5

    def sample(self,temperature):
        now=self.clock()
        if temperature is None or not 0<temperature<125:
            self.cool_since=None
            raise ThermalError('local_sensor')
        self.temperature=temperature
        if self.blocked:
            if temperature<=70:
                if self.cool_since is None:self.cool_since=now
                if now-self.cool_since>=60:
                    self.blocked=False;self.hot_since=self.cool_since=None;return
            else:self.cool_since=None
            raise ThermalError('local_thermal')
        if temperature>=80:
            if self.hot_since is None:self.hot_since=now
            if temperature>=88 or now-self.hot_since>=30:
                self.blocked=True;self.cool_since=None
                raise ThermalError('local_thermal')
        else:self.hot_since=None

    async def check(self):
        try:self.sample(await self.service.gpu_temperature())
        except ThermalError:
            if self.blocked:self.start_cooldown()
            raise

    def start_cooldown(self):
        if self.cool_task is None or self.cool_task.done():self.cool_task=asyncio.create_task(self.cooldown())

    async def cooldown(self):
        while self.blocked:
            await asyncio.sleep(self.interval)
            try:self.sample(await self.service.gpu_temperature())
            except ThermalError:pass

    @asynccontextmanager
    async def guard(self):
        if not hasattr(self.service,'gpu_temperature'):
            yield;return
        await self.check()
        owner=asyncio.current_task();failure=[]
        async def watch():
            while True:
                await asyncio.sleep(self.interval)
                try:await self.check()
                except ThermalError as error:
                    failure.append(error);owner.cancel();return
        watcher=asyncio.create_task(watch())
        try:yield
        except asyncio.CancelledError:
            if failure:raise failure[0] from None
            raise
        finally:
            watcher.cancel();await asyncio.gather(watcher,return_exceptions=True)
