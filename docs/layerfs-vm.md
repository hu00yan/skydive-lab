# LayerFS in a VM: live fork, rollback and branch reproduction

Measured 2027-01-01 on `egress-a` (8 vCPU / 31 GB, KVM) inside a small QEMU
guest. LayerFS runs **inside the VM** (store, daemon, FUSE-mounted workspace
and the workload all live in the guest); the host only runs QEMU. Scope: a
running workload is snapshotted mid-flight into a commit, two branches are
forked from that commit, one branch is rolled back to it, and both branches
are shown to reproduce exactly the same tree.

## The VM

| item | value |
| --- | --- |
| hypervisor | QEMU with KVM, 2 vCPU (AMD EPYC), 3 GB RAM |
| guest | Ubuntu 25.10 cloud image, kernel `6.17.0-40-generic` |
| disk | qcow2 overlay on `~/virtax-vm/base.qcow2` (784 MB read-only base); overlay grew to **641 MB** |
| LayerFS | `2.0.1` linux-x86_64 bundle inside the guest (`v2.0.0` has no Linux assets; 2.0.1 is the nearest release) |
| store | SQLite under `LAYERFS_ROOT=~/lfroot`, project `vmstore/skydive-lab` |
| workload | `hu00yan/skydive-lab` cloned in the guest: 1704 files, 13.2 MiB logical, 18.7 MB on disk |

Boot recipe (host side):

```bash
qemu-img create -f qcow2 -F qcow2 -b ~/virtax-vm/base.qcow2 disk.qcow2 8G
cloud-localds seed.img user-data meta-data     # ssh key of boxd@egress-a
qemu-system-x86_64 -enable-kvm -cpu host -smp 2 -m 3G \
  -drive file=disk.qcow2,if=virtio -drive file=seed.img,format=raw,if=virtio \
  -netdev user,id=n0,hostfwd=tcp:127.0.0.1:2223-:22 -device virtio-net-pci,netdev=n0 \
  -display none -serial file:console.log -pidfile qemu.pid -daemonize
```

### Two Linux gotchas worth knowing

1. **Release layout matters.** `layerfs` looks for the daemon at
   `<root>/bundle/linux-x86_64/layerfs-daemon`, where `<root>` is the folder
   above `bin/layerfs`. Put the bundle as `~/lf/bin/layerfs` plus
   `~/lf/bundle/linux-x86_64/{layerfs-daemon,layerfs-sandbox-helper,runtime}`
   (the 416 MB tarball also carries a 1.1 GB `sandbox-image.tar` that host
   mounts do not need).
2. **The Linux release has no machine adapters.** `layerfs home init` creates
   no machine record, and `workspace mount --host` fails with
   `no machine named linux-host (NotFound)`. Creating the record by hand fixes
   it (`~/.layerfs/home/machine/linux-host/record.json`):

   ```json
   {"v":1,"name":"linux-host","platform":"host","home_id":"<id from layerfs.json>","created":1798794560896}
   ```

   The same applies on the host; `machine list`, `machine get`, `sandbox
   create` and `machine create` are all refused on the Linux build
   (`no machine adapters`), so `--host` FUSE mounts are the working path.
   FUSE needs `/dev/fuse` and a normal login session: mounts made from a
   `boxd machine exec` shell do not survive the shell, so the demo runs over
   SSH inside the guest.

## Demo sequence (one run, inside the guest)

`~/vmbench.py` (kept at `/home/boxd/lfvm/vmbench.py` on egress-a):

1. `project init vmstore/skydive-lab ~/src/skydive-lab` — 306.7 ms, store
   becomes 6036 KB (0.32× the 18.7 MB checkout).
2. `branch fork vmstore/skydive-lab live` — 19.0 ms; `workspace mount ... live
   --host --path ~/ws/live` — 73.5 ms.
3. A background "agent run" writes 1500 small files into the mounted
   workspace (`sim-out/work-*.txt`) and keeps going.
4. **Fork point while the writer is still running** (300 files written,
   `writer_running_at_snapshot=true`): `workspace commit host:live -m "fork
   point (mid-workload)"` — 34.9 ms, commit `123200d04a879d`.
5. **While the writer is still running**: `branch fork ... branch-a live --at
   123200d0` (19.7 ms) and `branch fork ... branch-b live --at 123200d0`
   (22.0 ms). The writer finishes afterwards and commits post-fork work on
   `live` (commit `126af3e7bb0bc8`, 60.4 ms).
