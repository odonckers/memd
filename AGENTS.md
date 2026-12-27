# memd

Follow [odonckers/conventions](https://github.com/odonckers/conventions) for shared repository rules. This file adds rules specific to `memd`.

`memd` is a pure Blood 0.0.22 workspace (`workspace.blood`) with two packages: `store/` and `daemon/`.

## Architecture rules

- Keep `store/` and `daemon/` responsibilities separate. `store/` owns linear `Store` locking, private directory checks, canonical Markdown parsing and rendering, lossless directory enumeration, `primings.jsonl` durability, and offline `backup` and `restore`. `daemon/` owns CLI entry (`memd.main`), XDG path resolution, Unix socket HTTP framing and deadlines, access policy verification, BM25 ranking, priming assembly, and the `memd mcp` stdio bridge.
- Keep `daemon/mcp_protocol.blood` pure (no host or socket effects) so every JSON-RPC 2.0 rule stays covered by `blood test --engine vm`.
- Communicate only through the owner-only Unix socket or `memd mcp`. Never read another service's files, database, or configuration.
- Preserve legacy identifiers and directory names (`botd-mem`, `botmemd:import/<agent>/<path>`, and `botmemd.one-reader.v1`) so existing memories and clients stay compatible.
- Reject symlinks, multiply linked files, non-owner modes, non-UTF-8 environment variables, and duplicate active IDs by failing closed without modifying disk state.
- Do not add network listeners or background helper daemons. `memd serve` listens on one `0600` Unix socket.

## Verification gates

Install Blood `0.0.22` (pinned in `workspace.blood` and `.github/workflows/ci.yml`) and Clang, then run from the repository root:

- `blood check`: typecheck both `store` and `daemon` packages.
- `blood test --engine vm`: run pure Blood VM unit tests in `store/store_tests.blood` and `daemon/service_tests.blood`.
- `bash tests/verify.sh`: build `memd.main`, fetch the pinned `exchanges.json` fixture, replay all 24 protocol exchanges, and run all 16 Python behavioral suites covering paths, ordering, BM25 ranking, protocol validation, raw header framing, deadlines, live policy revocation, exclusive locking, duplicate IDs, export/import, decision logs, pins, damaged files, crash recovery, open MCP, and offline backup/restore.

## Live verification skill

For end-to-end live verification against a disposable `memd` instance, use the project skill at `.claude/skills/verify/SKILL.md` (symlinked at `.opencode/skills/verify`). Its helper script `.claude/skills/verify/helpers/ctl.sh` launches an isolated daemon, checks health, drives HTTP and MCP flows, records evidence under `.verify-artifacts/`, and tears down only its own PID and scratch home while preserving proof artifacts.
