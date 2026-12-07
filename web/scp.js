// scp.js — Protocol A codec in the browser: encode/decode SCP/1 frames.
// Owner: Yara (Protocol A)
// Exactly the same rules as server/scp.py (start line, headers, blank line,
// Content-Length in UTF-8 BYTES, body).

export const VERSION = "SCP/1";
const COMMANDS = new Set(["HELLO", "SEND", "PING", "BYE",
  "WELCOME", "MSG", "ACK", "SYNCED", "PRESENCE", "UPDATE", "PONG", "ERROR"]);
const utf8 = new TextEncoder();

export class ProtocolError extends Error {}

/** encode("SEND", {"Msg-Id": "...", "To": "user:zeina"}, "hello") -> frame string */
export function encode(command, headers = {}, body = "") {
  if (!COMMANDS.has(command)) throw new ProtocolError(`unknown command ${command}`);
  const lines = [`${VERSION} ${command}`];
  for (const [name, value] of Object.entries(headers)) {
    const v = String(value);
    if (/[\r\n]/.test(v)) throw new ProtocolError(`illegal header value for ${name}`);
    lines.push(`${name}: ${v}`);
  }
  lines.push(`Content-Length: ${utf8.encode(body).length}`);
  return lines.join("\n") + "\n\n" + body;
}

/** decode(frameString) -> {command, headers (lower-case keys), body}; throws on bad frames */
export function decode(text) {
  const split = text.indexOf("\n\n");
  if (split < 0) throw new ProtocolError("missing blank line");
  const head = text.slice(0, split).split("\n");
  const body = text.slice(split + 2);
  const m = /^SCP\/1 ([A-Z]+)$/.exec(head[0]);
  if (!m || !COMMANDS.has(m[1])) throw new ProtocolError("bad start line");
  const headers = {};
  for (const line of head.slice(1)) {
    const i = line.indexOf(": ");
    if (i <= 0) throw new ProtocolError(`bad header line ${line}`);
    headers[line.slice(0, i).toLowerCase()] = line.slice(i + 2);
  }
  if (Number(headers["content-length"]) !== utf8.encode(body).length) {
    throw new ProtocolError("Content-Length mismatch");
  }
  return { command: m[1], headers, body };
}

/** {kind:"user", id:"zeina"} <-> "user:zeina" */
export const formatTo = (to) => `${to.kind}:${to.id}`;
export function parseTo(value) {
  const i = value.indexOf(":");
  const kind = value.slice(0, i);
  const id = value.slice(i + 1);
  return { kind, id: kind === "group" ? Number(id) : id };
}
