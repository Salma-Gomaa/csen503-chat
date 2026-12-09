# Real-Time Chat - CSEN 503

## Team

- Salma: Server core and networking (hub, app wiring, LAN discovery, configuration)
- Yara: Protocol A (SCP/1 over WebSocket) and tests
- Zeina: Registration, database, group chat and phone UI
- Zidan: (role)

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
_TODO (Zidan)_

## 7. Protocol A vs Protocol B: how they differ
_TODO (Zidan, Yara checks the A column)_

## 8. Additional feature 1: Registration and persistent storage
_TODO (Zeina)_

## 9. Additional feature 2: Group chat
_TODO (Zeina)_

## 10. Performance evaluation
_TODO (Zidan)_

## 11. Testing
- tests/test_system.py starts its own private server and runs 22 end-to-end checks in about 5 seconds (run: python tests/test_system.py; result: ALL TESTS PASSED 22/22).
- What it proves: registration and login (wrong password and duplicate username rejected); messages work WS→WS, HTTP→WS and WS→HTTP with UTF-8 intact; a DM reaches only its recipient; a group message reaches all 4 members exactly once.
- No duplication: a retried Msg-Id (WebSocket) or cid (HTTP, answered 201 then 200) is stored and delivered only once.
- No loss: a reconnecting client gets exactly its 3 missed messages, in order, and an HTTP client syncs missed messages on its first poll.
- Graceful close: after one socket is killed, the server notices it and the other clients keep chatting.
- Robustness: 4 malformed SCP/1 frames each get an ERROR and the connection keeps working; an unknown recipient is rejected.
- Load: 10 clients each sending 10 messages at once, and every member gets all 100 with no duplicates; the /stats endpoint reports rates, bytes and totals.