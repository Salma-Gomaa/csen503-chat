// app.js — The chat user interface (runs in the phone's browser).
// Owner: Zeina (UI + registration + group chat)
//
// Responsibilities
//  * login / register screen, protocol choice (WebSocket or HTTP)
//  * one chat log per conversation (each user and each group)
//  * RELIABILITY on the client side:
//      - every message gets a random id (cid) BEFORE it is sent
//      - it stays in an "outbox" (saved in localStorage) until the server ACKs
//      - on reconnect, everything still in the outbox is re-sent
//      - the server ignores repeated cids, and we store messages by `seq`,
//        so the user never sees a duplicate and never loses a message

import { WSTransport } from "./transport-ws.js";
import { HTTPTransport } from "./transport-http.js";

const $ = (id) => document.getElementById(id);
const RETRY_MS = 4000;

const S = {
  token: null, me: null,
  proto: localStorage.getItem("chat.proto") || "ws",
  transport: null,
  status: "offline",
  messages: new Map(),     // seq -> message (confirmed by the server)
  lastSeq: 0,              // highest seq we have -> sent on reconnect
  outbox: [],              // [{cid, to, body, createdAt, lastTry, sentAt}] not yet ACKed
  users: [], groups: [], online: new Set(),
  active: null,            // conversation key "u:<name>" or "g:<id>"
  lastRead: {},            // conversation key -> highest seq read
  rtts: [],                // recent send->ACK round-trip times (ms)
};

// ------------------------------------------------------------------ helpers
function newCid() {
  // crypto.randomUUID() only works on https/localhost; getRandomValues works everywhere
  const b = crypto.getRandomValues(new Uint8Array(12));
  return Date.now().toString(36) + "-" + Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}
const save = (k, v) => localStorage.setItem(k, JSON.stringify(v));
const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
const time = (ts) => new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  Object.assign(e, props);                 // textContent only -> safe from HTML injection
  for (const c of children) if (c) e.append(c);
  return e;
}

/** Which conversation does a message belong to? */
function convOf(msg) {
  if (msg.to.kind === "group") return `g:${msg.to.id}`;
  return `u:${msg.from === S.me ? msg.to.id : msg.from}`;
}
function toOf(conv) {
  const [k, id] = [conv.slice(0, 1), conv.slice(2)];
  return k === "g" ? { kind: "group", id: Number(id) } : { kind: "user", id };
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json",
               ...(S.token ? { Authorization: `Bearer ${S.token}` } : {}) },
  });
  const data = res.status === 204 ? {} : await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error?.message || `HTTP ${res.status}`),
                                   { status: res.status });
  return data;
}

// --------------------------------------------------------------- login flow
async function doAuth(kind) {
  $("auth-error").textContent = "";
  try {
    const data = await api(`/api/${kind}`, { method: "POST", body: JSON.stringify({
      username: $("username").value, password: $("password").value }) });
    S.proto = document.querySelector('input[name="proto"]:checked').value;
    localStorage.setItem("chat.proto", S.proto);
    save("chat.session", { token: data.token, me: data.username });
    enterChat(data.token, data.username);
  } catch (e) {
    $("auth-error").textContent = e.message === "Failed to fetch" ? "Cannot reach the server" : e.message;
  }
}

async function logout() {
  try { await api("/api/logout", { method: "POST" }); } catch {}
  S.transport?.stop();
  localStorage.removeItem("chat.session");
  location.reload();
}

function enterChat(token, me) {
  Object.assign(S, { token, me, messages: new Map(), lastSeq: 0 });
  S.outbox = load(`chat.outbox.${me}`, []);
  S.lastRead = load(`chat.read.${me}`, {});
  $("login").hidden = true;
  $("chat").hidden = false;
  $("me").textContent = me;
  $("proto-select").value = S.proto;
  refreshLists();
  startTransport();
  render();
}

// -------------------------------------------------------------- transports
function startTransport() {
  S.transport?.stop();
  const Cls = S.proto === "http" ? HTTPTransport : WSTransport;
  S.transport = new Cls({ token: S.token, getLastSeq: () => S.lastSeq, handlers });
  S.transport.start();
}

const handlers = {
  onStatus(status) {
    S.status = status;
    if (status === "online") flushOutbox(true);
    renderStatus();
  },
  onMessage(msg) {
    if (!msg || S.messages.has(msg.seq)) return;          // already have it: no duplicate
    S.messages.set(msg.seq, msg);
    S.lastSeq = Math.max(S.lastSeq, msg.seq);
    if (msg.from === S.me) removeFromOutbox(msg.cid);     // our own message came back
    if (convOf(msg) === S.active && !document.hidden) markRead(S.active);
    scheduleRender();
  },
  onAck(cid, info) {
    const item = S.outbox.find((o) => o.cid === cid);
    if (item?.sentAt) {
      S.rtts.push(performance.now() - item.sentAt);
      if (S.rtts.length > 20) S.rtts.shift();
    }
    removeFromOutbox(cid);
    scheduleRender();
  },
  onSynced(count) {
    if (count) toast(`Synced ${count} message${count > 1 ? "s" : ""}`);
  },
  onError(code, text, cid) {
    if (code === "bad_token") { localStorage.removeItem("chat.session"); location.reload(); return; }
    if (cid) removeFromOutbox(cid);       // the server refused this message: stop retrying it
    toast(`Error: ${text}`);
    scheduleRender();
  },
  onPresence(list) { S.online = new Set(list); scheduleRender(); },
  onUpdate(what) { refreshLists(); },
};

