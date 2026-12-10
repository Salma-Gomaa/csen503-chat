# Benchmark results

Server: `http://192.168.1.4:8080` · run at 2026-12-10 02:20

## 1. Latency per application-layer protocol (sender -> recipient)

| Test | n | avg ms | p50 ms | p95 ms | max ms |
|---|---|---|---|---|---|
| SCP/1 (WebSocket) -> SCP/1 (WebSocket) | 100 | 1.79 | 1.91 | 2.44 | 2.80 |
| HTTP long-poll -> HTTP long-poll | 100 | 2.12 | 2.17 | 3.09 | 4.54 |
| SCP/1 (WebSocket) -> HTTP long-poll | 100 | 2.22 | 2.27 | 2.71 | 3.21 |
| HTTP long-poll -> SCP/1 (WebSocket) | 100 | 1.87 | 1.97 | 2.30 | 5.42 |

## 2. Scalability (group fan-out, all clients on SCP/1)

| Clients | fan-out avg ms | fan-out p95 ms | throughput msg/s |
|---|---|---|---|
| 2 | 1.76 | 2.19 | 468 |
| 5 | 1.94 | 2.54 | 560 |
| 10 | 2.33 | 3.70 | 529 |
| 25 | 2.77 | 3.24 | 476 |
| 50 | 3.66 | 4.15 | 396 |

## 3. Additional feature: direct vs group message (SCP/1)

| Test | n | avg ms | p50 ms | p95 ms | max ms |
|---|---|---|---|---|---|
| Direct message (2 users) | 100 | 1.82 | 1.88 | 2.21 | 6.00 |
| Group message (4 members) | 100 | 1.95 | 1.94 | 2.27 | 3.52 |
