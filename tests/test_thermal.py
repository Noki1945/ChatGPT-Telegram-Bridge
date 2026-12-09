import asyncio
from types import SimpleNamespace
import pytest
from bridge.thermal import ThermalGuard,ThermalError


def test_sustained_heat_critical_trip_and_cooling_hysteresis():
    now=[0.];guard=ThermalGuard(None,clock=lambda:now[0])
    guard.sample(81);now[0]=29;guard.sample(82)
    now[0]=30
    with pytest.raises(ThermalError,match='local_thermal'):guard.sample(80)
    assert guard.blocked
    now[0]=40
    with pytest.raises(ThermalError):guard.sample(69)
    now[0]=99
    with pytest.raises(ThermalError):guard.sample(69)
    now[0]=100;guard.sample(70);assert not guard.blocked
    with pytest.raises(ThermalError):guard.sample(88)
    assert guard.blocked
    with pytest.raises(ThermalError,match='local_sensor'):guard.sample(None)
    assert guard.cool_since is None


@pytest.mark.asyncio
async def test_heat_during_generation_cancels_only_request_and_starts_cooldown():
    samples=iter([37,90])
    async def temp():return next(samples,69)
    guard=ThermalGuard(SimpleNamespace(gpu_temperature=temp));guard.interval=.001
    try:
        with pytest.raises(ThermalError,match='local_thermal'):
            async with guard.guard():await asyncio.Event().wait()
        assert guard.blocked and guard.cool_task
    finally:
        if guard.cool_task:guard.cool_task.cancel();await asyncio.gather(guard.cool_task,return_exceptions=True)


@pytest.mark.asyncio
async def test_missing_sensor_refuses_to_start_generation():
    async def temp():return None
    guard=ThermalGuard(SimpleNamespace(gpu_temperature=temp))
    with pytest.raises(ThermalError,match='local_sensor'):
        async with guard.guard():pytest.fail('must not generate without temperature')


@pytest.mark.asyncio
async def test_inference_trip_unloads_owned_server_and_releases_queue_slot():
    from bridge.local_inference import LocalInference,LocalError
    unloads=[]
    async def temp():return 90
    async def emergency():unloads.append(True)
    runner=LocalInference(SimpleNamespace(ready=True,gpu_temperature=temp,emergency_unload=emergency))
    try:
        with pytest.raises(LocalError,match='local_thermal'):await runner.generate({'messages':[{'role':'user','content':'hello'}]})
        assert unloads==[True] and runner.pending==0
    finally:
        if runner.thermal.cool_task:runner.thermal.cool_task.cancel();await asyncio.gather(runner.thermal.cool_task,return_exceptions=True)
