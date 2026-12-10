"""
hub.py — The heart of the server: routes every message to the right people.
Owner: Salma (server core & networking)

The Hub is PROTOCOL-INDEPENDENT. It does not know SCP/1 or HTTP; it only
knows "users", "messages" and "connected clients". This is why a phone using
WebSocket (Protocol A) can chat with a phone using HTTP (Protocol B).

How each protocol plugs in
  * Protocol A (WebSocket): every open socket is a client object with
    deliver(msg), send_presence(users), send_update(what) and close().
    The hub keeps them in  ws_clients[username] = {client, client, ...}
    (a user may be connected from two devices at the same time).
  * Protocol B (HTTP long-poll): there is no open socket. The client waits
    in wait_for_updates(); the hub wakes it with an asyncio.Event when
    something new arrives for that user.

Guarantees implemented here (transport-layer checklist)
  * multiple simultaneous clients -> asyncio: one task per connection
  * bi-directional exchange       -> fan-out to every recipient's connections
  * no loss                       -> message is STORED (SQLite) before it is
                                     delivered; offline users get it on sync
  * no duplication                -> DB refuses a repeated (sender, cid)
  * graceful close                -> a failing client is removed; the error is
                                     caught so other clients are never affected
"""
import asyncio
import logging
import time
from collections import defaultdict

log = logging.getLogger("hub")


