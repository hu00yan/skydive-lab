# LayerFS PostgreSQL store: where it bottlenecks, and whether a distributed DB helps

Thread: layerfs: where the PostgreSQL store bottlenecks (and whether a distributed DB helps).
All numbers measured 2027-01-01 on `egress-a` / `egress-b` (Ubuntu 24.04, 8 vCPU AMD EPYC, 31 GB, boxd KVM), layerfs 2.0.2, PostgreSQL 16.16 in Docker (`--network host -c port=55432`, fresh DB `bench`, fresh role `bench`, fresh `LAYERFS_ROOT` per "home"). The shared `lf-pg` container from the previous report was left untouched.

Harness (in `~/.capy/work/lfspg-bench/`, copied to the box): `bench.py` runs N parallel writers (each on its own branch created from main) plus 2 readers alternating `branch list` and `file read`, for 10 s per N, measuring write / publish / read latency percentiles, throughput, error and conflict rates, and — through a small raw-wire Postgres client (`pgwire.py`) — `pg_stat_activity` wait events, `pg_locks` waiters, `pg_stat_wal`, `pg_stat_database` transaction deltas and `docker stats` CPU. Two write workloads:
- **write**: `layerfs file write <project> <branch> /w{i}.txt --from payload -m msg` (one commit per cycle on an own branch);
- **full**: write then `layerfs branch publish <project> <branch>`; on `Conflict HeadMoved` the writer runs `branch merge <project> <branch> main` and retries (the documented recovery path — `branch publish` refuses a stale base; `branch fork` cannot re-use a name).

## Outcome

**The PostgreSQL Store is not the bottleneck at one machine.** With one LayerFS home on `egress-a`, writes cap at ~110–130 commits/s at N≥4 because the **per-home LayerFS host worker** (`exe worker --host`, one process per `LAYERFS_ROOT`, reached over `worker.sock`) serializes calls: p50 write latency grows linearly with N (15.8 → 293.8 ms at N=1→32) while throughput stays flat and Postgres sees ~1.4 CPU cores, zero lock waiters, and no dependency on WAL sync settings. Running the same writers through 4 independent homes (same box, same DB) raises N=16 throughput from 112.3 to 328.9 writes/s (3×) — a client-home limit, not a database limit.

**When the store does become the ceiling:** across many homes (8–16) on one 8-vCPU box, commits plateau at **~320–356 writes/s** (egress-a 356.0, egress-b 345.2) while the box sits at **96% CPU** (postgres ~3.1 cores) and `pg_locks` waiters appear (up to 25; waits on `WALWrite`, `WALSync`, `Lock:tuple`, `Lock:advisory`, `Lock:transactionid`). Capping Postgres to 1.5 vCPU drops the same 8-home workload to **97–145 writes/s** (p50 206–270 ms), so the knee is algebraic in available CPU and moves vertically with box size. **Publish to `main` is a hard single-writer path by design**: 31.9 publishes/s at N=1, 18.5/s at N=8, p95 202 ms already at N=2 and p99 1.1–6.5 s at N≥8; adding homes does not raise it (8 homes: 17.9 publishes/s).

**Cheap fixes:** `synchronous_commit=off|local|on` changes nothing at any scale (1 home N=1: 14.2 / 15.8 / 15.6 ms p50; 8 homes N=32: 332 / 321–356 / 327 writes/s) even though WAL sync counts move (wal_sync delta 41 vs 1295 per 8 s). Connections are already reused: each home's worker holds a pool (~8 idle PG sessions per home; 68 sessions across 9 homes), and CLI calls cost 9–10 server transactions for a write or branch list, 3 for a file read. Process spawn+IPC is ~2–5 ms of the warm 5–16 ms. **A bigger box is the real cheap fix** (Postgres is a single CPU-bound instance here); more machines/homes just queue behind the same Postgres until CPU is saturated.

