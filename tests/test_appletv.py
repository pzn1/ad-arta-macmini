import asyncio
from types import SimpleNamespace

import pytest
from pyatv.const import PowerState

from ad_arta import appletv
from ad_arta.appletv import _MRPSignal

ON, OFF = PowerState.On, PowerState.Off


class FakeWatcher:
    """Mimics AppleTVWatcher._report updating the bridge state."""

    def __init__(self, on=False):
        self.bridge = SimpleNamespace(appletv_on=on)
        self.reports = []

    def wake_context(self):
        return ""

    def _report(self, state):
        self.reports.append(state)
        self.bridge.appletv_on = state == ON


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr(appletv, "MRP_OFF_AFTER", 0.05)


def test_mrp_on_is_acted_on_immediately():
    w = FakeWatcher()
    _MRPSignal(w).powerstate_update(OFF, ON)
    assert w.reports == [ON]


def test_wake_without_companion_is_kept():
    async def run():
        w = FakeWatcher()
        _MRPSignal(w).powerstate_update(OFF, ON)
        await asyncio.sleep(0.1)
        return w.reports

    assert asyncio.run(run()) == [ON]


def test_short_mrp_off_is_ignored():
    async def run():
        w = FakeWatcher()
        mrp = _MRPSignal(w)
        mrp.powerstate_update(OFF, ON)
        mrp.powerstate_update(ON, OFF)
        await asyncio.sleep(0.01)
        mrp.powerstate_update(OFF, ON)
        await asyncio.sleep(0.1)
        return w.reports

    assert asyncio.run(run()) == [ON]


def test_lasting_mrp_off_is_sleep_when_companion_is_silent():
    async def run():
        w = FakeWatcher()
        mrp = _MRPSignal(w)
        for _ in range(2):
            mrp.powerstate_update(OFF, ON)
            mrp.powerstate_update(ON, OFF)
            await asyncio.sleep(0.1)
        return w.reports

    assert asyncio.run(run()) == [ON, OFF, ON, OFF]


def test_companion_report_ends_the_sleep_check():
    async def run():
        w = FakeWatcher(on=True)
        mrp = _MRPSignal(w)
        mrp.powerstate_update(ON, OFF)
        mrp.settle()
        await asyncio.sleep(0.1)
        return w.reports

    assert asyncio.run(run()) == []


def test_mrp_off_after_companion_off_does_nothing():
    w = FakeWatcher(on=False)
    mrp = _MRPSignal(w)
    mrp.powerstate_update(ON, OFF)
    assert w.reports == [] and mrp._sleep_check is None


# --- AppleTVWatcher.run_forever against a fake pyatv ------------------------

from pyatv.const import Protocol  # noqa: E402

from ad_arta.appletv import AppleTVWatcher  # noqa: E402
from ad_arta.config import AppleTVConfig  # noqa: E402


class FakeBridge:
    def __init__(self):
        self.appletv_on = None
        self.reports = []

    def appletv_power_changed(self, on):
        self.appletv_on = on
        self.reports.append(on)


class FakePower:
    def __init__(self, protocols, state):
        self._protocols = {p: SimpleNamespace(listener=None) for p in protocols}
        self.power_state = state
        self.listener = None

    def get(self, protocol):
        return self._protocols.get(protocol)


class FakeATV:
    def __init__(self, protocols, state=OFF):
        self.power = FakePower(protocols, state)
        self.listener = None
        self.closed = False
        self.connects = 0

    def close(self):
        self.closed = True


async def start_watcher(monkeypatch, atv):
    async def load():
        pass

    async def scan(loop, **kwargs):
        return [SimpleNamespace(name="TV")]

    async def connect(conf, loop, storage=None):
        atv.connects += 1
        return atv

    monkeypatch.setattr(
        appletv.FileStorage, "default_storage", lambda loop: SimpleNamespace(load=load)
    )
    monkeypatch.setattr(appletv.pyatv, "scan", scan)
    monkeypatch.setattr(appletv.pyatv, "connect", connect)
    watcher = AppleTVWatcher(AppleTVConfig(), FakeBridge())
    task = asyncio.ensure_future(watcher.run_forever())
    await asyncio.sleep(0.01)
    return watcher, task


def test_lost_connection_ends_the_sleep_check(monkeypatch):
    async def run():
        atv = FakeATV([Protocol.Companion, Protocol.MRP])
        watcher, task = await start_watcher(monkeypatch, atv)
        mrp = atv.power.get(Protocol.MRP).listener
        mrp.powerstate_update(OFF, ON)
        mrp.powerstate_update(ON, OFF)
        watcher.connection_lost(OSError("gone"))
        await asyncio.sleep(0.1)  # past MRP_OFF_AFTER, still reconnecting
        task.cancel()
        assert atv.closed
        return watcher.bridge.reports

    assert asyncio.run(run()) == [False, True]


def test_connection_without_companion_is_not_used(monkeypatch):
    async def run():
        atv = FakeATV([Protocol.MRP], state=ON)
        watcher, task = await start_watcher(monkeypatch, atv)
        task.cancel()
        assert atv.closed and atv.power.get(Protocol.MRP).listener is None
        return watcher.bridge.reports

    assert asyncio.run(run()) == []


def test_stable_connection_reconnects_at_once(monkeypatch):
    async def run(stable_after):
        monkeypatch.setattr(appletv, "STABLE_AFTER", stable_after)
        atv = FakeATV([Protocol.Companion, Protocol.MRP])
        watcher, task = await start_watcher(monkeypatch, atv)
        watcher.connection_lost(OSError("gone"))
        await asyncio.sleep(0.05)
        task.cancel()
        return atv.connects

    assert asyncio.run(run(0.0)) == 2   # had worked: no backoff
    assert asyncio.run(run(30.0)) == 1  # dropped right away: back off


def test_signals_are_logged_with_the_companion_delay(caplog):
    caplog.set_level("INFO", logger="ad_arta.appletv")

    async def run():
        w = appletv.AppleTVWatcher(appletv.AppleTVConfig(), SimpleNamespace(appletv_on=False))
        w.bridge = FakeWatcher().bridge
        w._report = lambda state, confirmed=True: None
        w._mrp = _MRPSignal(w)
        w._mrp.powerstate_update(OFF, ON)
        await asyncio.sleep(0.01)
        w.powerstate_update(OFF, ON)

    asyncio.run(run())
    lines = [r.getMessage() for r in caplog.records]
    assert lines[0].startswith("Apple TV MRP: Off -> On (asleep ")
    assert lines[1].startswith("Apple TV Companion: Off -> On (") and "after MRP" in lines[1]
