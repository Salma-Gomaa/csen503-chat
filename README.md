# Real-Time Chat - CSEN 503

## Team

- Salma: Server core and networking (hub, app wiring, LAN discovery, configuration)
- Yara: Protocol A (SCP/1 over WebSocket) and tests
- Zeina: Registration, database, group chat and phone UI
- Zidane: Protocol B (HTTP long-polling), server metrics and stats page, benchmarks

## 1. What the project is
- A real-time chat for our four phones on one hotspot: the laptop runs the server, the phones use a mobile web page (nothing to install).
- Two application-layer protocols run side by side: A, our own SCP/1 over WebSocket, and B, HTTP long-polling. Both use the same core, so A and B phones chat together.
- Additional features: registration with persistent SQLite storage, and group chat. Live metrics are at /stats.

## 2. How to run
- Python 3.10+, then once: `pip install -r requirements.txt`. Put the laptop and all phones on the same phone hotspot (university Wi-Fi often blocks device-to-device traffic).
- `python run_server.py` prints the phone URL (e.g. http://172.20.10.2:8080), a QR code and the /stats link. Scan, then register or log in.
- Options: `--port`, `--db` (a new file = empty start). Tests: `python tests/test_system.py`. Benchmark: `python tools/bench.py`.

## 3. Folder layout
- `server/`: app.py (wiring), hub.py (routing core), config.py, netinfo.py (LAN address, QR), web_utils.py; Protocol A in scp.py and transport_ws.py, Protocol B in transport_http.py; accounts and groups in api_rest.py, auth.py, database.py; metrics.py.
- `web/`: index.html, app.js, style.css, the transports (scp.js, transport-ws.js, transport-http.js) and stats.html. `tests/`, `tools/` (benchmark, PDF helper), `docs/` (this PDF, raw results).

## 4. Network, link and transport layer design
- Link and network: the hotspot's DHCP gives every device a private IPv4 address. The server binds to 0.0.0.0:8080 (all interfaces); 127.0.0.1 would only be reachable from the laptop.
- Discovery: netinfo.py "connects" a UDP socket to 8.8.8.8 (nothing is sent), so the OS picks the Wi-Fi interface, and reads its local address. It prints that URL and a QR code.
- Transport: both protocols run on TCP through aiohttp (asyncio), one task per connection, so a slow or silent phone never blocks the others.
- The hub is protocol-independent: each transport only translates to and from it.
- No loss: every message is stored in SQLite before delivery, and a reconnecting client asks for everything after its last seq.
- No duplication: each message carries a client id (cid / Msg-Id) that is reused on retries, and UNIQUE(sender, cid) stores it once.
- Fan-out runs in parallel (asyncio.gather), and a failed send closes only that socket. A vanished phone (airplane mode) is dropped by the WebSocket heartbeat (5 s) or 9 s after its last HTTP poll, so the count falls within about 10 s.

## 5. Protocol A: SCP/1 over WebSocket
- Our own text protocol; each frame is one WebSocket text frame on one long-lived TCP connection `ws://<ip>:8080/ws`.
- Format (like HTTP and SMTP): a start line `SCP/1 <COMMAND>`, `Name: value` headers, an empty line, then the body. Example: `SCP/1 SEND` / `Msg-Id: 6f1c…` / `To: user:zeina` / `Content-Length: 5` / empty line / `hello`.
- Phone to server: HELLO (Token, Last-Seq), SEND (Msg-Id, To), PING, BYE. Server to phone: WELCOME, MSG (Seq, Msg-Id, From, To, Ts), ACK, SYNCED, PRESENCE, UPDATE, PONG, ERROR (Code).
- Content-Length counts UTF-8 bytes, not characters (Arabic letters take 2, emoji 4). scp.py answers an unknown command, a missing or wrong Content-Length, or a line break in a header with ERROR, and the connection stays open.
- Flow: HELLO, WELCOME, missed MSGs, SYNCED; then each SEND gets an ACK and each recipient a MSG. Unacknowledged messages are resent with the same Msg-Id; PING/PONG measures RTT and detects a dead link, and the phone reconnects.

## 6. Protocol B: HTTP long-polling
- A stateless REST/JSON API: no socket stays open, and every request carries `Authorization: Bearer <token>`.
- Send: `POST /api/messages` with `{"cid", "to": {"kind", "id"}, "body"}`. Reply 201 (new, stored) or 200 with `"duplicate": true` (same cid again, not delivered twice). Errors: 400, 401, 403 (not a group member), 404 (unknown user).
- Receive: `GET /api/updates?after=<seq>`. HTTP cannot push, so the server holds the request up to 6 s until something arrives (hub.wait_for_updates waits on an asyncio.Event), answers with `{"messages", "online", "versions"}`, and the client asks again at once.
- `after=<seq>` returns everything missed, in order; list versions tell the client when to reload users and groups. A user counts as connected for 9 s after their last request.

## 7. Protocol A vs Protocol B: how they differ
| | A: SCP/1 over WebSocket | B: HTTP long-polling |
|---|---|---|
| Connection | one persistent WebSocket over TCP | a separate request each time (stateless) |
| Delivery | server pushes MSG | client pulls; the server holds the poll |
| Format | text frames: start line, headers, empty line, body | JSON bodies, HTTP methods and status codes |
| Login | Token header once, in HELLO | Bearer token on every request |
| Confirmation and duplicates | ACK; Msg-Id | 201 reply; cid (200 = duplicate) |
| Catching up | HELLO with Last-Seq, then MSGs and SYNCED | `after=<seq>` on the next poll |
| Dead links | PING/PONG and heartbeat | no poll for 9 s |
| Overhead | small frames after the handshake | full HTTP headers on every message |

- Trade-off: A is instant with less overhead; B works anywhere plain HTTP works but costs a request per batch. Measured: A averaged 1.79 ms and B 2.12 ms (section 10).

## 8. Additional feature 1: Registration and persistent storage
- What: each phone gets a fixed identity, and SQLite keeps every chat on the laptop's disk, so a server restart loses nothing.
- Register and login: usernames are 3 to 20 lowercase letters, digits or underscores, and passwords need at least 4 characters. A taken name is refused, and a wrong login gives the same error whether or not the user exists.
- Passwords are never stored: auth.py keeps only a salted PBKDF2-SHA256 hash (100,000 iterations).
- Login returns a random token sent with every request; tokens are stored, so phones stay logged in after a restart.
- Storage: one SQLite file, five tables (users, sessions, chat_groups, group_members, messages); each message gets a global seq.
- Full history on any device: a phone that logs in asks for everything after seq 0 and receives only what it may see (its own messages, its DMs and its groups).
- Known limits: no password reset, tokens never expire, login attempts are not limited, and plain HTTP means passwords cross the Wi-Fi unencrypted.

## 9. Additional feature 2: Group chat
- Creating: "+ New group" sends a name (1 to 40 characters) and a member list. Every member must be a registered user, and the creator is always added.
- Storage: one row per group, plus one row per (group, user) pair. That pair is the primary key, so nobody is in a group twice.
- Main design decision: a group message is stored once, then delivered in parallel to every member's connected phones on either protocol. Offline members get it when they reconnect, and a member on a new phone sees the full group history.
- Only members can post. New groups appear for their members at once, and users only see their own groups.
- Known limits: members are fixed at creation (no adding, removing, leaving, renaming or deleting), and two groups can share a name.

## 10. Performance evaluation
- Method (all three): tools/bench.py, server and clients on the same laptop (no Wi-Fi hop: this measures protocol and server cost), 7-8 character messages sent one at a time, latency = receive minus send time in one program (one clock). Raw output: docs/benchmark_results.md.

**Metric 1: protocol comparison (2 users, 100 messages per row)**

| Sender to recipient | avg ms | p95 ms |
|---|---|---|
| A to A | 1.79 | 2.44 |
| B to B | 2.12 | 3.09 |
| A to B | 2.22 | 2.71 |
| B to A | 1.87 | 2.30 |

- Why: the recipient's protocol decides. Pushing on an open WebSocket is about 0.3 ms faster than waking a held HTTP poll, building a full HTTP response and waiting for the next poll.

**Metric 2: scalability (one sender to a group of N clients on A, 30 messages per size; throughput = every client sends 10 at once)**

| Clients | fan-out avg ms | p95 ms | throughput msg/s |
|---|---|---|---|
| 2 | 1.76 | 2.19 | 468 |
| 5 | 1.94 | 2.54 | 560 |
| 10 | 2.33 | 3.70 | 529 |
| 25 | 2.77 | 3.24 | 476 |
| 50 | 3.66 | 4.15 | 396 |

- Why: with 25 times more clients the last member waits only about twice as long, because sends run in parallel. Throughput falls after 5 clients because each message is written to more members (at 50 clients, 396 msg/s is about 19,800 deliveries per second) on one event loop.

**Metric 3: additional feature, direct vs group message (A, 100 messages per row)**

| Message type | avg ms | p95 ms |
|---|---|---|
| Direct (2 users) | 1.82 | 2.21 |
| Group (4 members) | 1.95 | 2.27 |

- Why: a group message is stored once and pushed to the members in parallel, so it costs only about 0.13 ms more than a DM (the membership check and two more pushes).

## 11. Testing
- `tests/test_system.py` runs 22 end-to-end checks on a private server in about 5 s (22/22 pass): login rules, A-to-B and B-to-A messages with UTF-8 intact, DMs only to their recipient, group messages once to every member.
- Also: retries stored once, missed messages synced in order, a killed socket not disturbing others, malformed SCP/1 frames answered with ERROR, and 100 simultaneous messages from 10 clients all arriving.