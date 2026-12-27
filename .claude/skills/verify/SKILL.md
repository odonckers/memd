---
name: verify
description: Live end-to-end verification driver for the memd Blood memory daemon across CLI commands, the owner-only Unix socket HTTP API, and the open MCP stdio bridge. Use whenever you need to launch an isolated memd instance, drive user features, capture durable evidence, and tear down cleanly.
---

# Verify memd

Use this skill to drive a real, disposable `memd` instance built from the current checkout. Every run uses its own `0700` temporary home under `/private/tmp` (macOS) or `/tmp` (Linux), its own `0600` `access.json`, `credentials.json`, and `state.json` strictly inside the disposable scratch directory, and its own `0600` Unix socket so concurrent runs never collide, real user data is never touched, and no bearer token ever lands in `.verify-artifacts/`.

Read [features/README.md](features/README.md) before driving a feature. Each feature file lists exact entry points, commands, and observable proof requirements. Always pass an explicit `--run-id` (for example `RUN_ID=verify-1`) so concurrent runs never share state.

## Launch

Build `memd.main` and start an isolated daemon with baseline seeded facts (`Orchard gate opens at dawn.` and `Store every timestamp in UTC RFC3339.`):

```sh
RUN_ID=verify-1
.claude/skills/verify/helpers/ctl.sh launch --run-id "$RUN_ID"
```

Pass `--no-seed` to start from an empty mind. Launch refuses to overwrite an already-active `--run-id`, cleans up automatically on build, readiness, or seed failure, and verifies HTTP `201` on both seed writes.

Launch succeeds only after `memd serve` binds its `0600` Unix socket and answers `GET /v1/capabilities` with HTTP `200` and `"server":{"name":"memd"}`. Full secrets (`state.json`, `access.json`, `credentials.json`) stay strictly inside the disposable scratch directory; redacted tracking metadata (`RUN_ID`, `SCRATCH_DIR`, `PID`, `BINARY`, `SOCKET`, `SEEDED`, `STATUS`) is stored under `/private/tmp/memd-verify-runs/<run-id>.env` (macOS) or `/tmp/memd-verify-runs/<run-id>.env` (Linux) with mode `0600` and zero tokens.

Always tear down with `ctl.sh cleanup --run-id "$RUN_ID"` after every run, including failed attempts.

## Doctor

Run the read-only health check before driving any feature or whenever a step behaves unexpectedly:

```sh
.claude/skills/verify/helpers/ctl.sh doctor --run-id "$RUN_ID"
```

Doctor verifies that:

- The recorded `memd serve` PID is alive and `ps` confirms it is running the launched `memd` binary.
- The Unix socket, `access.json`, and `credentials.json` exist with mode `0600`.
- `GET /v1/capabilities` returns HTTP `200` and identifies `memd`.
- An authenticated `GET /v1/memories` returns HTTP `200` and reports the expected seeded count (`memory_count >= 2` for seeded runs).

Never drive an instance that was not started by `ctl.sh launch` or that fails `ctl.sh doctor`.

## Drive

Inspect redacted run metadata (`SCRATCH_DIR`, `BINARY`, `PID`, `SOCKET`, zero tokens):

```sh
.claude/skills/verify/helpers/ctl.sh info --run-id "$RUN_ID"
```

Drive the HTTP over Unix socket API with `ctl.sh drive`:

```sh
.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET /v1/memories
.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/memories '{"kind":"fact","content":"Deploy only on green checks."}'
.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/prime '{"event":{"text":"orchard gate"}}'
```

Drive the open MCP stdio bridge (`memd mcp`) with `ctl.sh mcp`:

```sh
.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" \
	'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
	'{"jsonrpc":"2.0","method":"notifications/initialized"}' \
	'{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```

Replace `access.json` grants atomically to verify scoped authorization and live revocation:

```sh
.claude/skills/verify/helpers/ctl.sh policy --run-id "$RUN_ID" none
.claude/skills/verify/helpers/ctl.sh policy --run-id "$RUN_ID" remember,read,edit,pin,forget,list,prime_with_person,export,import
```

Inspect XDG path resolution without touching disk:

```sh
.claude/skills/verify/helpers/ctl.sh paths --run-id "$RUN_ID" HOME=/tmp/example
```

## Evidence

Capture a durable snapshot after driving a feature:

```sh
.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" baseline
```

Artifacts are written to `.verify-artifacts/<run-id>/evidence-<label>/` (with zero bearer tokens) and contain:

- `capabilities.json` (HTTP status and response body from `GET /v1/capabilities`).
- `memories.json` (HTTP status, page count, and complete paginated memory listing across all cursor pages).
- `disk-minds.json` (real on-disk Markdown files, relative paths, file modes, byte sizes, SHA-256 digests, base64 raw bytes, and strict UTF-8 text under `minds/`).
- `primings.jsonl` (when priming ran, the exact private decision log).
- `daemon.stderr.log` (real stderr trace from `memd serve`).
- `actions.jsonl` (redacted command, exit code, stdout, and stderr log of driven actions).

Proof standards:

- Exercise the real socket or `memd mcp` binary, never internal helpers or pre-baked files.
- Capture both the action response and a second read-only view (such as `GET /v1/memories/<id>` plus `disk-minds.json`).
- Verify side effects on disk (Markdown file creation, `forgotten/` archive move, `primings.jsonl` append, and unchanged bytes after a denied request).
- Never claim an unexercised entry point is verified.

## Cleanup

Stop the daemon started by this run and delete its disposable scratch home while preserving all proof artifacts:

```sh
.claude/skills/verify/helpers/ctl.sh cleanup --run-id "$RUN_ID"
```

Cleanup verifies the recorded PID matches the launched `memd` binary before sending `SIGTERM` (with bounded wait and `SIGKILL` fallback), verifies `SCRATCH_DIR` matches `^(/private)?/tmp/memd-v\.[^/]+$` owned by the current UID before deleting it, removes the tracking `.env` file, and leaves `.verify-artifacts/<run-id>/` intact and token-free. Repeating `cleanup` on an already-cleaned run is harmless and idempotent.

## Helpers

- `.claude/skills/verify/helpers/ctl.sh`: executable verification driver with subcommands `launch`, `doctor`, `info`, `drive`, `mcp`, `policy`, `paths`, `evidence`, and `cleanup`. Run `.claude/skills/verify/helpers/ctl.sh` with no arguments to print usage.
