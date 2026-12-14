"""API entry point. Also serves the web pages (same origin, so the session cookie just works)."""
from pathlib import Path

from fastapi import Depends, FastAPI, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from api import routes_auth, routes_monitors, routes_public
from api.pages import page
from core.config import settings
from core.db import get_db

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