6. **Both branches reproduce the same point**: mounting `branch-a` and
   `branch-b` each gives tree digest `6a632b883e7b…` over 2087 entries — the
   same digest as the fork point. Both are then diverged (`branch-a-note.txt`
   vs `branch-b-note.txt`, commit 25.6 / 22.4 ms), and their digests become
   different (`ed6b9fe…` vs `13761d5…`) while both still carry the fork-point
   tree.
7. **Rollback to the fork point**: `branch fork ... rolled-back live --at
   123200d0` (16.2 ms) + mount (56.8 ms) = **73.0 ms**; the mounted tree's
   digest is `6a632b883e7b…` again (`rollback_equals_fork_point=true`).
   Dropping uncommitted work instead (`workspace unmount --discard` + remount)
   takes **74.8 ms** and returns the post-fork head digest `13406d9c…`.

Raw run: `/home/boxd/vmbench.json` in the guest (copy: `~/lfvm/` on egress-a).

## Timings (inside the VM, 2 vCPU)

| operation | median | min–max | n |
| --- | --- | --- | --- |
| `branch fork` from head | **16.7 ms** | 13.8–20.5 | 10 |
| `branch fork --at <old commit>` (rollback shape) | **17.6 ms** | 17.1–20.4 | 5 |
| `workspace mount --host` (FUSE) | 57.1 ms | 53.4–59.0 | 5 |
| `workspace unmount` | 17.3 ms | 17.3–20.3 | 5 |
| `workspace commit` of one small file | 14.8 ms | 14.2–21.1 | 5 |
| commit of the 300-file fork-point snapshot | 34.9 ms | — | 1 |
| commit of the post-fork run | 60.4 ms | — | 1 |
| **rollback to fork point** (`fork --at` + mount) | **73.0 ms** | — | 1 |
| rollback by `unmount --discard` + remount | 74.8 ms | — | 1 |
| naive baseline: full `cp` of the checkout | 160.8 ms | — | 1 |
| naive baseline: hardlink clone (`cp -al`) | 28.6 ms | — | 1 |

A fork is a metadata operation (~17 ms, no data copied); rollback is a fork
plus a mount (~73 ms). A full copy of the same 18.7 MB checkout is 161 ms and
costs 18.7 MB.

## Disk overhead (du inside the guest)

| state | store KB | delta |
| --- | --- | --- |
| empty store + home | ~20 | — |
| after `project init` (1704 files, 13.2 MiB) | 6036 | +6016 (0.32× checkout) |
| after `branch fork live` | 6040 | **+4** |
| after fork-point commit (1500-file run in flight, 300 files captured) | 6536 | +496 |
| after `branch fork branch-a` / `branch-b` | 6536 | **+0 / +0** |
| after 10 forks from head | 6584 | **≈0 total** |
| after 5 forks `--at` an old commit | 6588 | **+4 total** |
| after post-fork commit (1500 files) | 7572 | +1036 |
| after branch-a / branch-b commits and unmounts | 6600 | (SQLite reclaim) |
| after rollback branch | 6596 | **−4** |
| after removing the 15 scratch branches and 5 commits | 6616 | — |
| final store for the repo + 5 branches + 4 commits | **6.5 MB** | **0.35× the 18.7 MB checkout** |

Branches themselves are free: content-addressed dedupe means a new branch or a
rollback branch adds no blocks; only newly written content grows the store
(the ~500 KB for the 300-file snapshot and ~1 MB for the 1500-file run).
VM footprint: the qcow2 overlay is 641 MB (Ubuntu base + 80 MB LayerFS bundle
+ 19 MB repo + 6.5 MB store), the read-only backing image is 784 MB.

## What it shows

- Forking and rolling back a live LayerFS workspace **inside a VM** is a
  ~17 ms / ~73 ms metadata operation; branches cost no disk.
- A commit taken while a workload is mid-write is a consistent snapshot: both
  branches forked from it reproduce the identical tree digest, diverge
  independently, and rolling back to that commit restores the digest exactly.
- The overhead inside the VM is dominated by the FUSE mount startup (~57 ms),
  not by fork or rollback; a single QEMU guest with 2 vCPU and 3 GB RAM is
  enough to run the store, daemon, mounts and workload together.

## Reproduce / clean up

```bash
# inside the guest (ssh -p 2223 boxd@127.0.0.1), or on egress-a
export PATH=$HOME/lf/bin:$PATH LAYERFS_CALLER=demo LAYERFS_ROOT=$HOME/lfroot
python3 ~/vmbench.py      # full fork/rollback demo -> JSON
python3 ~/vmbench2.py     # repeated fork/mount/commit timings
# host: stop the VM
kill $(cat ~/lfvm/vm/qemu.pid)
```
