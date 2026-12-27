# Kinds and index cache

`memd` stores and indexes all 7 typed memory kinds (`fact`, `episode`, `intent`, `skill`, `trait`, `narrative`, `belief`) with full v1 metadata (`channel_id`, `subject_ids`, `valid_to`, `source_type`, `payload`) and accelerates reads with a rebuildable, owner-only per-agent index cache.

## Sub-features

- `typed-kinds-crud` creates, reads, patches, pins, forgets, filters (`?kind=`), exports, imports, and backs up all 7 memory kinds with full v1 metadata.
- `payload-validation` accepts nested JSON objects/arrays/strings/bools/i64/f64 and rejects `null` or integers outside signed 64-bit range with `400`.
- `patch-clear-nullable` clears `channel_id` and `valid_to` when patched with `null` while leaving omitted fields unchanged.
- `priming-kind-valid-to` emits `kind="<kind>"` on every `<memory>` block and appends `valid_to="..."` (plus `overdue="true"` when past `now`) only when set.
- `index-cache-warm-hit` caches parsed records and BM25 postings at `<XDG_CACHE_HOME>/botd-mem/index/<agent>.idx` (mode `0600`) for warm reads.
- `index-cache-failsafe` transparently rebuilds from `minds/<agent>/*.md` if the cache is missing, stale, corrupt, symlinked, or wrong mode (`!= 0600`).
- `cli-reindex` rebuilds and verifies caches offline via `memd reindex [--agent <name>]`.

## How to get to it (user POV)

- `POST /v1/memories`, `GET /v1/memories?kind=<kind>`, `GET /v1/memories/<id>`, `PATCH /v1/memories/<id>`, `POST /v1/prime`, `GET /v1/export`, `POST /v1/import` over the Unix socket.
- `memd mcp` tools `memory_remember`, `memory_edit`, `memory_recall`, and `memory_prime`.
- CLI subcommand `memd reindex [--agent <name>]` when no `memd serve` process holds the `minds/` lock.

## Driving it with ctl.sh

Preconditions: baseline instance launched with `ctl.sh launch --run-id "$RUN_ID"` and `ctl.sh doctor` healthy.

- **Create typed intent with metadata:** run `ctl.sh drive --run-id "$RUN_ID" POST /v1/memories '{"kind":"intent","content":"ship phase 1","valid_to":"2020-01-01T00:00:00Z","payload":{"priority":1}}'` and confirm `201` with a canonical UUID.
- **Filter by kind:** run `ctl.sh drive --run-id "$RUN_ID" GET '/v1/memories?kind=intent'` and confirm only `intent` records are returned.
- **Verify priming XML:** run `ctl.sh drive --run-id "$RUN_ID" POST /v1/prime '{"event":{"text":"phase 1"}}'` and confirm `kind="intent"`, `valid_to="2020-01-01T00:00:00Z"`, and `overdue="true"`.
- **Clear nullable field via PATCH:** run `ctl.sh drive --run-id "$RUN_ID" PATCH "/v1/memories/<id>" '{"valid_to":null}'` and confirm `valid_to` is `null` in the response and omitted from disk front matter.
- **Verify automated suites:** run `python3 -B tests/kinds_test.py <memd-bin>` and `python3 -B tests/index_cache_test.py <memd-bin>` and confirm both exit `0`.

## Gotchas

- Plain `fact` records without extra metadata must keep legacy canonical front matter and omit `valid_to` from `<memory>` XML so pinned `exchanges.json` hashes stay unchanged.
- `memd reindex` takes the exclusive `minds/` directory lock and must run offline when `memd serve` is stopped.
- Each agent in `access.json` must have a distinct `token_sha256`.