// ---------------------------------------------------------------- sending
function sendMessage() {
  const input = $("text");
  const body = input.value;                // sent exactly as typed (spaces, new lines, \n, quotes...)
  if (!body.trim() || !S.active) return;   // but never send an empty message
  input.value = "";
  const item = { cid: newCid(), to: toOf(S.active), body, createdAt: Date.now(), lastTry: 0 };
  S.outbox.push(item);
  save(`chat.outbox.${S.me}`, S.outbox);   // survives a page reload while offline
  trySend(item);
  render();
  input.focus();
}

function trySend(item) {
  item.lastTry = Date.now();
  item.sentAt = performance.now();
  return S.transport.send(item);
}

/** Re-send everything not yet acknowledged (called on reconnect + every 4 s). */
function flushOutbox(all) {
  if (S.status !== "online") return;
  for (const item of S.outbox) {
    if (all || Date.now() - item.lastTry > RETRY_MS) trySend(item);
  }
}
setInterval(() => flushOutbox(false), 2000);

function removeFromOutbox(cid) {
  const n = S.outbox.length;
  S.outbox = S.outbox.filter((o) => o.cid !== cid);
  if (S.outbox.length !== n) save(`chat.outbox.${S.me}`, S.outbox);
}

// -------------------------------------------------------- users & groups
async function refreshLists() {
  try {
    const [users, groups] = await Promise.all([api("/api/users"), api("/api/groups")]);
    S.users = users;
    S.groups = groups;
    for (const u of users) if (u.online) S.online.add(u.username);
    render();
  } catch (e) {
    if (e.status === 401) { localStorage.removeItem("chat.session"); location.reload(); }
  }
}

async function createGroup() {
  const name = $("group-name").value.trim();
  const members = [...document.querySelectorAll("#group-members input:checked")].map((c) => c.value);
  if (!name) { toast("Give the group a name"); return; }
  try {
    const g = await api("/api/groups", { method: "POST", body: JSON.stringify({ name, members }) });
    $("group-dialog").close();
    await refreshLists();
    openConv(`g:${g.id}`);
  } catch (e) { toast(e.message); }
}

function openGroupDialog() {
  const box = $("group-members");
  box.replaceChildren(...S.users.filter((u) => u.username !== S.me).map((u) =>
    el("label", {}, el("input", { type: "checkbox", value: u.username }), " " + u.username)));
  $("group-name").value = "";
  $("group-dialog").showModal();
}

// ---------------------------------------------------------------- reading
function markRead(conv) {
  let max = S.lastRead[conv] || 0;
  for (const m of S.messages.values()) if (convOf(m) === conv && m.seq > max) max = m.seq;
  if (max !== (S.lastRead[conv] || 0)) { S.lastRead[conv] = max; save(`chat.read.${S.me}`, S.lastRead); }
}

function openConv(conv) {
  S.active = conv;
  markRead(conv);
  document.body.classList.add("show-chat");   // phone layout: slide to the chat
  render();
  $("text").focus();
}

// --------------------------------------------------------------- rendering
let renderQueued = false;
function scheduleRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => { renderQueued = false; render(); });
}

function render() {
  if (!S.me) return;
  renderStatus();
  renderSidebar();
  renderChat();
}

function renderStatus() {
  const dot = $("status-dot");
  dot.className = `dot ${S.status}`;
  const avg = S.rtts.length ? Math.round(S.rtts.reduce((a, b) => a + b, 0) / S.rtts.length) : null;
  $("status-text").textContent =
    `${S.status} · ${S.transport?.name || ""}${avg !== null ? ` · RTT ${avg} ms` : ""}`;
  const pending = S.outbox.length;
  $("pending").textContent = pending ? `${pending} waiting to send` : "";
}

function convSummary() {
  const last = {}, unread = {};
  for (const m of S.messages.values()) {
    const c = convOf(m);
    if (!last[c] || m.seq > last[c].seq) last[c] = m;
    if (m.from !== S.me && m.seq > (S.lastRead[c] || 0) && c !== S.active) unread[c] = (unread[c] || 0) + 1;
  }
  return { last, unread };
}

