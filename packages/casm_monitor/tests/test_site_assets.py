from fastapi.testclient import TestClient

from casm_monitor.web.app import create_app


def test_telescope_photo_is_served_from_the_site_store(settings, store):
    assets = settings.store_root / "site_assets"
    assets.mkdir(parents=True)
    (assets / "telescope.jpg").write_bytes(b"\xff\xd8full")
    (assets / "telescope-440.jpg").write_bytes(b"\xff\xd8small")
    with TestClient(create_app(settings, read_only=True)) as client:
        full = client.get("/api/site/telescope-photo")
        thumbnail = client.get("/api/site/telescope-photo?size=thumbnail")
    assert full.status_code == 200 and full.content == b"\xff\xd8full"
    assert full.headers["content-type"] == "image/jpeg"
    assert thumbnail.status_code == 200 and thumbnail.content == b"\xff\xd8small"


def test_missing_or_unknown_photo_is_not_found(settings, store):
    with TestClient(create_app(settings, read_only=True)) as client:
        assert client.get("/api/site/telescope-photo").status_code == 404
        assert client.get("/api/site/telescope-photo?size=../monitor.sqlite").status_code == 404