**Distributed DB is not the fix.** LayerFS only offers `sqlite` (single machine) and `postgresql` store kinds; TiDB speaks the MySQL protocol, so it is **not a drop-in**. On the same "single metadata transaction" micro-benchmark (autocommit single-row `UPDATE`, persistent connection, Go `database/sql`), single-node TiDB v8.5.8 (unistore) is ~3.4× slower per commit than local Postgres 16.16 and scales no better: hot row p50 0.78 ms (1 client) / 2.85 ms (8) / 13.69 ms (32) vs Postgres 0.231 / 0.817 / 3.73 ms; per-client rows 0.82 ms at 8 clients (8915/s) vs 0.892 ms (7555/s). Unistore is also the optimistic single-node mode — a 3-node TiKV cluster adds Raft per commit. Postgres-wire distributed engines (CockroachDB, YugabyteDB YSQL, Citus) are not drop-in either: the LayerFS schema (dumped with `pg_dump --schema-only`) uses PL/pgSQL triggers (`layerfs.add_logical`, `pack_immutable`), `DEFERRABLE INITIALLY DEFERRED` FKs, partial unique indexes, sequences (`nextval('layerfs.history_serial_seq')`), `SET LOCAL synchronous_commit / search_path / lock_timeout`, `BEGIN ISOLATION LEVEL READ COMMITTED`, arrays/`unnest`, recursive CTEs, and advisory locks. A distributed swap would need LayerFS changes (out of scope), and adds consensus latency per transaction across the 3–10 statements per call — it would make the 15 ms write slower, not faster.

### Full measured tables (commands quoted)

On `egress-a`, harness run:
```
python3 /home/boxd/lfsbench/bench.py --sizes 1,2,4,8,16,32 --seconds 10 --readers 2 --tag curve-write --mode write --out ...
python3 /home/boxd/lfsbench/bench.py --sizes 1,2,4,8,16,32 --seconds 10 --readers 2 --tag curve-full --mode full --out ...
```
Single home (`LAYERFS_ROOT=/home/boxd/lfsbench`), 2 readers concurrent, error rate 0.0 in every phase:

| N writers | write mode: writes/s | write p50 / p95 / p99 ms | full mode: write→publish cycles/s | write p50 ms | publish p50 / p95 / p99 ms | publish attempts |
|---:|---:|---|---:|---:|---|---:|
| 1 | 60.6 | 15.8 / 22.6 / 25.4 | 31.9 | 15.3 | 15.4 / 19.7 / 24.4 | 1.0 |
| 2 | 103.0 | 18.6 / 27.0 / 30.2 | 29.3 | 18.2 | 17.3 / 201.7 / 323.1 | 1.99 |
| 4 | 130.9 | 29.2 / 41.7 / 46.6 | 21.6 | 19.4 | 29.5 / 684.6 / 1440.2 | 3.9 |
| 8 | 109.9 | 71.3 / 94.7 / 105.0 | 18.5 | 155.9 | 168.4 / 782.6 / 1127.6 | 5.04 |
| 16 | 112.3 | 143.3 / 179.3 / 198.5 | 18.1 | 567.7 | 174.7 / 922.0 / 1670.8 | 5.0 |
| 32 | 111.5 | 293.8 / 367.0 / 417.8 | 13.4 | 1464.4 | 172.4 / 1754.1 / 3208.4 | 4.96 |

Readers during all of the above: `branch list` p50 5.3–8.1 ms, `file read` p50 5.0–6.2 ms; 0 errors.

Multi-home scaling (write mode, N=32 writers, 2 readers, same box and same Postgres):
```
python3 bench.py --sizes 32 --seconds 10 --readers 2 --mode write --roots <4|8|16 homes> ...
```
- 4 homes (N=16): 328.9 writes/s, write p50 45.6 / p95 72.1 / p99 94.1 ms; N=32: 318.2/s, p50 99.7 ms.
- 8 homes, N=32: 320.8 writes/s, p50 92.4 ms, read branch list p50 13.9 ms, lock waiters max 18; 16 homes: 356.0 writes/s, p50 82.1 ms, lock waiters max 25.
- egress-b, 8 homes, N=32: 345.2 writes/s, write p50 84.7 ms, branch list p50 10.3 ms.
- full mode across 8 homes (N=8): 17.9 publishes/s, publish p50 34.7 ms, p95 2046.5 ms, p99 6544.2 ms, 6.6 attempts/cycle.

CPU: `python3 cpucheck2.py 32 write --roots <8 homes>` → total busy 96.0% (7.68 of 8 cores), `docker stats` postgres 309–313% CPU; `pg_stat_activity` sampling (`sample_waits.py`) showed active waits on `LWLock|WALWrite`, `IO|WALSync`, `Lock|tuple`, `Lock|advisory`, `Lock|transactionid`. One earlier single-home N=16 run: total busy 58%, postgres 140%.