function renderSidebar() {
  const { last, unread } = convSummary();
  const items = [
    ...S.groups.map((g) => ({ conv: `g:${g.id}`, name: `# ${g.name}`, online: null,
                              sub: `${g.members.length} members` })),
    ...S.users.filter((u) => u.username !== S.me).map((u) => ({
      conv: `u:${u.username}`, name: u.username, online: S.online.has(u.username), sub: "" })),
  ];
  items.sort((a, b) => (last[b.conv]?.seq || 0) - (last[a.conv]?.seq || 0));
  $("conversations").replaceChildren(...items.map((it) => {
    const preview = last[it.conv] ? `${last[it.conv].from === S.me ? "You: " : ""}${last[it.conv].body}` : it.sub;
    const li = el("li", { className: it.conv === S.active ? "active" : "" },
      it.online === null ? el("span", { className: "dot group" }) : el("span", { className: `dot ${it.online ? "online" : "offline"}` }),
      el("div", { className: "conv-text" },
        el("div", { className: "conv-name", textContent: it.name }),
        el("div", { className: "conv-preview", textContent: preview })),
      unread[it.conv] ? el("span", { className: "badge", textContent: unread[it.conv] }) : null);
    li.onclick = () => openConv(it.conv);
    return li;
  }));
  if (!items.length) $("conversations").append(el("li", { className: "empty",
    textContent: "No other users yet. Ask your friends to register!" }));
}

function renderChat() {
  const log = $("log");
  if (!S.active) {
    $("chat-title").textContent = "Pick a conversation";
    $("chat-sub").textContent = "";
    log.replaceChildren(el("div", { className: "empty", textContent: "Choose a user or group on the left." }));
    $("composer").hidden = true;
    return;
  }
  $("composer").hidden = false;
  const isGroup = S.active.startsWith("g:");
  const g = isGroup ? S.groups.find((x) => `g:${x.id}` === S.active) : null;
  const other = S.active.slice(2);
  $("chat-title").textContent = isGroup ? `# ${g?.name ?? "group"}` : other;
  $("chat-sub").textContent = isGroup ? (g ? g.members.join(", ") : "")
                                      : (S.online.has(other) ? "online" : "offline");

  const confirmed = [...S.messages.values()].filter((m) => convOf(m) === S.active)
                                            .sort((a, b) => a.seq - b.seq);
  const pending = S.outbox.filter((o) => `${o.to.kind === "group" ? "g" : "u"}:${o.to.id}` === S.active);

  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  log.replaceChildren(
    ...confirmed.map((m) => bubble(m.from, m.body, `${time(m.ts)} ✓`, isGroup, false, m.seq)),
    ...pending.map((o) => bubble(S.me, o.body, "⏳ sending…", isGroup, true)));
  if (nearBottom || pending.length) log.scrollTop = log.scrollHeight;
}

function bubble(from, body, meta, isGroup, pending, seq) {
  const mine = from === S.me;
  const b = el("div", { className: `bubble ${mine ? "mine" : "theirs"} ${pending ? "pending" : ""}` });
  if (seq) b.dataset.seq = seq;
  if (isGroup && !mine) b.append(el("div", { className: "sender", textContent: from }));
  b.append(el("div", { className: "body", textContent: body }),
           el("div", { className: "meta", textContent: meta }));
  return b;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("show"), 2500);
}

// ------------------------------------------------------------ wire up UI
$("btn-login").onclick = () => doAuth("login");
$("btn-register").onclick = () => doAuth("register");
$("password").addEventListener("keydown", (e) => { if (e.key === "Enter") doAuth("login"); });
$("btn-send").onclick = sendMessage;
// Laptop: Enter sends, Shift+Enter adds a new line.
// Phone (touch screen): Enter adds a new line, and the Send button sends.
const IS_TOUCH = window.matchMedia("(pointer: coarse)").matches;
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !IS_TOUCH) { e.preventDefault(); sendMessage(); }
});
$("btn-back").onclick = () => { document.body.classList.remove("show-chat"); S.active = null; render(); };
$("btn-logout").onclick = logout;
$("btn-new-group").onclick = openGroupDialog;
$("btn-create-group").onclick = createGroup;
$("btn-cancel-group").onclick = () => $("group-dialog").close();
$("proto-select").onchange = (e) => {
  S.proto = e.target.value;
  localStorage.setItem("chat.proto", S.proto);
  S.rtts = [];
  startTransport();                 // switch protocol live, history is kept
  toast(`Switched to ${S.transport.name}`);
};
document.querySelector(`input[name="proto"][value="${S.proto}"]`).checked = true;

// Already logged in on this phone? -> straight to the chat
(async () => {
  const session = load("chat.session", null);
  if (!session) return;
  S.token = session.token;
  try {
    await api("/api/me");
    enterChat(session.token, session.me);
  } catch (e) {
    if (e.status === 401) localStorage.removeItem("chat.session");
    else enterChat(session.token, session.me);   // server unreachable: open anyway, it will reconnect
  }
})();
