# Blood reference binary (thin wrapper)

Per `AGENTS.md` rule 10, `bench/concurrency-arena` is not duplicated into this repository. Both Blood variants are built directly from `anomalyco/blood` at pinned commit `eb253428cc8e7a235a23489dd9d0a4cc4226c110` (package `bench/concurrency-arena`, entry `bench.conc.main`, zero `unsafe` in `.blood` sources).

That pinned commit includes:

- `bench/concurrency-arena` (`http-server`, `http-client`, `ws-server`, `ws-client`, `stop`)
- PR #8296 (`823aeaf7b23`): releases drained `WsClient` `rx`/`tx` buffers in `pkg/http/ws_client.blood` instead of retaining empty capacity across idle upgraded connections
- PR #8329 (`b03a69e80eb`): reuses a shard-local 512-byte scratch `rx` buffer in `bench/concurrency-arena/src/http_arena.blood` and resets drained per-connection `rx` buffers to `Bytes.new()`
- PR #9199 (`eabab234755`): Linux `SOCK_NONBLOCK` connect, single-slice `send(2)` in `send_vectored2`, and 512-event Linux epoll batch
- PR #9235 (`792f3d06ced`): `PoolTasks` client shard startup barrier, bounded poll drain, packed arena structs (`32`/`48`/`120 B`), zero-alloc `GET` classifier, and compact `WsClient` (`96 B` inline) with zero-copy receive and scratch send
- PR #9262 (`eb253428cc8`): lossless `bsqlite` `open_memory` `keep_main` commit optimizations (shared pin with `workflows-10k`)

Because `bench/concurrency-arena` sits outside the root `workspace.blood` and `blood load` requires real directories rather than symlinks, export `std`, `pkg`, and `bench/concurrency-arena` from `eb253428cc8e7a235a23489dd9d0a4cc4226c110` into a temporary workspace directory, generate `workspace.blood` with `std` first followed by all `**/package.blood` sorted, and build with:

```sh
python3 - <<'PY'
import pathlib
members = sorted(str(p.parent) for p in pathlib.Path(".").rglob("package.blood"))
members.remove("std")
members.insert(0, "std")
lines = ["Workspace {", "    members: [", *(f'        "{m}"' for m in members), "    ]", "}"]
pathlib.Path("workspace.blood").write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood load --stage-only .
BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen check bench/concurrency-arena/
BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release bench.conc.main -o blood-c10k-rel
BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release --lto=thin bench.conc.main -o blood-c10k-thin
```

`../run.sh` automates pinned-commit verification, workspace staging, building, `0 %zmm` verification, and running `../harness.py` when `BLOOD_REPO` (or `--blood-repo`) is supplied.