class ChatError(Exception):
    """An application-level error to report back to ONE client."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Hub:
    def __init__(self, db, metrics, config):
        self.db = db
        self.metrics = metrics
        self.config = config
        self.ws_clients: dict[str, set] = defaultdict(set)       # user -> live WS clients
        self.http_last_seen: dict[str, float] = {}               # user -> time of last poll
        self.waiters: dict[str, set[asyncio.Event]] = defaultdict(set)  # HTTP long-polls
        # version counters: HTTP clients compare them to know when to refresh lists
        self.versions = {"users": 0, "groups": 0, "presence": 0}
        self._last_online: tuple = ()

    # ================================================================ presence
    def online_users(self) -> list[str]:
        """Users with an open WebSocket OR an HTTP request in the last 9 s."""
        now = time.time()
        online = {u for u, s in self.ws_clients.items() if s}
        online |= {u for u, t in self.http_last_seen.items()
                   if now - t < self.config.http_presence_window}
        return sorted(online)

    def connection_summary(self) -> dict:
        now = time.time()
        ws_list = [c.info() for s in self.ws_clients.values() for c in s]
        http_users = sorted(u for u, t in self.http_last_seen.items()
                            if now - t < self.config.http_presence_window)
        return {
            "ws_connections": len(ws_list),
            "http_clients": len(http_users),
            "http_waiting_polls": sum(len(s) for s in self.waiters.values()),
            "ws_details": ws_list,
            "http_users": http_users,
        }

    async def check_presence(self):
        """If the set of online users changed, tell everybody."""
        online = tuple(self.online_users())
        if online == self._last_online:
            return
        self._last_online = online
        self.versions["presence"] += 1
        await self._broadcast(lambda c: c.send_presence(list(online)))
        self._wake_all()

    # ============================================================ connections
    async def attach_ws(self, client):
        self.ws_clients[client.user].add(client)
        self.metrics.inc("sockets_opened")
        log.info("WS connected: %s from %s (%d WS sockets total)",
                 client.user, client.ip, sum(len(s) for s in self.ws_clients.values()))
        await self.check_presence()

    async def detach_ws(self, client):
        """Called when a socket closes — cleanly OR abruptly. Never raises."""
        clients = self.ws_clients.get(client.user)
        if clients and client in clients:
            clients.discard(client)
            if not clients:
                del self.ws_clients[client.user]
            self.metrics.inc("sockets_closed")
            log.info("WS closed: %s from %s — other clients unaffected", client.user, client.ip)
        try:
            await self.check_presence()
        except Exception:                      # never let cleanup crash the server
            log.exception("presence update failed")

    def touch_http(self, user: str):
        """An HTTP client showed a sign of life (poll or POST)."""
        self.http_last_seen[user] = time.time()

    # =============================================================== messages
    def validate_recipient(self, sender: str, to: dict) -> dict:
        """Check the 'to' field and return it in canonical form."""
        if not isinstance(to, dict) or to.get("kind") not in ("user", "group"):
            raise ChatError("bad_recipient", "to.kind must be 'user' or 'group'")
        if to["kind"] == "user":
            name = str(to.get("id", "")).lower()
            if not self.db.user_exists(name):
                raise ChatError("unknown_user", f"No user called {name!r}")
            return {"kind": "user", "id": name}
        try:
            gid = int(to.get("id"))
        except (TypeError, ValueError):
            raise ChatError("bad_recipient", "group id must be a number")
        if not self.db.is_member(gid, sender):
            raise ChatError("not_member", "You are not a member of this group")
        return {"kind": "group", "id": gid}

    async def submit(self, sender: str, cid, to, body) -> tuple[dict, bool]:
        """A client sent a chat message. Store it, then deliver it.
        Returns (message, duplicate)."""
        started = time.perf_counter()
        cid = str(cid or "").strip()
        if not (1 <= len(cid) <= 64):
            raise ChatError("bad_cid", "every message needs a Msg-Id/cid (1-64 chars)")
        body = str(body if body is not None else "")
        if not body.strip():
            raise ChatError("empty", "message body is empty")
        if len(body) > self.config.max_body_chars:
            raise ChatError("too_long", f"message longer than {self.config.max_body_chars} chars")
        to = self.validate_recipient(sender, to)

        # 1) STORE first (durability -> no loss even if the recipient is offline)
        msg, duplicate = self.db.insert_message(cid, sender, to["kind"], to["id"], body)
        if duplicate:
            # Same message received twice (client retried). Do NOT deliver again.
            self.metrics.inc("duplicates_rejected")
            return msg, True

        # 2) DELIVER to everyone who is online right now
        self.metrics.inc("messages_stored")
        await self._fanout(msg)
        self.metrics.record_processing((time.perf_counter() - started) * 1000)
        return msg, False

    def recipients_of(self, msg: dict) -> set[str]:
        """Who should see this message? (sender's other devices included)"""
        if msg["to"]["kind"] == "user":
            return {msg["from"], msg["to"]["id"]}
        return set(self.db.group_members(msg["to"]["id"]))

    async def _fanout(self, msg: dict):
        users = self.recipients_of(msg)
        targets = [c for u in users for c in list(self.ws_clients.get(u, ()))]
        # send to all WS clients IN PARALLEL: one slow phone cannot delay the others
        results = await asyncio.gather(*(c.deliver(msg) for c in targets), return_exceptions=True)
        for client, ok in zip(targets, results):
            if ok is True:
                self.metrics.inc("messages_delivered")
            else:
                # the socket died while we were sending -> close & forget it
                self.metrics.inc("send_failures")
                asyncio.ensure_future(client.close())
        for u in users:                          # wake HTTP long-polls
            self._wake(u)

    def messages_since(self, user: str, after: int, limit: int | None = None) -> list[dict]:
        return self.db.messages_since(user, after, limit or self.config.sync_batch)

    # ======================================================= HTTP long-polling
    async def wait_for_updates(self, user: str, after: int, versions_seen: dict,
                               timeout: float) -> list[dict]:
        """Hold an HTTP request open until there is something new for `user`
        (a message, or a change in users / groups / presence) or the timeout."""
        event = asyncio.Event()
        self.waiters[user].add(event)            # register BEFORE checking -> no race
        try:
            msgs = self.messages_since(user, after)
            if msgs or self._versions_changed(versions_seen):
                return msgs
            try:
                await asyncio.wait_for(event.wait(), timeout)
            except asyncio.TimeoutError:
                pass
            return self.messages_since(user, after)
        finally:
            self.waiters[user].discard(event)
            if not self.waiters[user]:
                del self.waiters[user]

    def _versions_changed(self, seen: dict) -> bool:
        return any(seen.get(k) is not None and seen.get(k) != v for k, v in self.versions.items())

    def _wake(self, user: str):
        for ev in list(self.waiters.get(user, ())):
            ev.set()

    def _wake_all(self):
        for user in list(self.waiters):
            self._wake(user)

    # ================================================= users / groups changed
    async def users_changed(self):
        """A new user registered -> everybody refreshes their contact list."""
        self.versions["users"] += 1
        await self._broadcast(lambda c: c.send_update("users"))
        self._wake_all()

    async def groups_changed(self, members: list[str]):
        """A group was created -> its members refresh their group list."""
        self.versions["groups"] += 1
        targets = [c for u in members for c in list(self.ws_clients.get(u, ()))]
        await asyncio.gather(*(c.send_update("groups") for c in targets), return_exceptions=True)
        for u in members:
            self._wake(u)

    async def _broadcast(self, make_coro):
        targets = [c for s in list(self.ws_clients.values()) for c in list(s)]
        await asyncio.gather(*(make_coro(c) for c in targets), return_exceptions=True)

    # ========================================================== background job
    async def background_loop(self):
        """Runs forever: updates presence (HTTP users who stopped polling go
        offline) and prints a stats line in the terminal."""
        last_log = 0.0
        while True:
            await asyncio.sleep(2)
            try:
                await self.check_presence()
                if time.time() - last_log >= self.config.stats_log_every:
                    last_log = time.time()
                    log.info(self.metrics.one_line(self))
            except Exception:
                log.exception("background loop error (ignored)")