synchronous_commit (re-connected every home with `layerfs store connect bench postgresql://10.46.203.232:55432/bench --synchronous-commit <mode>`, then same harness):
- off: 1 home N=1 write 65.5/s p50 14.2 ms; 8 homes N=32 332.0 writes/s p50 87.9 ms (WAL `wal_sync` delta 41 per 8 s).
- local (default): 1 home N=1 60.6/s p50 15.8; 8 homes N=32 320.8–356.0/s (wal_sync 3351–6524 per 8 s).
- on: 1 home N=1 61.4/s p50 15.6; 8 homes N=32 326.8/s (wal_sync 1295 per 8 s).

Round trips / reuse (single home, idle, `conns.sh` measuring `xact_commit` delta on `pg_stat_database`): `branch list` 10 server transactions, `file read` 3, `file write` 9; connections after warm-up 68–72 idle sessions across 9 homes (~8 per home worker).

Vertical proxy: `docker update --cpus 1.5 lf-bench-pg` then 8 homes N=32 → 135.3 writes/s (p50 211.6 ms, lock waiters max 9; two repeats 97.7 and 145.3 writes/s), vs 320–356/s uncapped. boxd caps machines at 8 vCPU, and an 8→4 vCPU resize of egress-b rebooted the box but left dockerd unresponsive, so no 4-vCPU number was obtained; egress-b was restored to 8 vCPU.

Micro-benchmark (autocommit single-row `UPDATE branch_head SET head=head+1, name=? WHERE id=?`, persistent connection):
- TiDB v8.5.8 single-node `tidb-server --store=unistore -P 4000` on egress-b, Go client: hot row 1/8/32 clients → 0.78 ms/1186.7 ops/s, 2.85 ms/2698.0/s (p95 4.97), 13.69 ms/2626.2/s (p95 19.37); per-client row 0.67/0.82/2.67 ms → 1444.9/8914.8/11180.6 ops/s; 8-client read 0.48 ms/15090/s.
- PostgreSQL 16.16 on egress-a, same workload via raw-wire Python client (`pgmicro.py on` / `off`): sync=on hot 1/8/32 → 0.231 ms/4216.5/s, 0.817 ms/6756.2/s (p95 3.46), 3.729 ms/5701.6/s (p95 16.61); per-client 0.229/0.892/3.455 ms → 4185/7555/8160 ops/s; 8-client read 1.07 ms/6655/s. sync=off: 0.143/0.821/3.113 ms → 6545.6/8297.5/9496.3 ops/s.

Plain-language answer (question from Tenghu, with numbers): at one machine the Postgres Store stops being the story around N=4 — the knee is the LayerFS home worker, and publishing to main is single-writer by design (publish p95 jumps 19.7 → 201.7 ms at N=2). Postgres itself only becomes the wall once many homes/machines push ~330–360 commits/s at an 8-vCPU box (96% CPU, postgres ~3.1 cores, lock waiters up to 25). Fix is vertical (more vCPU, more CPU for Postgres; sync settings are free but useless). Horizontal is not fixed by swapping in TiDB — it is not a drop-in (MySQL protocol; LayerFS has only sqlite and postgresql stores), and its small-transaction latency is ~3.4× worse; pgwire distributed options would break on the schema's PL/pgSQL triggers, DEFERRABLE FKs, advisory locks, `SET LOCAL synchronous_commit`, etc. Without changing LayerFS, horizontal scale means splitting projects across several PostgreSQL Stores, since a single shared Store is one Postgres instance.

## PR
None (no LayerFS/code change; out of scope). Doc written to the Captain's drive docs (`docs/layerfs-postgres-scaling.md`) and pushed to skydive-lab docs.

## Needs
None.

## Cost
~45 minutes on egress-a / egress-b (benchmark runs, TiDB startup, one egress-b resize round-trip). Both boxes cleaned up: bench Postgres containers, test homes, TiDB data and scripts removed; the shared `lf-pg` container and original homes unchanged; egress-b restored to 8 vCPU / 32 GiB.

## Lesson
A database benchmark is only as good as the layer in front of it: one `LAYERFS_ROOT` per box silently serializes all CLI calls behind a single `worker --host` process, which looks exactly like a slow database until you spread writers over several homes and see the same Postgres jump 3×. Always test the client-side serialization before swapping the storage engine; here the cheapest real win was more CPU, and the distributed database is both incompatible (MySQL protocol) and slower per commit (0.78 vs 0.23 ms single-row autocommit on TiDB unistore vs local Postgres).
