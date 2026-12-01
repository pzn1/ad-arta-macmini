"""Turn Apple TV power changes into Frame TV actions."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Protocol

log = logging.getLogger(__name__)

RETRY_AFTER = 2.0  # seconds before the one retry of a failed TV action


class TV(Protocol):
    def go_to_art(self, interrupted: threading.Event | None = None) -> None: ...
    def go_to_tv(self) -> None: ...


class Bridge:
    """One worker applies the latest wanted state; TV actions never overlap.

    A TV action runs in a thread and can't be cancelled halfway. So instead
    of cancelling, a newer report only changes the wanted state, and the
    worker applies it as soon as the running action is done. A failed action
    is retried once; otherwise the TV would stay wrong until the Apple TV's
    next power change.
    """

    def __init__(self, tv: TV) -> None:
        self.tv = tv
        self._appletv_on: bool | None = None
        self._wanted = False
        self._changed = asyncio.Event()
        # Set by a newer report, so a running action's waits can end early.
        self._newer = threading.Event()
        self._worker: asyncio.Task | None = None

    @property
    def appletv_on(self) -> bool | None:
        return self._appletv_on

    def appletv_power_changed(self, on: bool) -> None:
        """Called on every power report, including the first one after (re)connecting.

        The first report ever only records the state. After that, only real
        changes trigger an action, so a reconnect doesn't fight a user who is,
        say, watching a TV app with the Samsung remote.
        """
        previous, self._appletv_on = self._appletv_on, on
        if previous is None or previous == on:
            return
        log.info("Apple TV turned %s", "on" if on else "off")
        self._wanted = on
        self._changed.set()
        self._newer.set()
        if self._worker is None or self._worker.done():
            self._worker = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        retried = False
        while self._changed.is_set():
            self._changed.clear()
            self._newer.clear()
            try:
                if self._wanted:
                    await asyncio.to_thread(self.tv.go_to_tv)
                else:
                    await asyncio.to_thread(self.tv.go_to_art, self._newer)
                retried = False
            except Exception:
                log.exception("Could not update the TV")
                if retried:
                    retried = False
                    continue
                retried = True
                if not self._changed.is_set():  # no newer report: wait a moment
                    await asyncio.sleep(RETRY_AFTER)
                self._changed.set()

    async def wait_idle(self) -> None:
        if self._worker:
            await asyncio.gather(self._worker, return_exceptions=True)
