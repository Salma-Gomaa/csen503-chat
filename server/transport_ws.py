"""
transport_ws.py — Protocol A on the server: SCP/1 frames over a WebSocket.
Owner: Yara (Protocol A)

Life of one WebSocket connection (URL: ws://<laptop-ip>:8080/ws)
  1. Phone opens the socket (TCP handshake + HTTP "Upgrade: websocket").
  2. Phone sends   HELLO  (Token, Last-Seq)
     Server checks the token, answers WELCOME, then SYNC: every message the
     phone missed (seq > Last-Seq) as MSG frames, then SYNCED (Count).
  3. Phone sends   SEND (Msg-Id, To, body)   -> server stores it, answers
     ACK (Msg-Id, Seq) and pushes MSG to every recipient instantly.
  4. PING/PONG every 15 s measures round-trip time and detects dead links.
  5. Socket closes (BYE, tab closed, Wi-Fi lost...) -> `finally:` removes the
     client from the hub. Other clients are never affected.
"""
import logging
import time

from aiohttp import WSMsgType, web

from . import auth, scp
from .hub import ChatError

log = logging.getLogger("ws")


class WSClient:
    """One open WebSocket. The hub calls deliver()/send_presence()/send_update()."""

    def __init__(self, ws: web.WebSocketResponse, user: str, ip: str, metrics):
        self.ws, self.user, self.ip, self.metrics = ws, user, ip, metrics
        self.connected_at = time.time()
        self.frames_in = 0
        self.frames_out = 0

    async def send_frame(self, command: str, headers: dict | None = None, body: str = "") -> bool:
        """Encode + send one frame. Returns False instead of raising if the socket is dead."""
        if self.ws.closed:
            return False
        text = scp.encode(command, headers, body)
        try:
            await self.ws.send_str(text)
        except Exception:                 # ConnectionResetError, ClientConnectionResetError...
            return False
        self.frames_out += 1
        self.metrics.record_out("ws", len(text.encode("utf-8")))
        return True

    # --- interface used by the hub -------------------------------------------
    async def deliver(self, msg: dict) -> bool:
        return await self.send_frame("MSG", msg_headers(msg), msg["body"])

    async def send_presence(self, users: list[str]) -> bool:
        return await self.send_frame("PRESENCE", {"Online": ",".join(users)})

    async def send_update(self, what: str) -> bool:
        return await self.send_frame("UPDATE", {"What": what})

    async def close(self):
        if not self.ws.closed:
            await self.ws.close()

    def info(self) -> dict:
        return {"user": self.user, "ip": self.ip, "protocol": "SCP/1 over WebSocket",
                "connected_for_s": round(time.time() - self.connected_at, 1),
                "frames_in": self.frames_in, "frames_out": self.frames_out}


def msg_headers(msg: dict) -> dict:
    return {"Seq": msg["seq"], "Msg-Id": msg["cid"], "From": msg["from"],
            "To": scp.format_to(msg["to"]), "Ts": msg["ts"]}


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    app = request.app
    hub, db, metrics, config = app["hub"], app["db"], app["metrics"], app["config"]
    ws = web.WebSocketResponse(heartbeat=config.ws_heartbeat,
                               max_msg_size=config.ws_max_frame_bytes)
    await ws.prepare(request)
    ip = request.remote or "?"
    client: WSClient | None = None

    async def error(code: str, message: str, cid: str | None = None):
        """Send an ERROR frame directly on this socket (works before HELLO too)."""
        metrics.inc("protocol_errors")
        headers = {"Code": code}
        if cid:
            headers["Msg-Id"] = cid
        text = scp.encode("ERROR", headers, message)
        try:
            await ws.send_str(text)
            metrics.record_out("ws", len(text.encode("utf-8")))
        except Exception:
            pass

    try:
        async for raw in ws:
            if raw.type == WSMsgType.ERROR:
                log.warning("WS error from %s: %s", ip, ws.exception())
                break
            if raw.type != WSMsgType.TEXT:
                await error("bad_frame", "SCP/1 frames must be WebSocket TEXT frames")
                continue

            # ---- decode + validate encapsulation --------------------------
            try:
                frame = scp.decode(raw.data)
            except scp.ProtocolError as e:
                metrics.record_in("ws", len(raw.data.encode("utf-8")))
                await error("bad_frame", str(e))
                continue
            metrics.record_in("ws", len(raw.data.encode("utf-8")), is_msg=frame.command == "SEND")
            if client:
                client.frames_in += 1

            # ---- first frame must be HELLO --------------------------------
            if client is None:
                if frame.command != "HELLO":
                    await error("not_authenticated", "send HELLO with your Token first")
                    continue
                user = auth.user_for_token(db, frame.get("Token"))
                if not user:
                    await error("bad_token", "invalid or expired token, please log in again")
                    break                                  # close this socket
                client = WSClient(ws, user, ip, metrics)
                client.frames_in = 1
                # attach BEFORE syncing so no message can fall between the two
                await hub.attach_ws(client)
                await client.send_frame("WELCOME", {"User": user,
                                                    "Server-Time": int(time.time() * 1000)})
                await sync(client, hub, metrics, _int(frame.get("Last-Seq"), 0))
                await client.send_presence(hub.online_users())
                continue

            # ---- normal frames after HELLO --------------------------------
            if frame.command == "SEND":
                cid = frame.get("Msg-Id")
                try:
                    to = scp.parse_to(frame.get("To"))
                    msg, dup = await hub.submit(client.user, cid, to, frame.body)
                except (ChatError, scp.ProtocolError) as e:
                    await error(getattr(e, "code", "bad_frame"), str(e), cid)
                    continue
                await client.send_frame("ACK", {"Msg-Id": msg["cid"], "Seq": msg["seq"],
                                                "Ts": msg["ts"], "Duplicate": "yes" if dup else "no"})
            elif frame.command == "PING":
                await client.send_frame("PONG", {"Ts": frame.get("Ts", "")})
            elif frame.command == "BYE":
                break
            elif frame.command == "HELLO":
                await error("already_authenticated", "HELLO was already received")
            else:
                await error("bad_command", f"{frame.command} cannot be sent by a client")
    except Exception:
        # Anything unexpected on THIS socket is logged and contained here.
        log.exception("unexpected error on socket of %s", client.user if client else ip)
    finally:
        if client:
            await hub.detach_ws(client)
        if not ws.closed:
            await ws.close()
    return ws


async def sync(client: WSClient, hub, metrics, last_seq: int):
    """Send every message the client missed while offline, oldest first."""
    count = 0
    while True:
        batch = hub.messages_since(client.user, last_seq)
        for msg in batch:
            if not await client.deliver(msg):
                return
            last_seq = msg["seq"]
            count += 1
        if len(batch) < hub.config.sync_batch:
            break
    metrics.inc("synced_on_reconnect", count)
    await client.send_frame("SYNCED", {"Last-Seq": last_seq, "Count": count})


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
