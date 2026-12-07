"""Watch the Apple TV's power state with pyatv and keep the connection alive."""

from __future__ import annotations

import asyncio
import logging
import time

import pyatv
from pyatv.const import PowerState, Protocol
from pyatv.interface import DeviceListener, PowerListener
from pyatv.storage.file_storage import FileStorage

from .bridge import Bridge
from .config import AppleTVConfig

log = logging.getLogger(__name__)


# Companion reports sleep at once, but can go silent (seen Dec 2026). MRP "Off"
# for this many seconds then counts as sleep. While awake, MRP sometimes drops
# to "Off" for up to 1.4 s; three sleeps Companion missed lasted 8-18 s.
MRP_OFF_AFTER = 3.0

# A connection that lasted this long had worked: when it drops, reconnect at
# once instead of after the backoff.
STABLE_AFTER = 30.0


def _ago(since: float | None) -> str:
    if since is None:
        return "?"
    s = time.monotonic() - since
    return f"{s / 60:.0f} min" if s >= 120 else f"{s:.1f} s"


class _MRPSignal(PowerListener):
    """Act on MRP's wake report at once, and on its sleep report as a backup.

    pyatv only relays Companion power changes to the user listener, and
    Companion reports a wake 4-15 s after MRP. Sleep is Companion's to report:
    MRP "Off" only counts once it has lasted MRP_OFF_AFTER seconds without a
    word from Companion (MRP flaps On/Off/On, at wake and now and then later).
    """

    def __init__(self, watcher: "AppleTVWatcher") -> None:
        self._watcher = watcher
        self._sleep_check: asyncio.Task | None = None
        self.woke_at: float | None = None  # a wake Companion hasn't reported yet

    def powerstate_update(self, old_state: PowerState, new_state: PowerState) -> None:
        w = self._watcher
        was_on = w.bridge.appletv_on
        detail = w.wake_context() if new_state == PowerState.On and was_on is False else ""
        log.info("Apple TV MRP: %s -> %s%s", old_state.name, new_state.name, detail)
        self._cancel_sleep_check()
        if new_state == PowerState.On and was_on is not True:
            w._report(PowerState.On)
            self.woke_at = time.monotonic() if was_on is False else None
        elif new_state == PowerState.Off and was_on is True:
            self._sleep_check = asyncio.ensure_future(self._sleep_if_still_off())

    def settle(self) -> None:
        """Companion spoke, or the connection is gone: nothing is pending now."""
        self._cancel_sleep_check()
        self.woke_at = None

    def _cancel_sleep_check(self) -> None:
        if self._sleep_check is not None:
            self._sleep_check.cancel()
            self._sleep_check = None

    async def _sleep_if_still_off(self) -> None:
        await asyncio.sleep(MRP_OFF_AFTER)
        log.warning("MRP Off for %.0f s without a Companion report, taking it as sleep", MRP_OFF_AFTER)
        self.woke_at = None
        self._watcher._report(PowerState.Off)


class AppleTVWatcher(PowerListener, DeviceListener):
    def __init__(self, cfg: AppleTVConfig, bridge: Bridge) -> None:
        self.cfg = cfg
        self.bridge = bridge
        self._disconnected = asyncio.Event()
        self._mrp: _MRPSignal | None = None
        self._connected_at: float | None = None
        self._off_since: float | None = None  # last time the bridge saw it sleep

    def wake_context(self) -> str:
        return f" (asleep {_ago(self._off_since)}, connected {_ago(self._connected_at)})"

    # pyatv callbacks
    def powerstate_update(self, old_state: PowerState, new_state: PowerState) -> None:
        # pyatv's facade only relays the main power instance: Companion.
        pending = self._mrp.woke_at if self._mrp is not None else None
        log.info("Apple TV Companion: %s -> %s%s", old_state.name, new_state.name,
                 f" ({_ago(pending)} after MRP)" if pending is not None else "")
        if self._mrp is not None:
            self._mrp.settle()
        self._report(new_state)

    def connection_lost(self, exception: Exception) -> None:
        log.warning("Lost connection to Apple TV: %s", exception)
        self._disconnected.set()

    def connection_closed(self) -> None:
        self._disconnected.set()

    def _report(self, state: PowerState) -> None:
        if state == PowerState.On:
            self.bridge.appletv_power_changed(True)
        elif state == PowerState.Off:
            if self.bridge.appletv_on is not False:
                self._off_since = time.monotonic()
            self.bridge.appletv_power_changed(False)

    async def _find(self, loop, storage):
        kwargs = {"storage": storage}
        if self.cfg.identifier:
            kwargs["identifier"] = self.cfg.identifier
        if self.cfg.host:
            kwargs["hosts"] = [self.cfg.host]
        devices = await pyatv.scan(loop, **kwargs)
        return devices[0] if devices else None

    async def run_forever(self) -> None:
        loop = asyncio.get_running_loop()
        # Same credential file that `atvremote` writes when you pair.
        storage = FileStorage.default_storage(loop)
        await storage.load()
        backoff = 5
        while True:
            atv = None
            was_stable = False
            try:
                conf = await self._find(loop, storage)
                if conf is None:
                    raise RuntimeError("Apple TV not found on the network")
                atv = await pyatv.connect(conf, loop, storage=storage)
                if atv.power.get(Protocol.Companion) is None:
                    # Without Companion pyatv would relay MRP instead, flaps
                    # included: try again.
                    raise RuntimeError("connected without Companion")
                log.info("Connected to %s", conf.name)
                backoff = 5
                connected = loop.time()
                self._connected_at = time.monotonic()
                self._disconnected.clear()
                atv.listener = self
                atv.power.listener = self
                mrp_power = atv.power.get(Protocol.MRP)
                if mrp_power is not None:
                    # pyatv keeps listeners as weak refs, so keep it on self
                    self._mrp = _MRPSignal(self)
                    mrp_power.listener = self._mrp
                self._report(atv.power.power_state)
                await self._disconnected.wait()
                was_stable = loop.time() - connected >= STABLE_AFTER
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Apple TV connection problem: %s", exc)
            finally:
                # The first report after reconnecting settles the state.
                if self._mrp is not None:
                    self._mrp.settle()
                    self._mrp = None
                if atv is not None:
                    atv.close()
            if was_stable:
                continue
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)
