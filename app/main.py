from contextlib import asynccontextmanager
import re
from typing import Optional

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.encoders import jsonable_encoder
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from sqlmodel import Session, select

from app.api.deps import get_current_user_optional
from app.api.router import api_router
from app.core.config import settings
from app.core.request_security import (
    REQUEST_BODY_TOO_LARGE, UNSAFE_METHODS, RequestBodyLimitMiddleware,
    is_cross_site_browser_request,
)
from app.db.session import create_db_and_tables, engine, get_session
from app.models.user import User
from app.services.admin_setup import issue_admin_setup_code, pending_admin
from app.services.appearance import (
    PWA_ICON_SIZES, InstallationAppearance, load_appearance, render_pwa_icon,
)
from app.services.channel import channel_engine
from app.services.client_assets import STATIC_DIR, appearance_wire, client_page, static_cache_control
from app.services.languages import Message, current_language, exception_detail
from app.services.http_compression import TextCompression
from app.services.pwa import service_worker_script, web_app_manifest
from app.services.runtime_version import runtime_version
from app.services.scanner import scan_library
from app.services.watcher import media_watcher


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize persistent state, channel state and the live library watcher."""
    create_db_and_tables()
    with Session(engine) as session:
        load_appearance(session)
        await scan_library(session)
        await channel_engine.initialize(session)
        issue_admin_setup_code(session)

    media_watcher.start()
    try:
        yield
    finally:
        await media_watcher.stop()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Private television for local media files.",
    lifespan=lifespan,
    docs_url="/docs" if settings.ENABLE_API_DOCS else None,
    redoc_url="/redoc" if settings.ENABLE_API_DOCS else None,
    openapi_url="/openapi.json" if settings.ENABLE_API_DOCS else None,
)

app.add_middleware(TextCompression)


def language_error(status_code: int, detail, headers=None):
    content = {"detail": detail}
    if isinstance(detail, (Message, list)):
        with Session(engine) as session:
            language = current_language(session)
        headers = {**(headers or {}), "Content-Language": language.pack.code}
    if isinstance(detail, Message):
        content = {
            "detail": detail.render(language),
            "code": detail.key,
            "params": detail.arguments(language),
        }
    elif isinstance(detail, list) and language.pack.code != "en":
        content["detail"] = [validation_message(item, language) for item in detail]
    return JSONResponse(jsonable_encoder(content), status_code=status_code, headers=headers)


def validation_message(item, language):
    if not isinstance(item, dict) or "msg" not in item or "type" not in item:
        return item
    context = item.get("ctx", {})
    error = context.get("error")
    if isinstance(error, ValueError) and isinstance(detail := exception_detail(error), Message):
        message = detail.render(language)
    else:
        code = item["type"]
        key = f"validation.{code}"
        if key not in language.pack.catalog[0]:
            key = "validation.invalid"
        message = language.text(key, **context)
    return {**item, "msg": message}


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return await run_in_threadpool(language_error, 422, exc.errors())


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if exc.status_code in (204, 304):
        return Response(status_code=exc.status_code, headers=exc.headers)
    return await run_in_threadpool(language_error, exc.status_code, exc.detail, exc.headers)

allowed_hosts = [host.strip() for host in settings.ALLOWED_HOSTS.split(",") if host.strip()]
if allowed_hosts:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

# SimpliTV's browser client and API are intentionally same-origin. No permissive
# CORS middleware is installed: another website must not be able to make
# credentialed API requests to a private SimpliTV instance.

# API routes
app.include_router(api_router)

# Mount only the explicit static directory; project files, .git, the database and
# media remain outside this mount and cannot be fetched as arbitrary static files.
static_dir = STATIC_DIR
app.mount("/static", StaticFiles(directory=static_dir), name="static")


def _apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "; ".join(
            [
                "default-src 'self'",
                "script-src 'self'",
                "style-src 'self' 'unsafe-inline'",
                "img-src 'self' data:",
                "media-src 'self' blob:",
                "connect-src 'self'",
                "font-src 'self'",
                "object-src 'none'",
                "base-uri 'none'",
                "form-action 'self'",
                "frame-ancestors 'none'",
            ]
        ),
    )
    if settings.ENABLE_HSTS:
        # HSTS is opt-in because plain HTTP on a private LAN is an officially
        # supported SimpliTV deployment mode.
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000"
        )
    return response


# Keep the security policy outside the body reader so it decorates 413 responses.
app.add_middleware(RequestBodyLimitMiddleware)


@app.middleware("http")
async def security_policy(request: Request, call_next):
    """Apply browser defenses, basic request limits and same-origin CSRF checks."""
    if request.method.upper() in UNSAFE_METHODS:
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_size = int(content_length)
            except ValueError:
                return _apply_security_headers(
                    JSONResponse(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        content={"detail": "Invalid Content-Length."},
                    )
                )
            if declared_size < 0 or declared_size > settings.MAX_REQUEST_BODY_BYTES:
                return _apply_security_headers(
                    JSONResponse(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        content={"detail": REQUEST_BODY_TOO_LARGE},
                    )
                )

        if is_cross_site_browser_request(request):
            return _apply_security_headers(
                JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "Cross-site request rejected."},
                )
            )

    response = await call_next(request)

    # Use the ASGI scope path rather than reconstructing request.url. Besides being
    # cheaper, this avoids letting a malformed/hostile Host header influence path
    # decisions in framework versions affected by URL reconstruction bugs.
    request_path = str(request.scope.get("path") or "")

    # Private API responses should not be retained by intermediary/browser caches
    # unless an endpoint already chose a stricter/specialized policy.
    if request_path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")

    if request_path.startswith("/static/") and response.status_code == 200:
        response.headers["Cache-Control"] = static_cache_control(
            request_path, request.query_params.get("v")
        )

    return _apply_security_headers(response)


@app.get("/manifest.webmanifest", include_in_schema=False)
def serve_web_app_manifest(db: Session = Depends(get_session)):
    """Serve fresh PWA install metadata without persisting private state."""
    return JSONResponse(
        web_app_manifest(*load_appearance(db), language=current_language(db)),
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache, max-age=0, must-revalidate"},
    )


@app.get("/service-worker.js", include_in_schema=False)
def serve_service_worker():
    """Serve the root-scoped, deployment-aware PWA service worker."""
    return Response(
        service_worker_script(),
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-store",
            "Service-Worker-Allowed": "/",
        },
    )


@app.get("/api/health", tags=["Health"], summary="Health check")
def health_check():
    """Minimal health/deployment identity used by the client version watcher."""
    return JSONResponse(
        {
            "status": "online",
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "deployment_id": runtime_version.deployment_id,
            "asset_version": runtime_version.asset_version,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/appearance", include_in_schema=False)
def get_public_appearance(request: Request, db: Session = Depends(get_session)):
    """Return only the branding already visible on the sign-in page."""
    snapshot = appearance_wire(*load_appearance(db))
    headers = {"Cache-Control": "no-store", "ETag": snapshot.etag}
    validators = request.headers.get("if-none-match", "").split(",")
    if any(tag.strip().removeprefix("W/") in ("*", snapshot.etag) for tag in validators):
        return Response(status_code=304, headers=headers)
    return Response(snapshot.body, media_type="application/json", headers=headers)


@app.get("/appearance/logo/{digest}.webp", include_in_schema=False)
def serve_appearance_logo(digest: str, db: Session = Depends(get_session)):
    logo = find_appearance_logo(digest, db)
    return appearance_image(logo, "image/webp")


@app.get("/appearance/icons/v1/{digest}/{variant}.png", include_in_schema=False)
def serve_pwa_icon(digest: str, variant: str, db: Session = Depends(get_session)):
    logo = find_appearance_logo(digest, db) if variant in PWA_ICON_SIZES else None
    return appearance_image(render_pwa_icon(logo, variant) if logo else None, "image/png")


def find_appearance_logo(digest: str, db: Session) -> bytes | None:
    if re.fullmatch(r"[0-9a-f]{64}", digest):
        return db.exec(select(InstallationAppearance.logo).where(
            InstallationAppearance.id == 1, InstallationAppearance.logo_hash == digest,
        )).first()
    return None


def appearance_image(content: bytes | None, media_type: str) -> Response:
    if content:
        return Response(
            content, media_type=media_type,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )
    return Response(status_code=404, headers={"Cache-Control": "no-store"})


@app.get("/login", include_in_schema=False)
def serve_login(
    user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_session),
):
    """Serve the login page or continue an already authenticated session."""
    if user:
        if user.role == "admin":
            return RedirectResponse(url="/admin")
        return RedirectResponse(url="/")
    return client_page("login.html", *load_appearance(db), initial_setup=pending_admin(db) is not None,
                       language=current_language(db))


@app.get("/change-password", include_in_schema=False)
def serve_required_password_change(
    user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_session),
):
    """Serve the browser setup form while the initial administrator is pending."""
    if user:
        return RedirectResponse(url="/admin" if user.role == "admin" else "/")
    if pending_admin(db) is None:
        return RedirectResponse(url="/login")
    return client_page("change-password.html", *load_appearance(db), language=current_language(db))


@app.get("/admin", include_in_schema=False)
def serve_admin(
    user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_session),
):
    """Serve the Admin panel for authenticated administrators."""
    if not user:
        return RedirectResponse(url="/login?next=/admin")
    if user.must_change_password:
        return RedirectResponse(url="/change-password")
    if user.role != "admin":
        return RedirectResponse(url="/")
    return client_page("admin.html", *load_appearance(db), language=current_language(db))


@app.get("/", include_in_schema=False)
def serve_index(
    user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_session),
):
    """Serve the SimpliTV web player for authenticated users."""
    if not user:
        return RedirectResponse(url="/login")
    if user.must_change_password:
        return RedirectResponse(url="/change-password")
    return client_page("index.html", *load_appearance(db), language=current_language(db))
