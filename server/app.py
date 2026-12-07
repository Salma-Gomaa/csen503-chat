"""
app.py — Builds the aiohttp web application and plugs all modules together.
Owner: Salma (server core & networking)

    phone browser ──HTTP GET /──────────────► static files (web/)
                  ──WebSocket /ws (SCP/1)───► transport_ws  ─┐
                  ──HTTP /api/messages,─────► transport_http ┼─► Hub ─► Database
                    /api/updates (long-poll)                 │     (SQLite)
                  ──HTTP /api/register...───► api_rest ──────┘
    /stats page   ──HTTP /api/stats─────────► metrics
"""
import asyncio
import contextlib
import logging
import warnings
from pathlib import Path

from aiohttp import web

from . import api_rest, metrics as metrics_mod, transport_http
from .config import Config
from .database import Database
from .hub import Hub
from .metrics import Metrics
from .transport_ws import ws_handler
from .web_utils import HTTPFail, json_error

# We use simple string keys like app["hub"] to keep the code easy to read.
warnings.filterwarnings("ignore", message=".*web.AppKey.*")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
log = logging.getLogger("app")


@web.middleware
async def errors_and_metrics(request: web.Request, handler):
    """Runs around EVERY HTTP request:
    * turns HTTPFail / unexpected crashes into clean JSON errors
    * counts HTTP bytes in/out for the statistics page
    * tells phones not to cache our JS/HTML (so updates show immediately)"""
    is_api = request.path.startswith("/api/") and request.path != "/api/stats"
    try:
        response = await handler(request)
    except HTTPFail as e:
        response = e.response
    except web.HTTPException:
        raise                                    # 404 etc. handled by aiohttp
    except Exception:
        log.exception("unhandled error in %s %s", request.method, request.path)
        response = json_error(500, "server_error", "Internal server error")
    if is_api:
        m = request.app["metrics"]
        m.record_in("http", request.content_length or 0,
                    is_msg=request.path == "/api/messages" and request.method == "POST")
        body = getattr(response, "body", None)
        m.record_out("http", len(body) if isinstance(body, (bytes, bytearray)) else 0)
    if not request.path.startswith("/ws"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


async def index(request):
    return web.FileResponse(WEB_DIR / "index.html")


async def stats_page(request):
    return web.FileResponse(WEB_DIR / "stats.html")


async def health(request):
    return web.json_response({"ok": True})


def create_app(config: Config | None = None) -> web.Application:
    config = config or Config()
    app = web.Application(middlewares=[errors_and_metrics])
    app["config"] = config
    app["db"] = Database(config.db_path)
    app["metrics"] = Metrics()
    app["hub"] = Hub(app["db"], app["metrics"], config)

    # --- routes --------------------------------------------------------------
    app.router.add_get("/", index)
    app.router.add_get("/stats", stats_page)
    app.router.add_get("/api/health", health)
    app.router.add_get("/ws", ws_handler)            # Protocol A
    transport_http.setup_routes(app)                 # Protocol B
    api_rest.setup_routes(app)                       # accounts + groups
    metrics_mod.setup_routes(app)                    # /api/stats
    app.router.add_static("/static/", WEB_DIR)       # JS / CSS files

    # --- start / stop hooks -------------------------------------------------
    async def on_startup(app):
        app["bg_task"] = asyncio.create_task(app["hub"].background_loop())

    async def on_shutdown(app):
        # close every open WebSocket politely when Ctrl+C is pressed
        for clients in list(app["hub"].ws_clients.values()):
            for c in list(clients):
                await c.close()

    async def on_cleanup(app):
        app["bg_task"].cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await app["bg_task"]
        app["db"].close()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    app.on_cleanup.append(on_cleanup)
    return app
