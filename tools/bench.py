"""
bench.py — Performance evaluation (the 3 metrics for the report).
Owner: Zidan (performance evaluation)

Usage (server must already be running):
    python tools/bench.py                               # server on this laptop
    python tools/bench.py --server http://192.168.43.10:8080   # from a 2nd laptop over Wi-Fi

Measures
  1. LATENCY & PROTOCOL COMPARISON: average sender->recipient time for
     SCP/1-over-WebSocket vs HTTP long-polling (and mixed pairs).
  2. SCALABILITY: fan-out latency and throughput with 2, 5, 10, 25, 50 clients.
  3. ADDITIONAL FEATURE: direct message vs group-chat message latency.
Results are printed and saved to docs/benchmark_results.md (paste into README).
Sender and receiver run in the SAME process, so they share one clock:
latency = time the receiver got it - time the sender sent it.
"""
import argparse
import asyncio
import statistics
import time
import uuid
from datetime import datetime
from pathlib import Path

import aiohttp

from chat_client import HttpClient, ScpClient, drain, get_token

PASSWORD = "bench-pass"
OUT = Path(__file__).resolve().parent.parent / "docs" / "benchmark_results.md"


def summary(samples_ms: list[float]) -> dict:
    s = sorted(samples_ms)
    return {"n": len(s), "avg": statistics.mean(s), "p50": s[len(s) // 2],
            "p95": s[min(len(s) - 1, int(len(s) * 0.95))], "max": s[-1]}


async def make(session, base, name, proto):
    token = await get_token(session, base, name, PASSWORD)
    if proto == "ws":
        c = ScpClient(session, base, token, name)
        await c.connect(last_seq=10**12)   # skip history: we only want new messages
    else:
        c = HttpClient(session, base, token, name)
        c.last_seq = 10**12
        await c.start()
    return c


async def one_way(sender, receiver, to, n) -> list[float]:
    """Send n messages one at a time; measure when the receiver gets each one."""
    lat = []
    for i in range(n):
        cid = uuid.uuid4().hex
        t0 = time.perf_counter()
        await sender.send(to, f"bench {i}", cid=cid)
        while cid not in receiver.recv_times:
            await asyncio.sleep(0.0005)
            if time.perf_counter() - t0 > 10:
                raise RuntimeError("message lost during benchmark!")
        lat.append((receiver.recv_times[cid] - t0) * 1000)
    return lat


async def bench_protocols(session, base, n):
    rows = []
    # HttpClient needs a real last_seq: ask the server for the newest seq first
    for sp, rp in [("ws", "ws"), ("http", "http"), ("ws", "http"), ("http", "ws")]:
        a = await make(session, base, "bench_a", sp)
        b = await make(session, base, "bench_b", rp)
        if isinstance(b, HttpClient) or isinstance(a, HttpClient):
            await fix_http_seq(session, base, a, b)
        lat = await one_way(a, b, "user:bench_b", n)
        rows.append((f"{label(sp)} -> {label(rp)}", summary(lat)))
        await a.close()
        await b.close()
    return rows


async def fix_http_seq(session, base, *clients):
    """HTTP clients were created with last_seq=huge to skip history. Set it to
    the real newest seq so the long-poll works (send a marker message)."""
    ws = [c for c in clients if isinstance(c, ScpClient)]
    http = [c for c in clients if isinstance(c, HttpClient)]
    probe = http[0]
    ack = await probe.send("user:bench_a", "seq-probe")
    for c in http:
        c.last_seq = ack["seq"]
    for c in ws:
        await drain(c.inbox, 5, timeout=0.3)
    await asyncio.sleep(0.1)


def label(p):
    return "SCP/1 (WebSocket)" if p == "ws" else "HTTP long-poll"


async def bench_scalability(session, base, sizes, per):
    rows = []
    for n in sizes:
        clients = [await make(session, base, f"bench_s{i}", "ws") for i in range(n)]
        owner = clients[0]
        token = await get_token(session, base, "bench_s0", PASSWORD)
        h = HttpClient(session, base, token)
        group = await h.create_group(f"bench-{n}", [f"bench_s{i}" for i in range(n)])
        await asyncio.sleep(0.3)
        to = f"group:{group['id']}"
        # (a) fan-out latency: time until the LAST member receives each message
        lat = []
        for i in range(per):
            cid = uuid.uuid4().hex
            t0 = time.perf_counter()
            await owner.send(to, f"fan {i}", cid=cid)
            while not all(cid in c.recv_times for c in clients):
                await asyncio.sleep(0.0005)
                if time.perf_counter() - t0 > 10:
                    raise RuntimeError("message lost during benchmark!")
            lat.append((max(c.recv_times[cid] for c in clients) - t0) * 1000)
        # (b) throughput: everybody sends 10 messages at the same time
        t0 = time.perf_counter()
        await asyncio.gather(*(c.send(to, f"burst {k}") for c in clients for k in range(10)))
        sent = n * 10
        elapsed = time.perf_counter() - t0
        rows.append((n, summary(lat), sent / elapsed))
        for c in clients:
            await c.close()
    return rows


async def bench_dm_vs_group(session, base, n):
    a = await make(session, base, "bench_a", "ws")
    b = await make(session, base, "bench_b", "ws")
    c = await make(session, base, "bench_c", "ws")
    d = await make(session, base, "bench_d", "ws")
    token = await get_token(session, base, "bench_a", PASSWORD)
    g = await HttpClient(session, base, token).create_group("bench-dm-vs-group",
                                                           ["bench_b", "bench_c", "bench_d"])
    await asyncio.sleep(0.3)
    dm = await one_way(a, b, "user:bench_b", n)
    grp = await one_way(a, d, f"group:{g['id']}", n)
    for x in (a, b, c, d):
        await x.close()
    return [("Direct message (2 users)", summary(dm)), ("Group message (4 members)", summary(grp))]


def table(rows):
    lines = ["| Test | n | avg ms | p50 ms | p95 ms | max ms |", "|---|---|---|---|---|---|"]
    for name, s in rows:
        lines.append(f"| {name} | {s['n']} | {s['avg']:.2f} | {s['p50']:.2f} | {s['p95']:.2f} | {s['max']:.2f} |")
    return "\n".join(lines)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8080")
    ap.add_argument("--n", type=int, default=100, help="messages per latency test")
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    base = args.server.rstrip("/")
    sizes = [2, 5, 10] if args.quick else [2, 5, 10, 25, 50]
    per = 10 if args.quick else 30

    async with aiohttp.ClientSession() as session:
        print(f"Benchmarking {base} ...")
        p = await bench_protocols(session, base, args.n)
        print("1/3 protocols done")
        s = await bench_scalability(session, base, sizes, per)
        print("2/3 scalability done")
        f = await bench_dm_vs_group(session, base, args.n)
        print("3/3 DM vs group done\n")

    scal = ["| Clients | fan-out avg ms | fan-out p95 ms | throughput msg/s |", "|---|---|---|---|"]
    for n, lat, thr in s:
        scal.append(f"| {n} | {lat['avg']:.2f} | {lat['p95']:.2f} | {thr:.0f} |")
    report = "\n\n".join([
        f"# Benchmark results\n\nServer: `{base}` · run at {datetime.now():%Y-%m-%d %H:%M}",
        "## 1. Latency per application-layer protocol (sender -> recipient)", table(p),
        "## 2. Scalability (group fan-out, all clients on SCP/1)", "\n".join(scal),
        "## 3. Additional feature: direct vs group message (SCP/1)", table(f),
    ])
    print(report)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(report + "\n", encoding="utf-8")
    print(f"\nSaved to {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
