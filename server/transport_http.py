"""
transport_http.py — Protocol B: a REST/JSON messaging API with HTTP long-polling.
Owner: Zidan (Protocol B)

How it differs from Protocol A (SCP/1 over WebSocket)
  * Stateless request/response: every request carries the token
    ("Authorization: Bearer <token>"). No socket stays open between requests.
  * Format = JSON bodies + HTTP methods + HTTP status codes
    (201 Created, 200 OK, 400/401/403/404 errors).
  * The server cannot "push": the client asks GET /api/updates and the server
    HOLDS the request open (up to 25 s) until something arrives = long-polling.

Endpoints
  POST /api/messages            body {"cid", "to": {"kind","id"}, "body"}
        -> 201 {"message": {...}}                       stored + delivered
        -> 200 {"message": {...}, "duplicate": true}    same cid sent again
  GET  /api/updates?after=<seq>&timeout=25&uv=&gv=&pv=
        -> 200 {"messages": [...], "online": [...], "versions": {...}}
        `after` = highest seq the client already has  -> instant sync after
        being offline, no loss.  uv/gv/pv = versions of the users / groups /
        presence lists the client already has: if they differ, the server
        answers immediately so the client can refresh.
"""
from aiohttp import web

from .hub import ChatError
from .web_utils import HTTPFail, read_json, require_user


async def post_message(request: web.Request) -> web.Response:
    hub = request.app["hub"]
    user = require_user(request)
    hub.touch_http(user)
    data = await read_json(request)
    try:
        msg, dup = await hub.submit(user, data.get("cid"), data.get("to"), data.get("body"))
    except ChatError as e:
        status = 403 if e.code == "not_member" else 404 if e.code == "unknown_user" else 400
        raise HTTPFail(status, e.code, e.message)
    if dup:
        return web.json_response({"message": msg, "duplicate": True}, status=200)
    return web.json_response({"message": msg, "duplicate": False}, status=201)


async def get_updates(request: web.Request) -> web.Response:
    hub, config = request.app["hub"], request.app["config"]
    user = require_user(request)
    hub.touch_http(user)
    q = request.query
    after = _int(q.get("after"), 0)
    timeout = min(max(_float(q.get("timeout"), config.long_poll_timeout), 0), config.long_poll_timeout)
    seen = {"users": _int(q.get("uv"), None), "groups": _int(q.get("gv"), None),
            "presence": _int(q.get("pv"), None)}

    messages = await hub.wait_for_updates(user, after, seen, timeout)

    hub.touch_http(user)               # still alive after waiting
    return web.json_response({
        "messages": messages,
        "online": hub.online_users(),
        "versions": dict(hub.versions),
    })


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def setup_routes(app: web.Application):
    app.router.add_post("/api/messages", post_message)
    app.router.add_get("/api/updates", get_updates)
