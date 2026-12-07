"""
config.py — All tunable settings of the server in ONE place.
Owner: Salma (server core & networking)

Why a separate file?  So nobody has to hunt through the code for "magic
numbers".  If the TA asks "what port do you use?" or "how long does a
long-poll wait?", the answer is here.
"""
from dataclasses import dataclass


@dataclass
class Config:
    # --- Network / link layer -------------------------------------------
    # 0.0.0.0 = listen on EVERY network interface of the laptop (Wi-Fi,
    # Ethernet, hotspot...). If we used 127.0.0.1 only the laptop itself
    # could connect and the phones could not.
    host: str = "0.0.0.0"
    port: int = 8080

    # --- Storage ----------------------------------------------------------
    db_path: str = "chat.db"          # SQLite file (created automatically)

    # --- Protocol B (HTTP long-polling) -------------------------------------
    long_poll_timeout: float = 25.0   # seconds the server holds an empty poll
    http_presence_window: float = 35.0  # HTTP user counts as "online" this long after a poll

    # --- Protocol A (WebSocket / SCP) ---------------------------------------
    ws_heartbeat: float = 20.0        # aiohttp sends a WebSocket ping every N s;
                                      # a dead phone (no pong) is closed automatically
    ws_max_frame_bytes: int = 64 * 1024

    # --- Application rules --------------------------------------------------
    max_body_chars: int = 2000        # longest chat message accepted
    sync_batch: int = 500             # messages per batch when re-syncing a client

    # --- Monitoring ---------------------------------------------------------
    stats_log_every: float = 15.0     # print a stats line in the terminal every N s
