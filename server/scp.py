"""
scp.py — Protocol A: "SCP/1" (Simple Chat Protocol), our CUSTOM text protocol.
Owner: Yara (Protocol A)

SCP/1 is carried inside WebSocket text frames (WebSocket gives us a
persistent, full-duplex TCP connection; SCP/1 defines WHAT we say on it).
Its syntax is inspired by HTTP / SMTP: a start line, header lines, a blank
line, then the body.

    SCP/1 SEND\n                 <- start line: version + COMMAND
    Msg-Id: 6f1c...\n            <- headers: "Name: value"
    To: user:zeina\n
    Content-Length: 5\n          <- length of the body in BYTES (UTF-8)
    \n                           <- blank line = end of headers
    hello                        <- body (the chat text; may contain newlines)

Encapsulation rules (checked by decode()):
  * the start line must be exactly "SCP/1 <COMMAND>" with a known command
  * every header line must be "Name: value" and contain no CR/LF
  * Content-Length MUST be present and MUST equal the real body size
  * the frame must contain the blank line separating headers and body
Any violation raises ProtocolError -> server answers with an ERROR frame
and keeps the connection open (one bad frame never kills a client).

Commands
  client -> server : HELLO, SEND, PING, BYE
  server -> client : WELCOME, MSG, ACK, SYNCED, PRESENCE, UPDATE, PONG, ERROR

The browser has an identical encoder/decoder in web/scp.js.
"""
import re
from dataclasses import dataclass, field

VERSION = "SCP/1"

CLIENT_COMMANDS = {"HELLO", "SEND", "PING", "BYE"}
SERVER_COMMANDS = {"WELCOME", "MSG", "ACK", "SYNCED", "PRESENCE", "UPDATE", "PONG", "ERROR"}
ALL_COMMANDS = CLIENT_COMMANDS | SERVER_COMMANDS

_START_LINE = re.compile(r"^SCP/1 ([A-Z]+)$")
_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")


class ProtocolError(Exception):
    """Raised when a frame breaks the SCP/1 rules (bad encapsulation)."""


@dataclass
class Frame:
    command: str
    headers: dict = field(default_factory=dict)   # keys stored lower-case
    body: str = ""

    def get(self, name: str, default=None):
        """Case-insensitive header lookup: frame.get("Msg-Id")."""
        return self.headers.get(name.lower(), default)


def encode(command: str, headers: dict | None = None, body: str = "") -> str:
    """Build one SCP/1 frame (a string) ready to be sent in a WebSocket frame."""
    if command not in ALL_COMMANDS:
        raise ProtocolError(f"unknown command {command!r}")
    body_bytes = body.encode("utf-8")
    lines = [f"{VERSION} {command}"]
    for name, value in (headers or {}).items():
        value = str(value)
        if not _HEADER_NAME.match(name) or "\n" in value or "\r" in value:
            raise ProtocolError(f"illegal header {name!r}")
        lines.append(f"{name}: {value}")
    lines.append(f"Content-Length: {len(body_bytes)}")
    return "\n".join(lines) + "\n\n" + body


def decode(text: str) -> Frame:
    """Parse and VALIDATE one SCP/1 frame. Raises ProtocolError if malformed."""
    head, sep, body = text.partition("\n\n")
    if not sep:
        raise ProtocolError("missing blank line between headers and body")

    lines = head.split("\n")
    m = _START_LINE.match(lines[0])
    if not m:
        raise ProtocolError("bad start line (expected 'SCP/1 COMMAND')")
    command = m.group(1)
    if command not in ALL_COMMANDS:
        raise ProtocolError(f"unknown command {command}")

    headers = {}
    for line in lines[1:]:
        name, colon, value = line.partition(": ")
        if not colon or not _HEADER_NAME.match(name):
            raise ProtocolError(f"bad header line {line!r}")
        headers[name.lower()] = value

    if "content-length" not in headers:
        raise ProtocolError("missing Content-Length")
    try:
        declared = int(headers["content-length"])
    except ValueError:
        raise ProtocolError("Content-Length is not a number")
    if declared != len(body.encode("utf-8")):
        raise ProtocolError(
            f"Content-Length mismatch (declared {declared}, got {len(body.encode('utf-8'))})")

    return Frame(command, headers, body)


# ---- helpers to convert the "To" header <-> internal dict -------------------
def format_to(to: dict) -> str:
    """{'kind': 'user', 'id': 'zeina'} -> 'user:zeina'"""
    return f"{to['kind']}:{to['id']}"


def parse_to(value: str | None) -> dict:
    """'group:3' -> {'kind': 'group', 'id': '3'}"""
    if not value or ":" not in value:
        raise ProtocolError("To header must look like user:<name> or group:<id>")
    kind, _, ident = value.partition(":")
    if kind not in ("user", "group") or not ident:
        raise ProtocolError("To header must look like user:<name> or group:<id>")
    return {"kind": kind, "id": ident}
