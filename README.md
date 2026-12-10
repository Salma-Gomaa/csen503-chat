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

<<<<<<< HEAD
<!-- Yara: in README.md, replace the text UNDER each heading below with the text under the same heading here. Do not change the heading lines themselves. -->
=======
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
>>>>>>> origin/main
## 5. Protocol A: SCP/1 over WebSocket
- Our own text protocol; each frame is one WebSocket text frame on one long-lived TCP connection (ws://<ip>:8080/ws).
- Format (like HTTP and SMTP): a start line `SCP/1 <COMMAND>`, `Name: value` headers, an empty line, then the body. Example: `SCP/1 SEND` / `Msg-Id: 6f1c…` / `To: user:zeina` / `Content-Length: 5` / empty line / `hello`.
- Phone to server: HELLO (Token, Last-Seq), SEND (Msg-Id, To), PING, BYE. Server to phone: WELCOME, MSG (Seq, Msg-Id, From, To, Ts), ACK, SYNCED, PRESENCE, UPDATE, PONG, ERROR (Code).
- Content-Length counts UTF-8 bytes, not characters (Arabic letters take 2, emoji 4). scp.py answers an unknown command, a missing or wrong Content-Length, or a line break in a header with ERROR, and the connection stays open.
- Flow: HELLO, WELCOME, missed MSGs, SYNCED; then each SEND gets an ACK and each recipient a MSG. Unacknowledged messages are resent with the same Msg-Id; PING/PONG measures RTT and detects a dead link, and the phone reconnects.

## 6. Protocol B: HTTP long-polling
- What it is: a REST/JSON messaging API over plain HTTP. It is stateless: no socket stays open between requests, and every request carries the login token in the header `Authorization: Bearer <token>`.
- Format: JSON bodies, HTTP methods and HTTP status codes (200, 201, 400, 401, 403, 404).
- Sending: `POST /api/messages` with the body `{"cid", "to": {"kind", "id"}, "body"}`. The cid is a unique id made by the client, "to" says whether the target is a user or a group, and "body" is the chat text. The server stores the message in SQLite first and delivers it after, so it is never lost.
- Send replies: 201 with `{"message": {...}, "duplicate": false}` when the message is new. 200 with `{"message": {...}, "duplicate": true}` when the same cid is sent again, so a retry is never delivered twice.
- Receiving: `GET /api/updates?after=<seq>&timeout=25&uv=&gv=&pv=`. The server cannot push, so it holds the request open (up to 25 s) until something arrives, then answers. The client immediately asks again. This is long-polling.
- Reply to /api/updates: 200 with `{"messages": [...], "online": [...], "versions": {...}}`. If nothing arrives before the timeout, the messages list is empty and the client simply asks again.
- How the hold works: `wait_for_updates` in hub.py registers an asyncio.Event for the user and waits on it (up to the timeout). When a message arrives for that user, or the users, groups or presence lists change, the hub sets the event and the held request answers immediately. The event is registered before the server checks for messages, so a message arriving in between cannot be missed.
- `after=<seq>`: the highest seq the client already has. A client that was offline gets everything it missed in order, so nothing is lost. If messages are already waiting, the server answers at once without holding.
- uv / gv / pv: the versions of the users, groups and presence lists the client already has. If they differ from the server's, the server answers immediately so the client can refresh its lists.
- Presence: every POST and every poll marks the user as online (`touch_http`). A user counts as online for 35 s after their last request.
- Errors: 400 for a bad request, 401 for a missing or wrong token, 403 if the sender is not a member of the group, 404 for an unknown user. Each comes back as an HTTP error with a JSON error code and message.
- Same core: both endpoints call the same hub as Protocol A, so users on A and B can chat together.
- Metrics: server/metrics.py counts connections, messages and bytes per protocol, and /stats shows msgs/s and bytes/s averaged over the last 10 s.

## 7. Protocol A vs Protocol B: how they differ
- Connection: A keeps one WebSocket open (`ws://<ip>:8080/ws`). B has no connection between requests; every request is separate (stateless).
- Direction: A is server push, so the server sends MSG the moment a message arrives. B is client pull: the client asks `GET /api/updates` and the server holds the request open (up to 25 s) until something arrives (long-polling).
- Format: A uses SCP/1 text frames (start line, headers, body) with Content-Length counted in bytes. B uses JSON bodies, HTTP methods and HTTP status codes.
- Identity: A sends the token once in HELLO. B sends the token in every request (`Authorization: Bearer <token>`).
- Sending: A sends SEND and waits for an ACK. B sends `POST /api/messages` and the reply is the confirmation (201).
- Duplicates: A uses Msg-Id, B uses cid. In both, a retry with the same id is stored once; B answers 201 for a new message and 200 with `duplicate: true` for a retry. The database enforces UNIQUE(sender, cid) for both.
- Catching up: A sends Last-Seq in HELLO, then the server sends the missed MSGs and SYNCED. B sends `after=<seq>` on its next poll and gets the missed messages in the reply.
- Lists (users, groups, online): A receives PRESENCE and UPDATE pushes. B sends the versions it has (uv, gv, pv) and the server answers right away if they differ.
- Dead links: A uses PING/PONG and the WebSocket heartbeat. B has no connection to watch: every request calls `touch_http`, which records the time of the user's last sign of life. A user counts as online only while that was within the last 35 s, and a background job re-checks every 2 s, so a phone that stops polling disappears from the online list.
- Trade-off: A pushes messages instantly over one connection and has less overhead per message. B works anywhere plain HTTP works, but every message costs a full request and the client must keep re-polling. Section 10 compares the measured latency of the two.
- Same core: both go through the same hub, so a phone on A and a phone on B can chat together.
- Summary: in our benchmark (same laptop, 100 messages each) A averaged 1.79 ms and B averaged 2.12 ms, likely because A pushes over an open connection while B needs a woken long-poll, a full HTTP response and a new request. See section 10.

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
**Metric: latency of Protocol A (SCP/1 over WebSocket) vs Protocol B (HTTP long-polling)**
- Setup: tools/bench.py, one sender and one recipient (2 users), n = 100 messages per test, message size 7-8 characters ("bench 0" to "bench 99"), sent one at a time. Latency = time from the sender sending until the recipient receives the message, measured in one program so both share one clock. The receiver is checked in a loop with a 0.5 ms sleep, so each value can be slightly too high.
- Distance: the server and both benchmark clients ran on the same laptop (192.168.1.4), so no Wi-Fi hop is in the path. The numbers show the cost of the protocols and the server, not of the network.
- Raw results: docs/benchmark_results.md (run with: `python tools/bench.py`).

| Sender -> recipient | n | avg ms | p50 ms | p95 ms | max ms |
|---|---|---|---|---|---|
| A (WebSocket) -> A (WebSocket) | 100 | 1.79 | 1.91 | 2.44 | 2.80 |
| B (HTTP long-poll) -> B (HTTP long-poll) | 100 | 2.12 | 2.17 | 3.09 | 4.54 |
| A (WebSocket) -> B (HTTP long-poll) | 100 | 2.22 | 2.27 | 2.71 | 3.21 |
| B (HTTP long-poll) -> A (WebSocket) | 100 | 1.87 | 1.97 | 2.30 | 5.42 |

- A to A is the fastest at 1.79 ms on average. B to B is about 0.3 ms (roughly 18%) slower, and its p95 is higher (3.09 vs 2.44 ms).
- The receiving protocol matters most: both tests where the recipient uses WebSocket are about 1.8-1.9 ms, and both where it uses HTTP are about 2.1-2.2 ms. The sending protocol changes little.
- Likely reason: a WebSocket recipient gets the message pushed on its open connection. An HTTP recipient has a held request that the hub must wake (asyncio.Event), the server then builds a full HTTP response, and the client has to send a new poll. We did not measure this split separately.
- Both protocols deliver in under 6 ms in every sample, so on a local network a chat feels instant on either. On real phones over Wi-Fi the absolute values will be higher, and B's extra request per message should matter more.

## 11. Testing
- `tests/test_system.py` runs 22 end-to-end checks on a private server in about 5 s (22/22 pass): login rules, A-to-B and B-to-A messages with UTF-8 intact, DMs only to their recipient, group messages once to every member.
- Also: retries stored once, missed messages synced in order, a killed socket not disturbing others, malformed SCP/1 frames answered with ERROR, and 100 simultaneous messages from 10 clients all arriving.