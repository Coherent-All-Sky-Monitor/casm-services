import gzip

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from casm_monitor.web.compression import TextCompression, static_file


def test_text_compression_preserves_binary_and_existing_gzip():
    app = FastAPI()
    app.add_middleware(TextCompression)
    raw = b'{"data":"' + b'abc123' * 2000 + b'"}'

    @app.get('/plain')
    def plain():
        return Response(raw, media_type='application/json')

    @app.get('/encoded')
    def encoded():
        return Response(gzip.compress(raw), media_type='application/json', headers={'Content-Encoding':'gzip'})

    @app.get('/plot.png')
    def binary():
        return Response(raw, media_type='image/png')

    @app.get('/small')
    def small():
        return {'ok':True}

    with TestClient(app) as client:
        response = client.get('/plain', headers={'Accept-Encoding':'gzip'})
        assert response.content == raw
        assert response.headers['content-encoding'] == 'gzip'
        assert int(response.headers['content-length']) < len(raw)/10
        assert 'Accept-Encoding' in response.headers['vary']
        for encoding in ('identity', 'gzip;q=0'):
            response = client.get('/plain', headers={'Accept-Encoding':encoding})
            assert response.content == raw and 'content-encoding' not in response.headers
            assert 'Accept-Encoding' in response.headers['vary']
        assert client.get('/encoded').content == raw
        assert 'content-encoding' not in client.get('/plot.png').headers
        assert 'content-encoding' not in client.get('/small').headers
        assert 'content-encoding' not in client.get('/plain', headers={'Range':'bytes=0-100'}).headers


def test_saved_float_movies_compress_losslessly_without_compressing_other_binary():
    app = FastAPI()
    app.add_middleware(TextCompression)
    raw = bytes(range(256)) * 100

    @app.get('/api/science/array/playback-chunk')
    @app.get('/api/snap-workspace/spectra-playback-frames')
    @app.get('/other-binary')
    def movie():
        return Response(raw, media_type='application/octet-stream',
                        headers={'Cache-Control': 'private, max-age=86400'})

    with TestClient(app) as client:
        for path in ('/api/science/array/playback-chunk', '/api/snap-workspace/spectra-playback-frames'):
            response = client.get(path, headers={'Accept-Encoding': 'gzip'})
            assert response.content == raw
            assert response.headers['content-encoding'] == 'gzip'
            assert int(response.headers['content-length']) < len(raw)
            assert response.headers['cache-control'] == 'private, max-age=86400'
            for encoding in ('identity', 'gzip;q=0'):
                response = client.get(path, headers={'Accept-Encoding': encoding})
                assert response.content == raw and 'content-encoding' not in response.headers
                assert 'Accept-Encoding' in response.headers['vary']
        assert 'content-encoding' not in client.get('/other-binary').headers


def test_page_files_use_the_copies_compressed_at_build_time(tmp_path):
    app = FastAPI()
    app.add_middleware(TextCompression)
    script = b'console.log("page");' * 500
    (tmp_path / 'page.js').write_bytes(script)
    (tmp_path / 'page.js.gz').write_bytes(gzip.compress(script, 9))
    (tmp_path / 'page.js.br').write_bytes(b'brotli bytes')
    (tmp_path / 'plain.js').write_bytes(script)

    @app.get('/{name}')
    def file(request: Request, name: str):
        return static_file(request, tmp_path / name, {'Cache-Control': 'no-cache'})

    with TestClient(app) as client:
        def raw(name, coding, **headers):
            with client.stream('GET', f'/{name}', headers={'Accept-Encoding': coding, **headers}) as reply:
                return reply.headers, b''.join(reply.iter_raw())

        headers, body = raw('page.js', 'gzip, deflate, br, zstd')
        assert body == b'brotli bytes' and headers['content-encoding'] == 'br'
        assert 'javascript' in headers['content-type'] and headers['cache-control'] == 'no-cache'
        assert headers['vary'] == 'Accept-Encoding'
        headers, body = raw('page.js', 'gzip, br;q=0')
        assert headers['content-encoding'] == 'gzip' and gzip.decompress(body) == script
        assert len(body) == (tmp_path / 'page.js.gz').stat().st_size
        for headers, body in (raw('page.js', 'identity'), raw('page.js', 'br', Range='bytes=0-99999')):
            assert 'content-encoding' not in headers and body == script
        # A build without copies is still compressed on request.
        headers, body = raw('plain.js', 'gzip, br')
        assert headers['content-encoding'] == 'gzip' and gzip.decompress(body) == script
