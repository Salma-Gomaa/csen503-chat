"""
auth.py — User registration, login and login tokens.
Owner: Zeina (additional feature: user registration + persistent storage)

* Passwords are NEVER stored in plain text. We store PBKDF2-SHA256(password,
  salt) with 100 000 iterations — a slow hash so stolen hashes are hard to crack.
* After register/login the server gives the phone a random token
  (secrets.token_urlsafe). The phone sends this token with every request
  (HTTP: "Authorization: Bearer <token>", SCP: "Token:" header in HELLO).
* Tokens are saved in the database, so users stay logged in even if the
  server restarts.
"""
import hashlib
import hmac
import re
import secrets

from .database import Database

USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")
MIN_PASSWORD = 4
_ITERATIONS = 100_000


class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)


def normalize_username(username) -> str:
    return str(username or "").strip().lower()


def register(db: Database, username, password) -> str:
    """Create a new account and return a login token."""
    username = normalize_username(username)
    password = str(password or "")
    if not USERNAME_RE.match(username):
        raise AuthError("bad_username", "Username: 3-20 characters, letters/digits/_ only")
    if len(password) < MIN_PASSWORD:
        raise AuthError("bad_password", f"Password must be at least {MIN_PASSWORD} characters")
    salt = secrets.token_bytes(16)
    if not db.create_user(username, _hash(password, salt), salt):
        raise AuthError("username_taken", "This username is already registered", 409)
    return _new_token(db, username)


def login(db: Database, username, password) -> str:
    """Check the password and return a new login token."""
    username = normalize_username(username)
    row = db.get_user(username)
    # hmac.compare_digest = constant-time comparison (avoids timing attacks)
    if row is None or not hmac.compare_digest(_hash(str(password or ""), row["salt"]), row["pw_hash"]):
        raise AuthError("bad_credentials", "Wrong username or password", 401)
    return _new_token(db, username)


def user_for_token(db: Database, token) -> str | None:
    if not token:
        return None
    return db.user_for_token(str(token))


def logout(db: Database, token):
    if token:
        db.delete_session(str(token))


def _new_token(db: Database, username: str) -> str:
    token = secrets.token_urlsafe(24)
    db.create_session(token, username)
    return token
