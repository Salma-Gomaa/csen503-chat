"""
database.py — Persistent storage with SQLite (built into Python, no install).
Owner: Zeina (additional features: registration + persistent storage + groups)

Tables
  users          username, salted password hash
  sessions       login tokens (so a phone stays logged in after a server restart)
  chat_groups    group chats (id, name, creator)
  group_members  which user is in which group
  messages       EVERY chat message. `seq` is a global, ever-increasing number.

Why `seq` matters (transport-layer guarantees):
  * Each client remembers the highest seq it has seen ("last_seq").
  * After being offline it asks "give me everything after last_seq"
    -> instant synchronisation, NO MESSAGE LOSS.
Why UNIQUE(sender, cid) matters:
  * `cid` is a random id the phone gives each message. If the phone re-sends
    the same message (e.g. it never got the ACK), the database refuses the
    second copy -> NO DUPLICATION.
"""
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username   TEXT PRIMARY KEY,
    pw_hash    BLOB NOT NULL,
    salt       BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    username   TEXT NOT NULL REFERENCES users(username),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_groups (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS group_members (
    group_id   INTEGER NOT NULL REFERENCES chat_groups(id),
    username   TEXT NOT NULL REFERENCES users(username),
    PRIMARY KEY (group_id, username)
);
CREATE TABLE IF NOT EXISTS messages (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,  -- global order of all messages
    cid      TEXT NOT NULL,                      -- client-generated message id
    sender   TEXT NOT NULL,
    to_kind  TEXT NOT NULL CHECK (to_kind IN ('user', 'group')),
    to_id    TEXT NOT NULL,                      -- username or group id (as text)
    body     TEXT NOT NULL,
    ts       INTEGER NOT NULL,                   -- server time in milliseconds
    UNIQUE (sender, cid)                         -- <- this line prevents duplicates
);
CREATE INDEX IF NOT EXISTS idx_messages_to ON messages(to_kind, to_id, seq);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender, seq);
"""


class Database:
    def __init__(self, path: str):
        # check_same_thread=False is safe: the whole server runs in ONE thread
        # (asyncio event loop), so only one query runs at a time.
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")   # faster, crash-safe writes
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------------ users
    def create_user(self, username: str, pw_hash: bytes, salt: bytes) -> bool:
        """Returns False if the username is already taken."""
        try:
            self.conn.execute(
                "INSERT INTO users(username, pw_hash, salt, created_at) VALUES (?,?,?,?)",
                (username, pw_hash, salt, time.time()))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def get_user(self, username: str):
        return self.conn.execute(
            "SELECT * FROM users WHERE username=?", (username,)).fetchone()

    def user_exists(self, username: str) -> bool:
        return self.get_user(username) is not None

    def list_usernames(self) -> list[str]:
        rows = self.conn.execute("SELECT username FROM users ORDER BY username").fetchall()
        return [r["username"] for r in rows]

    # --------------------------------------------------------------- sessions
    def create_session(self, token: str, username: str):
        self.conn.execute("INSERT INTO sessions(token, username, created_at) VALUES (?,?,?)",
                          (token, username, time.time()))
        self.conn.commit()

    def user_for_token(self, token: str) -> str | None:
        row = self.conn.execute("SELECT username FROM sessions WHERE token=?", (token,)).fetchone()
        return row["username"] if row else None

    def delete_session(self, token: str):
        self.conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        self.conn.commit()

    # ----------------------------------------------------------------- groups
    def create_group(self, name: str, creator: str, members: list[str]) -> dict:
        cur = self.conn.execute(
            "INSERT INTO chat_groups(name, created_by, created_at) VALUES (?,?,?)",
            (name, creator, time.time()))
        gid = cur.lastrowid
        for m in set(members) | {creator}:
            self.conn.execute("INSERT INTO group_members(group_id, username) VALUES (?,?)", (gid, m))
        self.conn.commit()
        return self.get_group(gid)

    def get_group(self, gid) -> dict | None:
        row = self.conn.execute("SELECT * FROM chat_groups WHERE id=?", (gid,)).fetchone()
        if not row:
            return None
        return {"id": row["id"], "name": row["name"], "created_by": row["created_by"],
                "members": self.group_members(row["id"])}

    def group_members(self, gid) -> list[str]:
        rows = self.conn.execute(
            "SELECT username FROM group_members WHERE group_id=? ORDER BY username", (gid,)).fetchall()
        return [r["username"] for r in rows]

    def groups_of(self, username: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT group_id FROM group_members WHERE username=? ORDER BY group_id",
            (username,)).fetchall()
        return [self.get_group(r["group_id"]) for r in rows]

    def is_member(self, gid, username: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM group_members WHERE group_id=? AND username=?",
            (gid, username)).fetchone() is not None

    # --------------------------------------------------------------- messages
    def insert_message(self, cid: str, sender: str, to_kind: str, to_id: str,
                       body: str) -> tuple[dict, bool]:
        """Store a message. Returns (message, duplicate).
        If (sender, cid) already exists we return the ORIGINAL message and
        duplicate=True — the caller then re-ACKs but does not deliver again."""
        try:
            cur = self.conn.execute(
                "INSERT INTO messages(cid, sender, to_kind, to_id, body, ts) VALUES (?,?,?,?,?,?)",
                (cid, sender, to_kind, str(to_id), body, int(time.time() * 1000)))
            self.conn.commit()
            return self.get_message(cur.lastrowid), False
        except sqlite3.IntegrityError:
            row = self.conn.execute(
                "SELECT * FROM messages WHERE sender=? AND cid=?", (sender, cid)).fetchone()
            return _row_to_msg(row), True

    def get_message(self, seq: int) -> dict:
        return _row_to_msg(self.conn.execute(
            "SELECT * FROM messages WHERE seq=?", (seq,)).fetchone())

    def messages_since(self, username: str, after_seq: int, limit: int = 500) -> list[dict]:
        """All messages this user is allowed to see with seq > after_seq:
        what they sent, DMs addressed to them, and messages of their groups."""
        rows = self.conn.execute(
            """
            SELECT * FROM messages
            WHERE seq > ?
              AND (sender = ?
                   OR (to_kind = 'user'  AND to_id = ?)
                   OR (to_kind = 'group' AND to_id IN (
                        SELECT CAST(group_id AS TEXT) FROM group_members WHERE username = ?)))
            ORDER BY seq
            LIMIT ?
            """,
            (after_seq, username, username, username, limit)).fetchall()
        return [_row_to_msg(r) for r in rows]

    def count_messages(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]


def _row_to_msg(row) -> dict:
    """Database row -> the internal message dict used everywhere in the server."""
    return {
        "seq": row["seq"],
        "cid": row["cid"],
        "from": row["sender"],
        "to": {"kind": row["to_kind"],
               "id": int(row["to_id"]) if row["to_kind"] == "group" else row["to_id"]},
        "body": row["body"],
        "ts": row["ts"],
    }
