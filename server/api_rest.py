"""
api_rest.py — Account & group management API (REST + JSON), used by BOTH
kinds of clients (WebSocket and HTTP) before/around chatting.
Owner: Zeina (additional features: registration/persistent storage + group chat)

  POST /api/register   {"username","password"} -> 201 {"token","username"}
  POST /api/login      {"username","password"} -> 200 {"token","username"}
  POST /api/logout                              -> 204
  GET  /api/me                                  -> 200 {"username"}
  GET  /api/users                               -> 200 [{"username","online"}]
  GET  /api/groups                              -> 200 [{"id","name","members"}]
  POST /api/groups     {"name","members":[..]}  -> 201 {group}
"""
from aiohttp import web

from . import auth
from .web_utils import HTTPFail, bearer_token, read_json, require_user

HIDDEN_PREFIX = "bench_"    # accounts created by tools/bench.py are hidden from the UI


async def register(request: web.Request) -> web.Response:
    data = await read_json(request)
    try:
        token = auth.register(request.app["db"], data.get("username"), data.get("password"))
    except auth.AuthError as e:
        raise HTTPFail(e.status, e.code, e.message)
    username = auth.normalize_username(data.get("username"))
    await request.app["hub"].users_changed()          # others see the new contact
    return web.json_response({"token": token, "username": username}, status=201)


async def login(request: web.Request) -> web.Response:
    data = await read_json(request)
    try:
        token = auth.login(request.app["db"], data.get("username"), data.get("password"))
    except auth.AuthError as e:
        raise HTTPFail(e.status, e.code, e.message)
    return web.json_response({"token": token, "username": auth.normalize_username(data.get("username"))})


async def logout(request: web.Request) -> web.Response:
    auth.logout(request.app["db"], bearer_token(request))
    return web.Response(status=204)


async def me(request: web.Request) -> web.Response:
    return web.json_response({"username": require_user(request)})


async def list_users(request: web.Request) -> web.Response:
    require_user(request)
    hub, db = request.app["hub"], request.app["db"]
    online = set(hub.online_users())
    users = [{"username": u, "online": u in online}
             for u in db.list_usernames() if not u.startswith(HIDDEN_PREFIX)]
    return web.json_response(users)


async def list_groups(request: web.Request) -> web.Response:
    user = require_user(request)
    return web.json_response(request.app["db"].groups_of(user))


async def create_group(request: web.Request) -> web.Response:
    user = require_user(request)
    db, hub = request.app["db"], request.app["hub"]
    data = await read_json(request)
    name = str(data.get("name") or "").strip()
    if not (1 <= len(name) <= 40):
        raise HTTPFail(400, "bad_name", "Group name must be 1-40 characters")
    members = data.get("members") or []
    if not isinstance(members, list):
        raise HTTPFail(400, "bad_members", "members must be a list of usernames")
    members = {auth.normalize_username(m) for m in members}
    unknown = [m for m in members if not db.user_exists(m)]
    if unknown:
        raise HTTPFail(404, "unknown_user", f"Unknown users: {', '.join(sorted(unknown))}")
    group = db.create_group(name, user, sorted(members))
    await hub.groups_changed(group["members"])        # members see the new group instantly
    return web.json_response(group, status=201)


def setup_routes(app: web.Application):
    app.router.add_post("/api/register", register)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_get("/api/me", me)
    app.router.add_get("/api/users", list_users)
    app.router.add_get("/api/groups", list_groups)
    app.router.add_post("/api/groups", create_group)
