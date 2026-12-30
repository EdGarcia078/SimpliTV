from hashlib import sha256

from app.db.session import _ensure_query_indexes
from app.services.client_assets import ASSET_VERSIONS, STATIC_DIR, _asset_versions, with_asset_version


def test_only_changed_resource_gets_new_url(tmp_path):
    (tmp_path / "js").mkdir()
    for name in ("player.js", "admin.js"):
        (tmp_path / "js" / name).write_bytes(b"first")
    before = _asset_versions(tmp_path)
    (tmp_path / "js/admin.js").write_bytes(b"second")
    after = _asset_versions(tmp_path)
    assert before["/static/js/player.js"] == after["/static/js/player.js"]
    assert before["/static/js/admin.js"] != after["/static/js/admin.js"]
    for url, digest in ASSET_VERSIONS.items():
        assert digest == sha256((STATIC_DIR / url.removeprefix("/static/")).read_bytes()).hexdigest()[:20]


def test_gzip_preserves_content_and_excludes_ranges(client):
    url = with_asset_version("/static/js/player.js")
    metadata = client.get("/api/language")
    catalog = "/api/language/catalog/" + metadata.json()["catalog"]
    for path in (url, "/", "/admin", catalog, "/service-worker.js"):
        plain = client.get(path, headers={"Accept-Encoding": "gzip;q=0"})
        encoded = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert plain.status_code == encoded.status_code == 200
        assert "content-encoding" not in plain.headers
        assert encoded.headers.get("content-encoding") == "gzip", path
        assert "Accept-Encoding" in encoded.headers["vary"]
        assert encoded.content == plain.content
        assert encoded.headers["cache-control"] == plain.headers["cache-control"]
    partial = client.get(url, headers={"Accept-Encoding": "gzip", "Range": "bytes=0-2047"})
    assert partial.status_code == 206
    assert "content-encoding" not in partial.headers
    assert partial.content == (STATIC_DIR / "js/player.js").read_bytes()[:2048]
    stale = client.get("/static/js/player.js?v=" + ASSET_VERSIONS["/static/js/admin.js"])
    assert "immutable" not in stale.headers["cache-control"]


def test_upgrade_indexes_preserve_order_without_temporary_sort(test_db):
    bind = test_db.get_bind()
    for _ in range(2):
        _ensure_query_indexes(bind)
    with bind.connect() as conn:
        for clause, index in (("", "ix_library_order"), ("WHERE channel_id=1", "ix_library_folder")):
            plan = conn.exec_driver_sql(
                f"EXPLAIN QUERY PLAN SELECT * FROM media_items {clause} "
                "ORDER BY media_title,season_number,episode_number,id LIMIT 50"
            ).all()
            assert index in str(plan)
            assert "TEMP B-TREE" not in str(plan)


def test_streams_and_security_routes_bypass_compression():
    import asyncio
    from app.services.http_compression import TextCompression

    async def endpoint(scope, receive, send):
        assert send is original_send

    async def original_send(message):
        raise AssertionError("Unexpected body")

    async def check():
        app = TextCompression(endpoint)
        for path in ("/api/channels/1/events", "/api/auth/access-events",
                     "/api/channels/catalog-events", "/api/stream/1",
                     "/api/admin/dashboard/audience-events", "/api/auth/me"):
            await app({"type": "http", "path": path, "method": "GET",
                       "headers": [(b"accept-encoding", b"gzip")]}, None, original_send)

    asyncio.run(check())
