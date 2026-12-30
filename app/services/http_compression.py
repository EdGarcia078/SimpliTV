"""Compress only read-only text responses. Streams never enter the gzip layer."""
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware


_TEXT_ROUTES = frozenset({
    "/", "/login", "/change-password", "/admin", "/service-worker.js",
    "/manifest.webmanifest", "/api/language", "/api/channels",
    "/api/admin/channels", "/api/admin/library", "/api/admin/library/browse",
    "/api/admin/library/folder",
})


def _accepts_gzip(value: str) -> bool:
    for entry in value.lower().split(","):
        encoding, _, quality = entry.strip().partition(";")
        if encoding.strip() == "gzip":
            if not quality:
                return True
            key, _, weight = quality.partition("=")
            try:
                return key.strip() == "q" and 0 < float(weight) <= 1
            except ValueError:
                return False
    return False


class TextCompression:
    def __init__(self, app):
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=1024, compresslevel=4)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET":
            return await self.app(scope, receive, send)
        path = scope["path"]
        text_asset = path.startswith("/static/") and path.endswith((".js", ".css"))
        if not (text_asset or path in _TEXT_ROUTES or path.startswith("/api/language/catalog/")):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        if "range" in headers:
            return await self.app(scope, receive, send)

        async def vary(message):
            if message["type"] == "http.response.start":
                response = MutableHeaders(scope=message)
                if "accept-encoding" not in response.get("vary", "").lower():
                    response.add_vary_header("Accept-Encoding")
                if "etag" in response and not response["etag"].startswith("W/"):
                    # The identity and gzip representations share a semantic validator.
                    response["etag"] = "W/" + response["etag"]
            await send(message)

        if _accepts_gzip(headers.get("accept-encoding", "")):
            return await self.compressed(scope, receive, vary)
        await self.app(scope, receive, vary)
