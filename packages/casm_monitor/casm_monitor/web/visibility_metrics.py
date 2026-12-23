"""Request-local visibility timings. No scientific response fields are changed.

Pool workers run with a copy of the request context, so their stages and
counts land in the same profile. Stage times from parallel workers add up
across threads and can exceed the request's wall time.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import json
import logging
import threading
import time

# The web entry point configures Uvicorn, not the root Python logger. Inherit
# its INFO handler so production request metrics actually reach the journal.
log = logging.getLogger('uvicorn.error.visibility')
_current = ContextVar('visibility_profile', default=None)
# Read-modify-write of shared profile dicts from pool workers.
_UPDATE = threading.Lock()


@dataclass
class Profile:
    stages: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    gauges: dict = field(default_factory=dict)


@contextmanager
def capture():
    profile = Profile()
    token = _current.set(profile)
    try:
        yield profile
    finally:
        _current.reset(token)


@contextmanager
def stage(name):
    profile = _current.get()
    start = time.perf_counter()
    try:
        yield
    finally:
        if profile is not None:
            elapsed = time.perf_counter() - start
            with _UPDATE:
                profile.stages[name] = profile.stages.get(name, 0.) + elapsed


def count(name, amount=1):
    profile = _current.get()
    if profile is not None:
        with _UPDATE:
            profile.counts[name] = profile.counts.get(name, 0) + amount


def gauges(values):
    profile = _current.get()
    if profile is not None:
        with _UPDATE:
            profile.gauges.update(values)


def profiled(name):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if _current.get() is not None:
                with stage(name):
                    return fn(*args, **kwargs)
            with capture() as profile:
                try:
                    with stage(name):
                        return fn(*args, **kwargs)
                finally:
                    log.info('visibility_performance %s', json.dumps(dict(
                        request=name, seconds=profile.stages, counts=profile.counts,
                        gauges=profile.gauges)))
        return wrapped
    return decorate
