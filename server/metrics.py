"""
metrics.py — Real-time statistics for monitoring and debugging.
Owner: Zidan (monitoring + Protocol B + performance evaluation)

What we measure (shown live at http://<laptop-ip>:8080/stats and as JSON at
/api/stats, and printed in the terminal every 15 s):
  * active connections (WebSocket clients and HTTP long-poll clients)
  * messages per second and bytes per second, per protocol, IN and OUT
  * totals: messages, duplicates rejected, protocol errors, closed sockets
  * server processing time of a message (receive -> stored -> delivered)
"""
import time
from collections import defaultdict, deque

PROTOCOLS = ("ws", "http")
RATE_WINDOW = 10.0   # seconds used to compute "per second" rates


class Metrics:
    def __init__(self):
        self.started = time.time()
        self.counters = defaultdict(int)                 # name -> total
        self.bytes_in = {p: 0 for p in PROTOCOLS}
        self.bytes_out = {p: 0 for p in PROTOCOLS}
        self.msgs_in = {p: 0 for p in PROTOCOLS}         # chat messages received
        self._events = deque(maxlen=200_000)             # (time, proto, dir, bytes, is_msg)
        self.processing_ms = deque(maxlen=1000)          # recent processing times

    # --- recording --------------------------------------------------------
    def record_in(self, proto: str, nbytes: int, is_msg: bool = False):
        self.bytes_in[proto] += nbytes
        if is_msg:
            self.msgs_in[proto] += 1
        self._events.append((time.time(), proto, "in", nbytes, is_msg))

    def record_out(self, proto: str, nbytes: int):
        self.bytes_out[proto] += nbytes
        self._events.append((time.time(), proto, "out", nbytes, False))

    def inc(self, name: str, n: int = 1):
        self.counters[name] += n

    def record_processing(self, ms: float):
        self.processing_ms.append(ms)

    # --- reporting ----------------------------------------------------------
    def rates(self) -> dict:
        """Bytes/s and messages/s over the last RATE_WINDOW seconds."""
        now = time.time()
        cutoff = now - RATE_WINDOW
        while self._events and self._events[0][0] < now - 60:   # forget old events
            self._events.popleft()
        out = {p: {"bytes_in_per_s": 0.0, "bytes_out_per_s": 0.0, "msgs_in_per_s": 0.0}
               for p in PROTOCOLS}
        for t, proto, direction, nbytes, is_msg in self._events:
            if t < cutoff:
                continue
            r = out[proto]
            if direction == "in":
                r["bytes_in_per_s"] += nbytes
                r["msgs_in_per_s"] += 1 if is_msg else 0
            else:
                r["bytes_out_per_s"] += nbytes
        for r in out.values():
            for k in r:
                r[k] = round(r[k] / RATE_WINDOW, 2)
        return out

    def snapshot(self, hub) -> dict:
        """Everything as one JSON-friendly dict (used by /api/stats)."""
        proc = list(self.processing_ms)
        return {
            "uptime_s": round(time.time() - self.started, 1),
            "connections": hub.connection_summary(),
            "online_users": hub.online_users(),
            "totals": {
                "messages_stored": self.counters["messages_stored"],
                "messages_delivered": self.counters["messages_delivered"],
                "duplicates_rejected": self.counters["duplicates_rejected"],
                "synced_on_reconnect": self.counters["synced_on_reconnect"],
                "protocol_errors": self.counters["protocol_errors"],
                "sockets_opened": self.counters["sockets_opened"],
                "sockets_closed": self.counters["sockets_closed"],
                "send_failures": self.counters["send_failures"],
            },
            "bytes": {"in": dict(self.bytes_in), "out": dict(self.bytes_out)},
            "messages_in_by_protocol": dict(self.msgs_in),
            "rates": self.rates(),
            "processing_ms": {
                "avg": round(sum(proc) / len(proc), 3) if proc else 0,
                "max": round(max(proc), 3) if proc else 0,
                "samples": len(proc),
            },
        }

    def one_line(self, hub) -> str:
        """Short summary printed in the terminal."""
        c = hub.connection_summary()
        r = self.rates()
        return (f"[stats] ws={c['ws_connections']} http={c['http_clients']} "
                f"online={len(hub.online_users())} msgs={self.counters['messages_stored']} "
                f"dups_rejected={self.counters['duplicates_rejected']} "
                f"in={r['ws']['msgs_in_per_s'] + r['http']['msgs_in_per_s']:.2f} msg/s "
                f"closed={self.counters['sockets_closed']}")


# --- HTTP endpoint ------------------------------------------------------------
async def stats_handler(request):
    """GET /api/stats -> live metrics as JSON (the /stats page polls this every second)."""
    from aiohttp import web
    app = request.app
    data = app["metrics"].snapshot(app["hub"])
    data["messages_in_database"] = app["db"].count_messages()
    return web.json_response(data)


def setup_routes(app):
    app.router.add_get("/api/stats", stats_handler)
