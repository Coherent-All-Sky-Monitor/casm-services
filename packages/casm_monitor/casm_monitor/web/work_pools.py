"""Bounded process-wide thread pools for visibility display work.

``read`` serves published-shard row reads; ``array`` serves display rendering
(per-antenna spectra, image tiles, response compression). Request threads
submit and wait. A pool task never waits on its own pool: a nested call from
a worker runs inline, so a saturated pool cannot deadlock on its own queue.
A size of 1 runs every task inline in the calling thread (serial path), as
does a call with a single item.

The pools are shared by all requests, so pooled tiles or reads in flight never
exceed the pool size, whatever the number of viewers. Only single-item calls
add to that, one task per calling request thread.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
import os
import threading


def _size(name, default):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        value = default
    return max(1, min(32, value))


CPUS = os.cpu_count() or 1
# Shard-row reads are many microsecond syscalls; each GIL handoff costs more
# than the work, so threads read a native day slower than one thread. Serial
# by default; the pool remains for hosts or formats where reads scale.
READ_WORKERS = _size('CASM_MONITOR_VIS_READ_WORKERS', 1)
# Native tiles release the GIL in WebP, NumPy and zlib. Each in-flight native
# day tile adds ~65 MB of transient memory, which glibc keeps resident as
# free heap after the render. 12 renders 24 tiles in two rounds; 16 is no
# faster, as the remaining Python work contends for the GIL.
ARRAY_WORKERS = _size('CASM_MONITOR_ARRAY_WORKERS', min(12, CPUS))

_POOLS = {}
_LOCK = threading.Lock()
_LOCAL = threading.local()


def workers(kind):
    return READ_WORKERS if kind == 'read' else ARRAY_WORKERS


def _mark(kind):
    _LOCAL.kind = kind


def _pool(kind, size):
    with _LOCK:
        pool = _POOLS.get((kind, size))
        if pool is None:
            pool = ThreadPoolExecutor(size, thread_name_prefix=f'casm-{kind}',
                                      initializer=_mark, initargs=(kind,))
            _POOLS[(kind, size)] = pool
        return pool


class Pending:
    """Ordered results of submitted tasks.

    ``cancel`` drops tasks not yet started and waits for running ones, so no
    task of a failed request outlives it (as with the serial loop).
    """

    def __init__(self, futures=None, values=None):
        self.futures, self.values = futures, values

    def results(self):
        if self.futures is None:
            return self.values
        try:
            return [future.result() for future in self.futures]
        except BaseException:
            self.cancel()
            raise

    def cancel(self):
        futures = self.futures or ()
        for future in futures:
            future.cancel()
        # Workers never wait on a request thread, so this wait cannot deadlock.
        wait(futures)


def submit_ordered(kind, fn, items):
    """Start ``fn(x)`` for each item on the ``kind`` pool; see :func:`ordered_map`.

    Without a pool (size 1, one item, or a call from this pool's own worker)
    the tasks run here, before returning.
    """
    items = list(items)
    size = workers(kind)
    if size <= 1 or len(items) <= 1 or getattr(_LOCAL, 'kind', None) == kind:
        return Pending(values=[fn(item) for item in items])
    pool = _pool(kind, size)
    return Pending(futures=[pool.submit(copy_context().run, fn, item) for item in items])


def ordered_map(kind, fn, items):
    """``[fn(x) for x in items]`` on the ``kind`` pool, in input order.

    Each task runs in a copy of the caller's context, so request profiling
    sees worker stages and counts. The first error in input order is raised,
    as in the serial loop, after queued tasks are cancelled and running ones
    have finished.
    """
    return submit_ordered(kind, fn, items).results()
