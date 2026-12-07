"""
test_system.py — Automated end-to-end test of the whole system.
Owner: Yara (testing)

Run:   python tests/test_system.py
It starts a private server (temporary database, random port), connects fake
phones with BOTH protocols and checks every item of the grading checklist.
Expected output: every line "PASS" and "ALL TESTS PASSED" at the end.
"""
import asyncio
import sys
import tempfile
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from server.app import create_app          # noqa: E402
from server.config import Config           # noqa: E402
from chat_client import HttpClient, ScpClient, drain, get_token  # noqa: E402

results = []


def check(name: str, condition: bool, detail: str = ""):
    results.append(condition)
    print(f"{'PASS' if condition else 'FAIL'}  {name}" + (f"   ({detail})" if detail and not condition else ""))


async def main():
    tmp = tempfile.mkdtemp()
    app = create_app(Config(db_path=str(Path(tmp) / "test.db"), long_poll_timeout=5))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    base = f"http://127.0.0.1:{port}"
    print(f"test server on {base}\n")

    async with aiohttp.ClientSession() as s:
        # ---------------------------------------------------- registration
        tokens = {u: await get_token(s, base, u, "pass1234") for u in ("salma", "yara", "zeina", "zidan")}
        check("4 users registered and got tokens", all(tokens.values()))
        async with s.post(f"{base}/api/login", json={"username": "salma", "password": "wrong"}) as r:
            check("wrong password is rejected (401)", r.status == 401)
        async with s.post(f"{base}/api/register", json={"username": "salma", "password": "x1234"}) as r:
            check("duplicate username is rejected (409)", r.status == 409)

        # ------------------------------------------- connect both protocols
        salma = ScpClient(s, base, tokens["salma"], "salma")       # Protocol A
        yara = ScpClient(s, base, tokens["yara"], "yara")          # Protocol A
        zeina = HttpClient(s, base, tokens["zeina"], "zeina")      # Protocol B
        zidan = HttpClient(s, base, tokens["zidan"], "zidan")      # Protocol B
        await salma.connect()
        await yara.connect()
        await zeina.start()
        await zidan.start()
        async with s.get(f"{base}/api/stats") as r:
            st = await r.json()
        check("all clients connected (2 WS + 2 HTTP)",
              st["connections"]["ws_connections"] == 2 and st["connections"]["http_clients"] == 2,
              str(st["connections"]))

        # ------------------------------------------------ direct messages
        ack = await salma.send("user:yara", "hi yara")
        got = await drain(yara.inbox, 1)
        check("WS -> WS direct message delivered", got and got[0]["body"] == "hi yara")
        check("sender receives ACK with a seq number", ack["seq"] > 0 and not ack["duplicate"])
        await drain(salma.inbox, 1)                                 # salma's own echo

        res = await zeina.send("user:salma", "hello from HTTP")
        got = await drain(salma.inbox, 1)
        check("HTTP -> WS direct message delivered (protocols interoperate)",
              got and got[0]["body"] == "hello from HTTP" and res["status"] == 201)
        await drain(zeina.inbox, 1)

        await yara.send("user:zidan", "hi zidan, Arabic test: مرحبا 👋")
        got = await drain(zidan.inbox, 1)
        check("WS -> HTTP direct message delivered (UTF-8 intact)",
              got and got[0]["body"] == "hi zidan, Arabic test: مرحبا 👋")
        await drain(yara.inbox, 1)
        check("a DM is NOT delivered to other users", zeina.inbox.empty())

        # ------------------------------------------------------- group chat
        g = await zeina.create_group("team", ["salma", "yara", "zidan"])
        check("group created with 4 members", len(g["members"]) == 4, str(g))
        await asyncio.sleep(0.2)
        await salma.send(f"group:{g['id']}", "group hello")
        ok = True
        for c in (salma, yara, zeina, zidan):
            got = await drain(c.inbox, 1)
            ok = ok and bool(got) and got[0]["body"] == "group hello"
        check("group message reaches all 4 members exactly once", ok and all(
            c.inbox.empty() for c in (salma, yara, zeina, zidan)))

        # ----------------------------------------------------- duplication
        cid = uuid.uuid4().hex
        a1 = await salma.send("user:yara", "only once", cid=cid)
        a2 = await salma.send("user:yara", "only once", cid=cid)      # retry with same id
        got = await drain(yara.inbox, 2, timeout=1.5)
        check("WS retry with same Msg-Id is not duplicated",
              len(got) == 1 and a2["duplicate"] and a1["seq"] == a2["seq"], f"got {len(got)}")
        await drain(salma.inbox, 5, timeout=0.5)
        cid = uuid.uuid4().hex
        r1 = await zidan.send("user:yara", "http once", cid=cid)
        r2 = await zidan.send("user:yara", "http once", cid=cid)
        got = await drain(yara.inbox, 2, timeout=1.5)
        check("HTTP retry with same cid is not duplicated (201 then 200)",
              len(got) == 1 and r1["status"] == 201 and r2["status"] == 200 and r2["duplicate"])
        await drain(zidan.inbox, 5, timeout=0.5)

        # ----------------------------------------- offline -> instant sync
        last = yara.last_seq
        await yara.close()
        await asyncio.sleep(0.2)
        for i in range(3):
            await salma.send("user:yara", f"while offline {i}")
        await drain(salma.inbox, 3)
        yara2 = ScpClient(s, base, tokens["yara"], "yara")
        yara2.last_seq = last
        await yara2.connect()                               # reconnect with Last-Seq
        got = await drain(yara2.inbox, 10, timeout=1)
        check("reconnecting client gets exactly the 3 missed messages, in order",
              [m["body"] for m in got] == [f"while offline {i}" for i in range(3)],
              str([m["body"] for m in got]))

        # HTTP client offline
        await zidan.close()
        await salma.send("user:zidan", "zidan was offline")
        await drain(salma.inbox, 1)
        zidan2 = HttpClient(s, base, tokens["zidan"], "zidan")
        zidan2.last_seq = zidan.last_seq
        await zidan2.start()
        got = await drain(zidan2.inbox, 5, timeout=1)
        check("HTTP client syncs missed message on its first poll",
              [m["body"] for m in got] == ["zidan was offline"])

        # ------------------------------------- abrupt close of one client
        try:   # kill the TCP connection: no BYE, no WebSocket close frame (like a phone losing Wi-Fi)
            salma.ws._response.connection.transport.abort()
        except AttributeError:                               # other aiohttp versions
            await salma.close()
        await asyncio.sleep(0.5)
        await yara2.send("user:zeina", "still working?")
        got = await drain(zeina.inbox, 1)
        check("after one socket is killed, other clients keep chatting", got and got[0]["body"] == "still working?")
        async with s.get(f"{base}/api/stats") as r:
            st = await r.json()
        check("server noticed the killed socket (sockets_closed >= 2)", st["totals"]["sockets_closed"] >= 2,
              str(st["totals"]))
        await drain(yara2.inbox, 1)

        # -------------------------------------- malformed frames (encapsulation)
        for bad in ["hello", "SCP/1 SEND\nMsg-Id: x\nContent-Length: 99\n\nshort",
                    "SCP/1 NOPE\nContent-Length: 0\n\n", "SCP/1 SEND\nbadheader\nContent-Length: 0\n\n"]:
            await yara2.send_raw(bad)
        await asyncio.sleep(0.3)
        check("malformed SCP/1 frames get ERROR replies", len(yara2.errors) == 4, str(yara2.errors))
        ack = await yara2.send("user:zeina", "after errors")
        check("connection still works after bad frames", ack["seq"] > 0)
        await drain(zeina.inbox, 1)
        await drain(yara2.inbox, 1)
        try:
            await yara2.send("user:nobody", "x")
            check("unknown recipient rejected", False)
        except RuntimeError:
            check("unknown recipient rejected", True)

        # -------------------------------------------- load: no loss, no dups
        clients = [ScpClient(s, base, await get_token(s, base, f"bench_t{i}", "pass1234")) for i in range(10)]
        for c in clients:
            await c.connect()
        owner = HttpClient(s, base, await get_token(s, base, "bench_t0", "pass1234"))
        grp = await owner.create_group("load", [f"bench_t{i}" for i in range(10)])
        await asyncio.sleep(0.2)
        await asyncio.gather(*(c.send(f"group:{grp['id']}", f"{i}-{k}")
                               for i, c in enumerate(clients) for k in range(10)))
        counts = []
        for c in clients:
            got = await drain(c.inbox, 100, timeout=5)
            counts.append(len({m["seq"] for m in got}) == 100 and len(got) == 100)
        check("10 clients x 10 msgs concurrently: every member got all 100, no dups", all(counts))
        for c in clients:
            await c.close()

        # ---------------------------------------------------------- stats
        async with s.get(f"{base}/api/stats") as r:
            st = await r.json()
        check("stats endpoint reports rates, bytes and totals",
              {"rates", "bytes", "totals", "connections"} <= st.keys())

        await yara2.close()
        await zeina.close()
        await zidan2.close()
    await runner.cleanup()

    print()
    if all(results):
        print(f"ALL TESTS PASSED ({len(results)}/{len(results)})")
    else:
        print(f"{results.count(False)} TEST(S) FAILED")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
