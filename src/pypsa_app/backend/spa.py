"""Serving the built frontend: the app shell, its assets and the SPA fallback."""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

from pypsa_app.backend.__version__ import __version__

# The built frontend, when one has been built into the package.
SPA_DIR = Path(__file__).parent / "static" / "app"
SPA_INDEX = SPA_DIR / "index.html"

BUILD_COMMAND = "cd frontend/app && npm install && npm run build"


def missing_build_response() -> HTMLResponse:
    """What a source checkout that never built the frontend gets instead of the app.

    Installs from a wheel ship the build as package data, so this only ever
    fires for developers.
    """
    return HTMLResponse(
        "<!doctype html>\n"
        "<html><head><title>PyPSA App - frontend not built</title></head>\n"
        "<body>\n"
        f"<h1>PyPSA Web App API {__version__}</h1>\n"
        "<p>The frontend has not been built in this checkout. Build it once:</p>\n"
        f"<pre><code>{BUILD_COMMAND}</code></pre>\n"
        "<p>then refresh this page. The API is up: "
        '<a href="/docs">/docs</a>.</p>\n'
        "</body></html>\n",
        status_code=503,
    )


SPA_EXCLUDED_PREFIXES = (
    "api/",
    "docs",
    "redoc",
    "health",
    "metrics",
    "openapi.json",
    "assets/",
)


def add_spa_routes(app: FastAPI) -> None:
    """Serve the built frontend.

    Existence is checked per request rather than at startup, and StaticFiles
    reads from disk each time, so a build appearing mid-run and a rebuild over
    an existing one are both served without a restart.
    """

    @app.get("/")
    def root() -> Response:
        if SPA_INDEX.exists():
            return FileResponse(SPA_INDEX)
        return missing_build_response()

    app.mount(
        "/assets",
        StaticFiles(directory=SPA_DIR / "assets", check_dir=False),
        name="spa-assets",
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_catch_all(full_path: str) -> Response:
        """SPA fallback: client-side routes get index.html, real files get served."""
        if full_path.startswith(SPA_EXCLUDED_PREFIXES):
            raise HTTPException(status_code=404)
        candidate = (SPA_DIR / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(SPA_DIR.resolve()):
            return FileResponse(candidate)
        if not SPA_INDEX.exists():
            return missing_build_response()
        return FileResponse(SPA_INDEX)
