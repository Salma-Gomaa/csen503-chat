"""
web_utils.py — Small helpers shared by the HTTP handlers.
Owner: Salma (server core)
"""
import json

from aiohttp import web

from . import auth


def json_error(status: int, code: str, message: str) -> web.Response:
    """Every HTTP error has the same JSON shape: {"error": {"code", "message"}}"""
    return web.json_response({"error": {"code": code, "message": message}}, status=status)


class HTTPFail(Exception):
    """Raise inside a handler to return a JSON error response."""
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.response = json_error(status, code, message)


def bearer_token(request: web.Request) -> str | None:
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[len("Bearer "):].strip()
    return None


def require_user(request: web.Request) -> str:
    """Return the logged-in username or raise 401."""
    user = auth.user_for_token(request.app["db"], bearer_token(request))
    if not user:
        raise HTTPFail(401, "bad_token", "Missing or invalid token — please log in again")
    return user


async def read_json(request: web.Request) -> dict:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise HTTPFail(400, "bad_json", "Request body must be valid JSON")
    if not isinstance(data, dict):
        raise HTTPFail(400, "bad_json", "Request body must be a JSON object")
    return data
