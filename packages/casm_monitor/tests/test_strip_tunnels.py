"""Extra loopback tunnels: the identity route and the strip CORS rule, through the full app."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from casm_monitor.web import loopback_cors
from casm_monitor.web.app import create_app
from casm_monitor.web.movie_transport import IMMUTABLE
from tests.test_visibility_strips import get, native, table  # noqa: F401  (native is a fixture)

ALLOWED = ['http://127.0.0.1:8061', 'http://localhost:8061', 'http://127.0.0.1:18062', 'http://localhost:5173']
REFUSED = ['https://127.0.0.1:8061', 'http://127.0.0.1', 'http://localhost', 'http://evil.example:8061',
           'http://127.0.0.1.evil.example:8061', 'http://localhost:8061.evil.example', 'http://localhost.evil.example:8061',
           'http://[::1]:8061', 'http://127.0.0.2:8061', 'http://LOCALHOST:8061', 'null', 'http://127.0.0.1:8061/',
           'http://user@127.0.0.1:8061', ' http://127.0.0.1:8061']


@pytest.fixture
def client(native, settings, monkeypatch):
    monkeypatch.delenv('CASM_MONITOR_WORKSPACE', raising=False)
    with TestClient(create_app(settings, read_only=True)) as c:
        yield c


def vary(r):
    return [v.strip() for v in r.headers.get('vary', '').split(',') if v.strip()]


def test_identity_route_reports_one_random_id_per_process_never_cached(client):
    first, second = client.get('/api/instance'), client.get('/api/instance')
    assert first.status_code == 200 and first.json() == second.json() == {'instance': loopback_cors.INSTANCE_ID}
    assert re.fullmatch(r'[0-9a-f]{32}', loopback_cors.INSTANCE_ID)
    assert first.headers['cache-control'] == 'no-store'
    assert 'access-control-allow-origin' not in first.headers  # same-origin read: no Origin header
    assert 'Origin' in vary(first)
    r = client.get('/api/instance', headers={'Origin': 'http://127.0.0.1:18062'})
    assert r.headers['access-control-allow-origin'] == 'http://127.0.0.1:18062'
    assert 'access-control-allow-credentials' not in r.headers


@pytest.mark.parametrize('origin', ALLOWED)
def test_strip_replies_echo_a_loopback_origin_and_keep_their_caching(client, origin):
    url = table(client)['chunks'][-1]['url']
    r = get(client, url, 'amp', headers={'Origin': origin, 'Accept-Encoding': 'gzip'})
    assert r.status_code == 200
    assert r.headers['access-control-allow-origin'] == origin
    assert 'access-control-allow-credentials' not in r.headers
    assert vary(r) == ['Accept-Encoding', 'Origin']
    assert r.headers['cache-control'] == IMMUTABLE
    assert r.headers['content-encoding'] == 'gzip' and int(r.headers['content-length']) > 0
    tag = r.headers['etag']
    # Revalidation answers 304 under the same rule, readable cross-origin.
    again = get(client, url, 'amp', headers={'Origin': origin, 'If-None-Match': tag})
    assert again.status_code == 304
    assert again.headers['access-control-allow-origin'] == origin and again.headers['etag'] == tag
    assert vary(again) == ['Accept-Encoding', 'Origin'] and again.headers['cache-control'] == IMMUTABLE
    # Without gzip the reply still names both.
    plain = get(client, url, 'amp', headers={'Origin': origin, 'Accept-Encoding': 'identity'})
    assert plain.status_code == 200 and 'content-encoding' not in plain.headers
    assert vary(plain) == ['Accept-Encoding', 'Origin'] and plain.headers['access-control-allow-origin'] == origin


def test_joined_strip_replies_echo_a_loopback_origin(client):
    q = dict(parse_qsl(urlsplit(table(client)['chunks'][-1]['url']).query))
    part = ','.join(q.pop(k) for k in ('bucket', 't0', 't1', 'v'))
    url = '/api/science/array/strip-group?' + urlencode(dict(q, encoding='amp', part=part))
    r = client.get(url, headers={'Origin': 'http://127.0.0.1:18062'})
    assert r.status_code == 200 and r.headers['access-control-allow-origin'] == 'http://127.0.0.1:18062'
    assert 'access-control-allow-origin' not in client.get(url, headers={'Origin': 'http://example.org'}).headers


@pytest.mark.parametrize('origin', REFUSED)
def test_other_origins_get_no_cors_header(client, origin):
    url = table(client)['chunks'][-1]['url']
    r = get(client, url, 'amp', headers={'Origin': origin})
    assert r.status_code == 200 and 'access-control-allow-origin' not in r.headers
    assert vary(r) == ['Accept-Encoding', 'Origin']
    assert 'access-control-allow-origin' not in client.get('/api/instance', headers={'Origin': origin}).headers


def test_same_origin_strip_reads_are_unchanged_apart_from_vary(client):
    url = table(client)['chunks'][-1]['url']
    r = get(client, url, 'amp')
    assert r.status_code == 200 and 'access-control-allow-origin' not in r.headers
    assert vary(r) == ['Accept-Encoding', 'Origin'] and r.headers['cache-control'] == IMMUTABLE


def test_refusals_from_the_strip_route_are_readable_cross_origin(client):
    """A 400, 409 or 410 from an extra port reaches the page as a status, not a network error."""
    origin = 'http://localhost:18063'
    m = table(client)
    url = m['chunks'][-1]['url']
    bad = client.get(re.sub(r'&v=[^&]+', '&v=0000', url) + '&encoding=amp', headers={'Origin': origin})
    old = client.get('/api/science/array/strip?inputs=2&encoding=amp', headers={'Origin': origin})
    for r in (bad, old):
        assert r.status_code in (400, 409) and r.headers['access-control-allow-origin'] == origin
        assert 'Origin' in vary(r)


def test_only_get_is_allowed_and_no_preflight_is_answered(client):
    url = table(client)['chunks'][-1]['url'] + '&encoding=amp'
    origin = 'http://127.0.0.1:18062'
    preflight = client.options(url, headers={'Origin': origin, 'Access-Control-Request-Method': 'GET'})
    assert 'access-control-allow-origin' not in preflight.headers
    assert 'access-control-allow-methods' not in preflight.headers
    head = client.head(url, headers={'Origin': origin})
    assert 'access-control-allow-origin' not in head.headers


@pytest.mark.parametrize('path', ['/api/science/array/strips?inputs=2,8,18&mode=cross&reference_input=8',
                                  '/api/science/array?resolution=full&statistic=latest&mode=auto&images=none',
                                  '/api/health', '/api/status', '/', '/vis', '/api/science/array/history?resolution=full',
                                  '/api/science/array/strip/extra', '/api/instance/'])
def test_no_other_route_gains_cors(client, path):
    r = client.get(path, headers={'Origin': 'http://127.0.0.1:18062'})
    assert 'access-control-allow-origin' not in r.headers
    assert 'Origin' not in vary(r)


def test_playback_chunks_gain_no_cors(client):
    m = client.get('/api/science/array/playback', params=dict(inputs='2,8,18', mode='cross', reference_input=8,
                                                               resolution='full', window_hours=1)).json()
    r = client.get(m['chunks'][-1]['url'] + '&encoding=complex', headers={'Origin': 'http://127.0.0.1:18062'})
    assert r.status_code == 200 and 'access-control-allow-origin' not in r.headers and 'Origin' not in vary(r)


def test_hover_strips_get_no_cors_header(client):
    """The page reads hover values from its own origin only."""
    url = table(client)['chunks'][-1]['url']
    r = get(client, url, 'hover', headers={'Origin': 'http://127.0.0.1:18062'}, pair=0, view='amp')
    assert r.status_code == 200 and 'access-control-allow-origin' not in r.headers
    assert 'Origin' in vary(r)


def test_two_origin_headers_get_no_cors_header(client):
    url = table(client)['chunks'][-1]['url'] + '&encoding=amp'
    r = client.get(url, headers=[('Origin', 'http://127.0.0.1:18062'), ('Origin', 'http://localhost:18063')])
    assert r.status_code == 200 and 'access-control-allow-origin' not in r.headers


def test_a_server_error_on_an_extra_port_is_readable_unless_unhandled(native, settings, monkeypatch):
    """An HTTPException 5xx keeps the CORS header (the page sees its status and keeps
    the port); Starlette's reply to an unhandled exception has none (the page sees a
    network error, counted as a port fault)."""
    from casm_monitor.web import visibility_playback
    from fastapi import HTTPException
    monkeypatch.delenv('CASM_MONITOR_WORKSPACE', raising=False)
    origin = 'http://127.0.0.1:18062'
    with TestClient(create_app(settings, read_only=True), raise_server_exceptions=False) as c:
        url = table(c)['chunks'][-1]['url']

        def busy(self, *a, **k):
            raise HTTPException(503, 'Busy')
        monkeypatch.setattr(visibility_playback.PlaybackStore, 'wire', busy)
        r = get(c, url, 'amp', headers={'Origin': origin, 'Accept-Encoding': 'gzip'})
        assert r.status_code == 503 and r.headers['access-control-allow-origin'] == origin

        def broken(self, *a, **k):
            raise RuntimeError('bug')
        monkeypatch.setattr(visibility_playback.PlaybackStore, 'wire', broken)
        r = get(c, url, 'amp', headers={'Origin': origin, 'Accept-Encoding': 'gzip'})
        assert r.status_code == 500 and 'access-control-allow-origin' not in r.headers


def test_strip_requests_hold_at_most_4_pool_threads_and_start_at_most_2_cube_reads(native, settings, monkeypatch):
    """Concurrent cold strips: the strip routes never hold more than STRIP_THREADS of
    the shared worker pool, and at most STRIP_READS cube reads run; requests for a
    read in flight wait for it without a read slot."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from casm_monitor.web import visibility_playback, visibility_strips
    monkeypatch.delenv('CASM_MONITOR_WORKSPACE', raising=False)
    lock, now = threading.Lock(), {'threads': 0, 'reads': 0}
    peak = {'threads': 0, 'reads': 0}

    def count(key, delta):
        with lock:
            now[key] += delta
            peak[key] = max(peak[key], now[key])
    read_cube, reply = visibility_playback.PlaybackStore._read_cube, None

    def slow_read(self, spec):
        count('reads', 1)
        try:
            time.sleep(0.05)
            return read_cube(self, spec)
        finally:
            count('reads', -1)
    monkeypatch.setattr(visibility_playback.PlaybackStore, '_read_cube', slow_read)
    with TestClient(create_app(settings, read_only=True)) as c:
        chunks = table(c)['chunks']
        original = visibility_playback.PlaybackStore.wire

        def counted_wire(self, *a, **k):
            count('threads', 1)
            try:
                time.sleep(0.02)
                return original(self, *a, **k)
            finally:
                count('threads', -1)
        monkeypatch.setattr(visibility_playback.PlaybackStore, 'wire', counted_wire)
        # Every chunk three times (single-flight waiters), in 40 parallel requests.
        urls = [ch['url'] for ch in chunks] * 3
        with ThreadPoolExecutor(40) as pool:
            replies = list(pool.map(lambda u: get(c, u, 'amp', headers={'Accept-Encoding': 'gzip'}), urls))
    assert all(r.status_code == 200 for r in replies)
    assert len(chunks) > 4
    assert 1 <= peak['threads'] <= 4, peak
    assert 1 <= peak['reads'] <= 2, peak
    assert visibility_strips.STRIP_THREADS == 4 and visibility_strips.STRIP_READS == 2
