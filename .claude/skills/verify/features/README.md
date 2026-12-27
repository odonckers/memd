# memd verification map

This directory is the maintained source for verifying the user-facing behavior of `memd`. Read this index before driving `memd`, then use the matching feature file as the recipe.

## Baseline preconditions

- Pick a unique run identifier (`RUN_ID=verify-1`) and launch an isolated `memd` instance with `.claude/skills/verify/helpers/ctl.sh launch --run-id "$RUN_ID"`.
- Verify `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"` with `server.name == "memd"` and `"memory_count": 2` (baseline facts `Orchard gate opens at dawn.` and `Store every timestamp in UTC RFC3339.`).
- Confirm all scratch state and bearer tokens live strictly under `/private/tmp/memd-v.*` (macOS) or `/tmp/memd-v.*` (Linux) and never touch `.verify-artifacts/` or the operator's real `~/.local/share/botd-mem`.
- Never drive an instance that was not started by `ctl.sh launch`.

## Driving conventions

- Start every recipe from the baseline state unless its preconditions say otherwise.
- Always pass `--run-id "$RUN_ID"` to `ctl.sh` so concurrent runs never collide.
- Run HTTP over Unix socket requests through `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID"`.
- Run open MCP JSON-RPC requests through `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID"`.
- Run CLI path discovery through `.claude/skills/verify/helpers/ctl.sh paths --run-id "$RUN_ID"`.
- Inspect redacted run paths (`BINARY`, `SCRATCH_DIR`, `SOCKET`, `PID`) through `.claude/skills/verify/helpers/ctl.sh info --run-id "$RUN_ID"`.
- Capture durable evidence with `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" baseline` (using a concrete label per step).
- Always run `.claude/skills/verify/helpers/ctl.sh cleanup --run-id "$RUN_ID"` when finished, and confirm proof artifacts remain under `.verify-artifacts/$RUN_ID/` with zero bearer tokens.

## Proof and skip reporting

- Capture both the action response and the resulting observable state (API read-back plus `disk-minds.json`).
- CLI proof includes the command, stdout, stderr, and exit code (recorded in `actions.jsonl`).
- Mutation proof includes both a second API read and the on-disk Markdown file state (exact SHA-256 and raw bytes in `disk-minds.json`).
- Negative security proofs confirm both the error response (`403 forbidden` or MCP `isError: true`) and unchanged file bytes on disk.
- Report any unreachable path with the attempted command and the unmet precondition. Do not claim a skipped path is verified through another entry point.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses four H2 sections in this exact order:

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with ctl.sh` starts with `Preconditions:` and uses labeled bullets pairing each user action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

## Features

- [Paths and lifecycle](./paths-and-lifecycle.md) covers `memd paths` XDG discovery, invalid UTF-8 env refusal, `memd serve` locking, and clean shutdown.
- [Memory CRUD and pins](./memory-crud-and-pins.md) covers remembering facts, reading, editing, pinning, unpinning, and archiving into `forgotten/`.
- [Scoped access](./scoped-access.md) covers anonymous capability discovery, Bearer token enforcement, cross-mind isolation, and live policy revocation.
- [Search and priming](./search-and-priming.md) covers BM25 search, chronological pagination, standing and cued priming layers, `standing_hash` caching, and `primings.jsonl` logging.
- [Transfer, damage, and recovery](./transfer-damage-and-recovery.md) covers `/v1/export`, `/v1/import`, duplicate conflict refusal, damaged Markdown refusal, and offline `memd backup` and `memd restore`.
- [Open MCP](./open-mcp.md) covers `memd mcp` JSON-RPC handshake, tool and resource discovery, full CRUD and priming execution, credentials file enforcement, and live revocation.
- [Kinds and index cache](./kinds-and-index-cache.md) covers all 7 typed memory kinds, full v1 metadata CRUD, priming XML `kind`/`valid_to`/`overdue`, and the rebuildable `0600` index cache plus `memd reindex`.
- [Opt-in NAS TCP and remote MCP](./opt-in-nas-tcp.md) covers zero-TCP default `memd serve`, opt-in `memd serve --listen <ip:port>` dual-listener serving, `memd mcp --endpoint tcp://<ip>:<port>` with `"endpoint"` credentials binding, and multi-container Docker NAS verification (`docker/Dockerfile` + `tests/nas_docker_test.py`).
- [Human memory weights and Mechanisms 1–4](./memory-weights-and-mechanisms.md) covers FSRS DSR retrievability, the holiday-invariant active-day clock, supersession with non-fading `Was / Now / Because` change notes, IDF-weighted structured cue recall with a `0.35` relevance floor, spaced-use strengthening, and write-once outcome-only salience.
- [Dreaming consolidation, never-lost invariants, and Mechanisms 5–8](./dreaming-and-mechanisms.md) covers rule-enforced never-lost protection, fade-to-gist without deletion, prospective/procedural triggers (`POST /v1/triggers` & `why="triggered"`) with automatic skill demotion, per-mind/audience `POST /v1/dream` and `memd dream` episode consolidation with narrative grounding, and working-self active goals (`GET/POST /v1/working-self`).
