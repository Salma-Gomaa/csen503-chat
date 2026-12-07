// transport-ws.js — Protocol A client: SCP/1 frames over one WebSocket.
// Owner: Yara (Protocol A)
//
// Every transport (this one and transport-http.js) has the SAME interface, so
// app.js does not care which protocol is used:
//   start()                 connect (and keep reconnecting automatically)
//   send({cid, to, body})   returns true if the frame was handed to the network
//   stop()                  disconnect for good
// and it reports events through the handlers object:
//   onStatus("connecting" | "online" | "offline"), onMessage(msg), onAck(cid, msg),
//   onError(code, text, cid), onPresence([users]), onUpdate("users"|"groups"),
//   onSynced(count)

import { encode, decode, formatTo, parseTo } from "./scp.js";

const PING_EVERY_MS = 10000;   // heartbeat: detects a dead link within ~15 s
const PONG_TIMEOUT_MS = 5000;
const MAX_BACKOFF_MS = 5000;

export class WSTransport {
  constructor({ token, getLastSeq, handlers }) {
    this.name = "WebSocket · SCP/1";
    this.token = token;
    this.getLastSeq = getLastSeq;
    this.h = handlers;
    this.ws = null;
    this.ready = false;        // true after WELCOME
    this.running = false;
    this.backoff = 500;
    this.timers = {};
    this._wake = () => this.checkAlive(true);
  }

  start() {
    this.running = true;
    window.addEventListener("online", this._wake);
    document.addEventListener("visibilitychange", this._wake);
    this.connect();
  }

  stop() {
    this.running = false;
    window.removeEventListener("online", this._wake);
    document.removeEventListener("visibilitychange", this._wake);
    Object.values(this.timers).forEach(clearTimeout);
    clearInterval(this.pingTimer);
    if (this.ws) {
      try { if (this.ws.readyState === WebSocket.OPEN) this.ws.send(encode("BYE")); } catch {}
      this.ws.onclose = null;
      this.ws.close();
    }
    this.ws = null;
  }

  connect() {
    if (!this.running) return;
    this.h.onStatus("connecting");
    const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`;
    const ws = new WebSocket(url);
    this.ws = ws;
    this.ready = false;

    ws.onopen = () => {
      // First frame: authenticate + tell the server the last message we have.
      ws.send(encode("HELLO", { "Token": this.token, "Last-Seq": this.getLastSeq() }));
    };
    ws.onmessage = (ev) => this.onFrame(ev.data);
    ws.onclose = () => this.onClosed();
    ws.onerror = () => {};                 // onclose always follows
  }

  onFrame(text) {
    let f;
    try { f = decode(text); } catch (e) { console.warn("bad frame from server", e); return; }
    const H = f.headers;
    switch (f.command) {
      case "WELCOME":
        this.ready = true;
        this.backoff = 500;
        this.startPing();
        this.h.onStatus("online");
        break;
      case "MSG":
        this.h.onMessage({ seq: Number(H["seq"]), cid: H["msg-id"], from: H["from"],
                           to: parseTo(H["to"]), body: f.body, ts: Number(H["ts"]) });
        break;
      case "ACK":
        this.h.onAck(H["msg-id"], { seq: Number(H["seq"]), ts: Number(H["ts"]) });
        break;
      case "SYNCED":
        this.h.onSynced(Number(H["count"]));
        break;
      case "PRESENCE":
        this.h.onPresence(H["online"] ? H["online"].split(",") : []);
        break;
      case "UPDATE":
        this.h.onUpdate(H["what"]);
        break;
      case "PONG":
        clearTimeout(this.timers.pong);
        break;
      case "ERROR":
        this.h.onError(H["code"], f.body, H["msg-id"]);
        if (H["code"] === "bad_token") this.stop();
        break;
    }
  }

  onClosed() {
    clearInterval(this.pingTimer);
    clearTimeout(this.timers.pong);
    this.ready = false;
    this.ws = null;
    if (!this.running) return;
    this.h.onStatus("offline");
    // reconnect with exponential back-off: 0.5 s, 1 s, 2 s, 4 s, 5 s, 5 s...
    this.timers.reconnect = setTimeout(() => this.connect(), this.backoff);
    this.backoff = Math.min(this.backoff * 2, MAX_BACKOFF_MS);
  }

  startPing() {
    clearInterval(this.pingTimer);
    this.pingTimer = setInterval(() => this.checkAlive(false), PING_EVERY_MS);
  }

  /** Send PING; if no PONG arrives in time the link is dead -> reconnect. */
  checkAlive(urgent) {
    if (!this.running || document.visibilityState === "hidden") return;
    if (!this.ws) {                         // currently waiting to reconnect
      if (urgent) { clearTimeout(this.timers.reconnect); this.backoff = 500; this.connect(); }
      return;
    }
    if (this.ws.readyState !== WebSocket.OPEN || !this.ready) return;
    try { this.ws.send(encode("PING", { "Ts": Date.now() })); } catch { return; }
    clearTimeout(this.timers.pong);
    this.timers.pong = setTimeout(() => this.dropConnection(), urgent ? 3000 : PONG_TIMEOUT_MS);
  }

  /** The link is dead (no PONG). Do not wait for the browser's slow close
   *  handshake: forget this socket now and start reconnecting. */
  dropConnection() {
    if (!this.ws) return;
    const dead = this.ws;
    dead.onclose = dead.onmessage = null;
    try { dead.close(); } catch {}
    this.onClosed();
  }

  send({ cid, to, body }) {
    if (!this.ws || !this.ready || this.ws.readyState !== WebSocket.OPEN) return false;
    this.ws.send(encode("SEND", { "Msg-Id": cid, "To": formatTo(to) }, body));
    return true;
  }
}
