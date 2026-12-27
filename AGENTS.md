# memd

Follow [odonckers/conventions](https://github.com/odonckers/conventions) for shared repository rules. This file adds rules specific to `memd`.

`memd` is a pure Blood 0.0.22 workspace (`workspace.blood`) with two packages: `store/` and `daemon/`.

## Architecture rules

- Keep `store/` and `daemon/` responsibilities separate. `store/` owns linear `Store` locking, private directory checks, canonical Markdown parsing and rendering, lossless directory enumeration, rebuildable index caching, `primings.jsonl` durability, and offline `backup` and `restore`. `daemon/` owns CLI entry (`memd.main`), XDG path resolution, Unix socket and opt-in TCP HTTP framing and deadlines, access policy verification, BM25 ranking, priming assembly, and the `memd mcp` stdio bridge.
- Keep `daemon/mcp_protocol.blood` pure (no host or socket effects) so every JSON-RPC 2.0 rule, endpoint parser, and credentials validator stays covered by `blood test --engine vm`.
- Communicate only through the owner-only Unix socket, an explicitly opted-in `memd serve --listen <ip:port>` TCP listener, or `memd mcp`. Never read another service's files, database, or configuration.
- Preserve legacy identifiers and directory names (`botd-mem`, `botmemd:import/<agent>/<path>`, and `botmemd.one-reader.v1`) so existing memories and clients stay compatible.
- Reject symlinks, multiply linked files, non-owner modes, non-UTF-8 environment variables, and duplicate active IDs by failing closed without modifying disk state.
- Do not add background helper daemons or implicit network listeners. Default `memd serve` (with no flags) listens strictly on one `0600` Unix socket with zero TCP sockets; TCP listening is active only when `--listen <ip:port>` is explicitly passed, binds only after locking runtime and `minds/`, keeps the local `0600` Unix socket active in the same `poll` loop, and enforces the exact same 3s deadlines, HTTP/1.1 framing, and per-request `Policy.allows` bearer authentication.

## Verification gates

Install Blood `0.0.22` (pinned in `workspace.blood` and `.github/workflows/ci.yml`) and Clang, then run from the repository root:

- `blood check`: typecheck both `store` and `daemon` packages.
- `blood test --engine vm`: run pure Blood VM unit tests in `store/store_tests.blood` and `daemon/service_tests.blood`.
- `bash tests/verify.sh`: build `memd.main`, fetch the pinned `exchanges.json` fixture, replay all 24 protocol exchanges, and run all 19 Python behavioral suites covering paths, ordering, BM25 ranking, protocol validation, raw header framing, deadlines, live policy revocation, exclusive locking, duplicate IDs, export/import, decision logs, pins, damaged files, crash recovery, open MCP, offline backup/restore, typed kinds, index cache, and opt-in TCP + remote MCP.
- `python3 -B tests/nas_docker_test.py --memlib-dir ../memlib`: build multi-arch `docker/Dockerfile` images and run the two-container NAS TCP integration suite across a dedicated Docker bridge network and persistent volume.

## Live verification skill

For end-to-end live verification against a disposable `memd` instance, use the project skill at `.claude/skills/verify/SKILL.md` (symlinked at `.opencode/skills/verify`). Its helper script `.claude/skills/verify/helpers/ctl.sh` launches an isolated daemon, checks health, drives HTTP and MCP flows, records evidence under `.verify-artifacts/`, and tears down only its own PID and scratch home while preserving proof artifacts.
