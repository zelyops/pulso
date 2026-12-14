"""Serves the HTML pages with versioned asset URLs (cache busting).

Every /static/x.js or /static/x.css link gets ?v=<hash of the static files>. When a deploy
changes any JS or CSS, the hash changes, so browsers and Cloudflare fetch the new files
instead of serving an old cached copy.
"""
import hashlib
import re
from functools import cache
from pathlib import Path

from fastapi.responses import HTMLResponse

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ASSET_LINK = re.compile(r'(/static/[\w.-]+\.(?:js|css))(?=")')


def compute_asset_version(static_dir: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(static_dir.rglob("*")):
        if path.is_file():
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


def add_versions(html: str, version: str) -> str:
    return ASSET_LINK.sub(rf"\1?v={version}", html)


@cache  # files only change on deploy, and a deploy restarts the container
def render(name: str) -> str:
    version = compute_asset_version(WEB_DIR / "static")
    return add_versions((WEB_DIR / name).read_text(encoding="utf-8"), version)


def page(name: str) -> HTMLResponse:
    # no-cache: the browser always re-checks the HTML, so it learns about new asset versions
    return HTMLResponse(render(name), headers={"Cache-Control": "no-cache"})
