"""Replies computed before anyone asks for them.

A saved reply is valid until new data arrives. Without this module the first
visitor after new data waits while the server computes the next one. One
background thread makes those replies as the data arrives, one at a time, so
every visitor reads a finished reply.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, NamedTuple

log = logging.getLogger(__name__)


class Step(NamedTuple):
    """``call`` runs every ``interval_s`` seconds; it returns at once when its replies are current."""
    name: str
    interval_s: float
    call: Callable[[], object]


class ReadyReplies:
    """Runs the steps in one thread, the most overdue first."""

    def __init__(self, steps):
        self.steps = list(steps)
        self._stop = threading.Event()
        self._thread = None
        self._failing = set()

    def start(self):
        self._thread = threading.Thread(target=self._run, name='ready-replies', daemon=True)
        self._thread.start()

    def stop(self, timeout=10):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _run(self):
        due = [time.monotonic()] * len(self.steps)
        while self.steps and not self._stop.wait(max(0., min(due) - time.monotonic())):
            n = due.index(min(due))
            self.run_step(self.steps[n])
            # From the end of the call: a slow step never runs back to back.
            due[n] = time.monotonic() + self.steps[n].interval_s

    def run_step(self, step):
        """A failed step leaves the reply to the next request, which reports the error itself."""
        try:
            step.call()
        except Exception:
            if step.name not in self._failing:
                log.warning('Could not prepare the %s replies; retrying quietly', step.name, exc_info=True)
            self._failing.add(step.name)
        else:
            self._failing.discard(step.name)
