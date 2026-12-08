"""
chat_client.py — Small Python clients that speak BOTH of our protocols.
Owner: Zidan (performance evaluation)

Used by tests/test_system.py and tools/bench.py to simulate many phones
from one laptop.
"""
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server import scp  # noqa: E402  (same codec as the server)


async def get_token(session: aiohttp.ClientSession, base: str, username: str, password: str) -> str:
    """Register the user, or log in if it already exists."""
    async with session.post(f"{base}/api/register", json={"username": username, "password": password}) as r:
        if r.status == 201:
            return (await r.json())["token"]
    async with session.post(f"{base}/api/login", json={"username": username, "password": password}) as r:
        r.raise_for_status()
        return (await r.json())["token"]


class ScpClient:
    """Protocol A client (SCP/1 over WebSocket)."""

    def __init__(self, session, base, token, name=""):
        self.session, self.base, self.token, self.name = session, base, token, name
        self.inbox: asyncio.Queue = asyncio.Queue()      # received MSG frames as dicts
        self.acks: dict[str, dict] = {}
        self.errors: list = []
        self.synced = asyncio.Event()
        self.last_seq = 0
        self.ws = None
        self._reader = None
        self._ack_waiters: dict[str, asyncio.Future] = {}
        self.recv_times: dict[str, float] = {}           # cid -> perf_counter on arrival

    async def connect(self, last_seq: int | None = None):
        url = self.base.replace("http", "ws", 1) + "/ws"
        self.ws = await self.session.ws_connect(url)
        self.synced.clear()
        await self.ws.send_str(scp.encode("HELLO", {"Token": self.token,
                                                    "Last-Seq": self.last_seq if last_seq is None else last_seq}))
        self._reader = asyncio.create_task(self._read())
        await asyncio.wait_for(self.synced.wait(), 10)

    async def _read(self):
        async for raw in self.ws:
            if raw.type != aiohttp.WSMsgType.TEXT:
                continue
            f = scp.decode(raw.data)
            if f.command == "MSG":
                msg = {"seq": int(f.get("Seq")), "cid": f.get("Msg-Id"), "from": f.get("From"),
                       "to": f.get("To"), "body": f.body}
                self.last_seq = max(self.last_seq, msg["seq"])
                self.recv_times[msg["cid"]] = time.perf_counter()
                self.inbox.put_nowait(msg)
            elif f.command == "ACK":
                info = {"seq": int(f.get("Seq")), "duplicate": f.get("Duplicate") == "yes"}
                self.acks[f.get("Msg-Id")] = info
                fut = self._ack_waiters.pop(f.get("Msg-Id"), None)
                if fut and not fut.done():
                    fut.set_result(info)
            elif f.command == "SYNCED":
                self.synced.set()
            elif f.command == "ERROR":
                self.errors.append((f.get("Code"), f.body))
                fut = self._ack_waiters.pop(f.get("Msg-Id") or "", None)
                if fut and not fut.done():
                    fut.set_exception(RuntimeError(f.body))

    async def send(self, to: str, body: str, cid: str | None = None, wait_ack=True) -> dict | None:
        """to = 'user:zeina' or 'group:1'"""
        cid = cid or uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        self._ack_waiters[cid] = fut
        await self.ws.send_str(scp.encode("SEND", {"Msg-Id": cid, "To": to}, body))
        if wait_ack:
            return await asyncio.wait_for(fut, 10)
        return None

    async def send_raw(self, text: str):
        await self.ws.send_str(text)

    async def close(self):
        if self.ws and not self.ws.closed:
            await self.ws.close()
        if self._reader:
            self._reader.cancel()


class HttpClient:
    """Protocol B client (REST + long-polling)."""

    def __init__(self, session, base, token, name=""):
        self.session, self.base, self.name = session, base, name
        self.headers = {"Authorization": f"Bearer {token}"}
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.last_seq = 0
        self.recv_times: dict[str, float] = {}
        self._task = None
        self.running = False

    async def start(self):
        self.running = True
        # first poll returns immediately (timeout=0) = initial sync
        await self._poll_once(timeout=0)
        self._task = asyncio.create_task(self._loop())

    async def _poll_once(self, timeout):
        async with self.session.get(f"{self.base}/api/updates",
                                    params={"after": self.last_seq, "timeout": timeout},
                                    headers=self.headers) as r:
            data = await r.json()
        now = time.perf_counter()
        for m in data["messages"]:
            if m["seq"] > self.last_seq:
                self.last_seq = m["seq"]
                self.recv_times[m["cid"]] = now
                self.inbox.put_nowait({**m, "to": f"{m['to']['kind']}:{m['to']['id']}"})

    async def _loop(self):
        while self.running:
            try:
                await self._poll_once(timeout=25)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(0.2)

    async def send(self, to: str, body: str, cid: str | None = None) -> dict:
        kind, _, ident = to.partition(":")
        cid = cid or uuid.uuid4().hex
        async with self.session.post(f"{self.base}/api/messages", headers=self.headers,
                                     json={"cid": cid, "to": {"kind": kind, "id": ident}, "body": body}) as r:
            data = await r.json()
            if r.status >= 400:
                raise RuntimeError(data)
            return {"seq": data["message"]["seq"], "duplicate": data["duplicate"], "status": r.status}

    async def create_group(self, name: str, members: list[str]) -> dict:
        async with self.session.post(f"{self.base}/api/groups", headers=self.headers,
                                     json={"name": name, "members": members}) as r:
            return await r.json()

    async def close(self):
        self.running = False
        if self._task:
            self._task.cancel()


async def drain(queue: asyncio.Queue, n: int, timeout: float = 5.0) -> list:
    """Wait until n items arrived (or timeout) and return them."""
    items = []
    deadline = time.monotonic() + timeout
    while len(items) < n:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            items.append(await asyncio.wait_for(queue.get(), left))
        except asyncio.TimeoutError:
            break
    return items


def jdump(x):
    return json.dumps(x, indent=2)
