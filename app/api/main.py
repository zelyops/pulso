"""API entry point. Also serves the web pages (same origin, so the session cookie just works)."""
import logging
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from api import routes_auth, routes_monitors, routes_public
from api.pages import page
from core.config import settings
from core.db import get_db
from core.logging import setup_logging

setup_logging()
log = logging.getLogger("pulso.api")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

is_prod = settings.environment == "prod"
app = FastAPI(
    title="Pulso",
    docs_url=None if is_prod else "/docs",
    redoc_url=None,
    openapi_url=None if is_prod else "/openapi.json",
)

# Session cookie signed with SECRET_KEY: the browser cannot tamper with it
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="pulso_session",
    max_age=60 * 60 * 24 * 7,  # 7 days
    same_site="lax",
    https_only=settings.environment == "prod",  # HTTPS-only in production
)



@app.middleware("http")
async def log_requests(request: Request, call_next):
    """One structured log line per request, with an id that is also returned to the client."""
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    path = request.url.path  # no query string: it could contain secrets
    # Skip static files and successful health checks (Docker calls /health every 10 s)
    if not path.startswith("/static/") and not (path == "/health" and response.status_code == 200):
        log.info("%s %s %s", request.method, path, response.status_code, extra={
            "event": "request", "request_id": request_id, "method": request.method, "path": path,
            "status": response.status_code, "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        })
    return response


app.include_router(routes_auth.router)
app.include_router(routes_monitors.router)
app.include_router(routes_public.router)
app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")


@app.get("/health")
def health(response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    """Returns 200 only if the API and the database respond. Used by Docker, Cloudflare and the probes."""
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "error", "db": "down"}
    return {"status": "ok", "db": "up"}


# --- Web pages ---------------------------------------------------------------

@app.get("/", include_in_schema=False)
def home() -> RedirectResponse:
    return RedirectResponse("/dashboard")


@app.get("/login", include_in_schema=False)
def login_page() -> HTMLResponse:
    return page("login.html")


@app.get("/dashboard", include_in_schema=False)
def dashboard_page() -> HTMLResponse:
    return page("dashboard.html")


@app.get("/s/{slug}", include_in_schema=False)
def status_page(slug: str) -> HTMLResponse:
    # The page reads the slug from its own URL and calls /public/status/{slug}
    return page("status.html")
