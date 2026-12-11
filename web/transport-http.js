// transport-http.js — Protocol B client: REST/JSON + HTTP long-polling.
// Owner: Zidan (Protocol B)
//
// Same interface as transport-ws.js (start / send / stop + handlers).
//  * Sending   = POST /api/messages  (the HTTP response IS the acknowledgement)
//  * Receiving = a loop of GET /api/updates?after=<lastSeq>. The server holds
//    each request open (up to 6 s, set in server/config.py) and answers as soon as something arrives.

const POLL_TIMEOUT_S = 25;
const MAX_BACKOFF_MS = 5000;

export class HTTPTransport {
  constructor({ token, getLastSeq, handlers }) {
    this.name = "HTTP · long-polling";
    this.token = token;
    this.getLastSeq = getLastSeq;
    this.h = handlers;
    this.running = false;
    this.online = false;
    this.versions = null;     // {users, groups, presence} last seen from server
    this.backoff = 500;
    this.inflight = new Set(); // cids currently being POSTed
    this._wake = () => { if (document.visibilityState !== "hidden") this.kick(); };
  }

  headers() {
    return { "Content-Type": "application/json", "Authorization": `Bearer ${this.token}` };
  }

  start() {
    this.running = true;
    window.addEventListener("online", this._wake);
    document.addEventListener("visibilitychange", this._wake);
    this.h.onStatus("connecting");
    this.pollLoop();
  }

  stop() {
    this.running = false;
    window.removeEventListener("online", this._wake);
    document.removeEventListener("visibilitychange", this._wake);
    if (this.controller) this.controller.abort();
    clearTimeout(this.sleepTimer);
  }

  /** Abort the current wait and poll again immediately (e.g. phone woke up). */
  kick() {
    if (this.controller) this.controller.abort();
    if (this.sleepResolve) this.sleepResolve();
  }

  sleep(ms) {
    return new Promise((resolve) => {
      this.sleepResolve = resolve;
      this.sleepTimer = setTimeout(resolve, ms);
    });
  }

  setOnline(value) {
    if (value === this.online) return;
    this.online = value;
    this.h.onStatus(value ? "online" : "offline");
  }

  async pollLoop() {
    while (this.running) {
      // timeout=0 the first time (and after an error) so we learn quickly
      // whether the server is reachable; afterwards we long-poll.
      const wait = this.online ? POLL_TIMEOUT_S : 0;
      const params = new URLSearchParams({ after: this.getLastSeq(), timeout: wait });
      if (this.versions) {
        params.set("uv", this.versions.users);
        params.set("gv", this.versions.groups);
        params.set("pv", this.versions.presence);
      }
      this.controller = new AbortController();
      const guard = setTimeout(() => this.controller.abort(), (wait + 10) * 1000);
      try {
        const res = await fetch(`/api/updates?${params}`, { headers: this.headers(),
                                                            signal: this.controller.signal });
        clearTimeout(guard);
        if (res.status === 401) { this.h.onError("bad_token", "Please log in again"); this.stop(); return; }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const firstAnswer = !this.online;
        this.setOnline(true);
        this.backoff = 500;
        for (const msg of data.messages) this.h.onMessage(msg);
        if (firstAnswer) this.h.onSynced(data.messages.length);
        this.h.onPresence(data.online);
        if (this.versions) {
          if (data.versions.users !== this.versions.users) this.h.onUpdate("users");
          if (data.versions.groups !== this.versions.groups) this.h.onUpdate("groups");
        }
        this.versions = data.versions;
      } catch (err) {
        clearTimeout(guard);
        if (!this.running) return;
        if (err.name === "AbortError" && this.online) continue;   // kicked: poll again now
        this.setOnline(false);
        await this.sleep(this.backoff);
        this.backoff = Math.min(this.backoff * 2, MAX_BACKOFF_MS);
      }
    }
  }

  send({ cid, to, body }) {
    if (!this.online || this.inflight.has(cid)) return false;
    this.inflight.add(cid);
    fetch("/api/messages", { method: "POST", headers: this.headers(),
                             body: JSON.stringify({ cid, to, body }) })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (res.ok) {                       // 201 new, or 200 duplicate (already stored)
          this.h.onAck(cid, data.message);
          this.h.onMessage(data.message);
        } else if (res.status === 401) {
          this.h.onError("bad_token", "Please log in again", cid);
        } else {
          const e = data.error || {};
          this.h.onError(e.code || "error", e.message || `HTTP ${res.status}`, cid);
        }
      })
      .catch(() => { this.setOnline(false); this.kick(); })  // network down: app will retry
      .finally(() => this.inflight.delete(cid));
    return true;
  }
}
