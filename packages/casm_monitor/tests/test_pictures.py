"""Plots reach browsers as lossless WebP and everyone else as the saved PNG."""
import io

import numpy as np
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from PIL import Image

from casm_monitor.web import pictures

IMG = 'image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8'
DOWNLOAD = 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8'


def plot(mode='RGBA'):
    x = np.linspace(0, 60, 400)
    pixels = np.full((300, 400, 4), 255, np.uint8)
    pixels[(150 + 90*np.sin(x)).astype(int), np.arange(400), :3] = (20, 90, 160)
    pixels[:60, :, :2] = (np.arange(60)[:, None, None] * np.arange(400)[None, :, None] * (3, 7)) % 256
    if mode == 'transparent':
        pixels[200:, :200, 3] = 0
        pixels[200:, 200:, 3] = 120
    image = Image.fromarray(pixels)
    out = io.BytesIO()
    (image.convert(mode) if mode in ('RGB', 'P', 'L') else image).save(out, 'PNG')
    return out.getvalue()


def rgba(data):
    return np.asarray(Image.open(io.BytesIO(data)).convert('RGBA'))


@pytest.mark.parametrize('mode', ['RGBA', 'RGB', 'P', 'L', 'transparent'])
def test_webp_has_the_same_pixels_in_fewer_bytes(mode):
    png = plot(mode)
    webp = pictures.encode(png)
    assert webp is not None and len(webp) < len(png)
    np.testing.assert_array_equal(rgba(webp), rgba(png))


def test_what_cannot_be_encoded_stays_png():
    assert pictures.encode(b'\x89PNG\r\n\x1a\n' + b'x' * 9000) is None
    deep = io.BytesIO()
    Image.fromarray(np.arange(40000, dtype=np.uint16).reshape(200, 200)).save(deep, 'PNG')
    assert pictures.encode(deep.getvalue()) is None


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(pictures.PictureCompression, pictures=pictures.Pictures())
    png = plot()

    @app.get('/plot.png')
    def saved(request: Request):
        if request.headers.get('if-none-match') == '"abc"':
            return Response(status_code=304, headers={'ETag': '"abc"'})
        return Response(png, media_type='image/png', headers={'ETag': '"abc"', 'Cache-Control': 'max-age=86400'})

    @app.get('/broken.png')
    def broken():
        return Response(b'x' * 9000, media_type='image/png')

    @app.get('/data')
    def data():
        return {'ok': True}

    with TestClient(app) as opened:
        opened.png = png
        yield opened


def test_only_an_image_element_gets_webp(client):
    shown = client.get('/plot.png', headers={'Accept': IMG})
    assert shown.headers['content-type'] == 'image/webp'
    assert int(shown.headers['content-length']) == len(shown.content) < len(client.png)
    np.testing.assert_array_equal(rgba(shown.content), rgba(client.png))
    for headers in ({'Accept': DOWNLOAD}, {'Accept': '*/*'}, {'Accept': 'image/png,image/*'},
                    {'Accept': IMG, 'Range': 'bytes=0-'}):
        file = client.get('/plot.png', headers=headers)
        assert file.headers['content-type'] == 'image/png' and file.content == client.png
        assert file.headers['etag'] == '"abc"' and file.headers['vary'] == 'Accept'
    assert shown.headers['vary'] == 'Accept' and shown.headers['cache-control'] == 'max-age=86400'
    assert client.get('/broken.png', headers={'Accept': IMG}).content == b'x' * 9000
    assert client.get('/data', headers={'Accept': IMG}).json() == {'ok': True}


def test_saved_copies_are_checked_by_their_own_tag(client):
    tag = client.get('/plot.png', headers={'Accept': IMG}).headers['etag']
    assert tag == '"abc-webp"'
    again = client.get('/plot.png', headers={'Accept': IMG, 'If-None-Match': tag})
    assert again.status_code == 304 and again.headers['etag'] == tag
    # The WebP copy in a browser never answers for the file a download asks for.
    file = client.get('/plot.png', headers={'Accept': DOWNLOAD, 'If-None-Match': tag})
    assert file.status_code == 200 and file.content == client.png


def test_simultaneous_requests_share_one_encode_and_the_cache_is_bounded(monkeypatch):
    calls = []
    monkeypatch.setattr(pictures, 'encode', lambda png: calls.append(png) or b'w' * 60)
    kept = pictures.Pictures(limit=130)
    jobs = [kept.submit(b'one') for _ in range(5)]
    assert {id(j) for j in jobs} == {id(jobs[0])} and jobs[0].result() == b'w' * 60
    for name in (b'two', b'three', b'four'):
        kept.submit(name).result()
        wait_until(lambda: len(kept._sizes) == len(kept._jobs))
    assert calls == [b'one', b'two', b'three', b'four'] and len(kept._jobs) == 2


def wait_until(ready):
    import time
    end = time.monotonic() + 5
    while not ready() and time.monotonic() < end:
        time.sleep(.005)
    assert ready()
