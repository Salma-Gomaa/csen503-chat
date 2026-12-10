# Real-Time Chat - CSEN 503

## Team

- Salma: Server core and networking (hub, app wiring, LAN discovery, configuration)
- Yara: Protocol A (SCP/1 over WebSocket) and tests
- Zeina: Registration, database, group chat and phone UI
- Zidane: Protocol B (HTTP long-polling), server metrics and stats page, benchmarks

## 1. What the project is
- A real time chat system for our four phones on a shared hotspot. The laptop runs the server, and each phone connects through a mobile friendly web page, so there is nothing to install on the clients.
- We implemented two application-layer protocols that run side by side: Protocol A, a custom text protocol (SCP/1) carried over WebSocket, and Protocol B, plain HTTP with long-polling. Because both talk to the same core, a phone on A and a phone on B can chat with each other.
- For the additional features we chose user registration with persistent storage in SQLite, and group chat.
- The server exposes live metrics (connections, message counts, rates) on a stats page at /stats.
## 2. How to run
- Python 3.10 or newer is required. Install the dependencies once with: pip install -r requirements.txt
- Connect the laptop and every phone to the same phone hotspot. We avoid university Wi-Fi because many of those networks isolate clients from each other.
- Start the server with: python run_server.py
- On startup it prints the phone URL (for example http://172.20.10.2:8080) and a QR code for it. Scanning the code opens the chat; after that you register or log in.
- The metrics page is at the /stats link printed next to it, best opened on the laptop.
- Optional flags: --port to change the port (default 8080) and --db to use a different database file, which is the easiest way to start from an empty state.
- Tests: python tests/test_system.py. The script starts its own server instance, so nothing else needs to be running.
- Benchmarks: python tools/bench.py, with the server already running.
- Stop the server with Ctrl + C.
## 3. Folder layout
- run_server.py is the entry point.
- server/ holds everything that runs on the laptop. app.py builds the aiohttp application and wires the modules together, hub.py is the routing core, config.py collects all settings, netinfo.py handles LAN address discovery and the QR banner, and web_utils.py has the shared HTTP helpers (JSON errors, token checks).
- The two protocols live next to each other: scp.py and transport_ws.py for Protocol A, transport_http.py for Protocol B. Accounts and groups are in api_rest.py, auth.py and database.py, and metrics.py feeds the stats page.
- web/ is the client: index.html, app.js and style.css, the per-protocol transports (scp.js, transport-ws.js, transport-http.js) and stats.html.
- tests/ contains the end-to-end tests, tools/ the benchmark and helper scripts, and docs/ the design PDF and measurement results.
## 4. Network, link and transport layer design
- Network and link layer: all devices join the same hotspot, whose DHCP server assigns each one a private IPv4 address. The server binds to 0.0.0.0:8080, i.e. all interfaces, which is what makes it reachable from the phones. Binding to 127.0.0.1 would only work on the laptop itself.
- Address discovery: the phones need the laptop's address, and the laptop does not know it directly. netinfo.py creates a UDP socket and connects it to 8.8.8.8. Nothing is sent, but the operating system has to pick an outgoing interface, and reading the socket's local address gives us the Wi-Fi IP. If that fails there is a fallback through the hostname. The result is printed as a URL and as a QR code, so nobody types an address.
- Transport layer: both protocols run on TCP through aiohttp. Since it is built on asyncio, each connection is handled as its own task, and a silent or slow phone does not block anyone else. We did not write raw sockets, which the project description allows.
- The hub is protocol-independent. hub.py only deals with users, recipients and message bodies, and the transports translate to and from it. Adding a third protocol would mean writing one more transport, not touching the core.
- No message loss: every message is written to SQLite before it is delivered. If the recipient is offline the message is still stored, and when they reconnect they ask for everything after the last sequence number they saw.
- No duplication: the sender attaches a unique id (cid / Msg-Id) to each message and retries with the same id if it gets no acknowledgement. The database enforces UNIQUE(sender, cid), so a retry is detected and not delivered a second time.
- Delivery to all recipients of a message happens in parallel with asyncio.gather, and a failed send only closes that one socket.
- Dead connections: closing a tab ends the socket immediately, but a phone that disappears (airplane mode) is only noticed through the WebSocket heartbeat, so the heartbeat interval decides how fast the connection count drops.

## 5. Protocol A: SCP/1 over WebSocket
- What it is: SCP/1 (Simple Chat Protocol) is a text protocol we designed ourselves. Every SCP/1 frame travels inside a WebSocket text frame over a single TCP connection that stays open (ws://<ip>:8080/ws).
- Frame format (modelled on HTTP and SMTP): a start line "SCP/1 <COMMAND>", then "Name: value" header lines, an empty line, and the body (the chat text). Example:

      SCP/1 SEND
      Msg-Id: 6f1c...
      To: user:zeina
      Content-Length: 5

      hello

- Commands the phone sends: HELLO (login, carries Token and Last-Seq = the highest message number it already has), SEND (a chat message), PING, BYE.
- Commands the server sends: WELCOME (login OK), MSG (a message for you), ACK (your message was saved), SYNCED (all missed messages were sent), PRESENCE (who is online), UPDATE (the user or group list changed), PONG, ERROR.
- Headers: Msg-Id = unique message id (stops duplicates); To = user:<name> or group:<id>; Content-Length = body size in UTF-8 bytes, not characters (Arabic letters take 2 bytes, emoji 4); Seq = global order number; From = sender; Ts = timestamp; Code = error code.
- Validation (server/scp.py): the start line must name a known command, Content-Length must be present and equal the real body size, and headers may not contain line breaks. A broken frame gets an ERROR reply, and the connection stays open.
- Flow: HELLO → WELCOME → every missed MSG → SYNCED. After that, each SEND is answered with an ACK, and every recipient gets a MSG straight away.
- Reliability: the phone keeps a message until its ACK arrives and resends it with the same Msg-Id, so a retry is never delivered twice. PING/PONG measures round-trip time and lets the phone notice a dead link and reconnect, and the server's WebSocket heartbeat drops phones that disappear without closing.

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
- Why: without accounts anyone could pretend to be anyone, and a server restart would lose every chat. Registration gives each phone a fixed identity, and SQLite keeps everything on the laptop's disk.
- Registering (POST /api/register): the username is turned into lower case and must be 3 to 20 letters, digits or underscores, and the password needs at least 4 characters. A taken username gets 409 and an invalid one gets 400. A wrong login (POST /api/login) gets 401 with the same message whether or not the user exists.
- Passwords are never stored. auth.py keeps only PBKDF2-SHA256 of the password, with a random 16-byte salt and 100,000 iterations, and compares hashes with hmac.compare_digest (constant time).
- Tokens: after register or login the server returns a random token (secrets.token_urlsafe). The phone sends it with every request: the Authorization: Bearer header on HTTP, or the Token header of HELLO on SCP/1. Tokens live in the sessions table, so phones stay logged in after a server restart, and logging out deletes the token.
- Storage (database.py): one SQLite file (chat.db by default) in WAL mode, with five tables: users, sessions, chat_groups, group_members and messages. Every message gets a global seq number, and UNIQUE(sender, cid) rejects a resent copy.
- Full history on any device: a phone that logs in starts from seq 0 and receives every message it is allowed to see (its own, DMs to it, and its groups'), so the same chats appear on a second phone. messages_since() in database.py does this filtering.
- When someone registers, everyone online is told (UPDATE What: users on SCP/1, a new versions.users number on HTTP), so the new contact appears without a refresh.
- Known limits: no password change or reset; tokens never expire; no limit on login attempts; and because we use plain HTTP rather than HTTPS, the password crosses the Wi-Fi unencrypted. That is acceptable on our own hotspot, not on a public network.
## 9. Additional feature 2: Group chat
- Creating a group: the "+ New group" button sends POST /api/groups with a name (1 to 40 characters) and a list of members. Every member must be a registered user (otherwise 404), and the creator is always added. The server answers 201 with the group's id, name and members.
- Storage: chat_groups has one row per group and group_members one row per (group, user) pair. That pair is the primary key, so nobody can be in a group twice.
- Members find out immediately: hub.groups_changed() sends UPDATE What: groups to their WebSocket phones and raises versions.groups for HTTP phones, which then reload GET /api/groups. That endpoint returns only the groups you belong to.
- Sending: a group message is addressed To: group:<id> (SCP/1) or to: {kind: "group", id} (HTTP). The hub checks that the sender is a member (otherwise not_member, 403 on HTTP), stores the message once, then delivers it at the same time to every member's connected phones, on either protocol. Offline members get it when they reconnect.
- One stored copy: messages_since() returns the same row to every member, so a member who logs in on a new phone also sees the group's full history.
- In the app each group has its own chat log (key g:<id>), shows who sent each message, and has an unread badge, just like a DM.
- Known limits: members are fixed when the group is created, so there is no adding or removing members, leaving, renaming or deleting a group. Two groups can have the same name; they are told apart by id.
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
- tests/test_system.py starts its own private server and runs 22 end-to-end checks in about 5 seconds (run: python tests/test_system.py; result: ALL TESTS PASSED 22/22).
- What it proves: registration and login (wrong password and duplicate username rejected); messages work WS→WS, HTTP→WS and WS→HTTP with UTF-8 intact; a DM reaches only its recipient; a group message reaches all 4 members exactly once.
- No duplication: a retried Msg-Id (WebSocket) or cid (HTTP, answered 201 then 200) is stored and delivered only once.
- No loss: a reconnecting client gets exactly its 3 missed messages, in order, and an HTTP client syncs missed messages on its first poll.
- Graceful close: after one socket is killed, the server notices it and the other clients keep chatting.
- Robustness: 4 malformed SCP/1 frames each get an ERROR and the connection keeps working; an unknown recipient is rejected.
- Load: 10 clients each sending 10 messages at once, and every member gets all 100 with no duplicates; the /stats endpoint reports rates, bytes and totals.