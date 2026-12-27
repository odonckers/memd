# Paths and lifecycle

Paths and lifecycle lets a user inspect where `memd` resolves its files without touching disk, start a single-writer daemon on a private Unix socket, verify exclusive store locking, and shut down cleanly.

## Sub-features

- `paths-default` prints five tab-separated default paths derived from `HOME` without creating directories.
- `paths-xdg-override` resolves absolute XDG environment overrides and ignores relative or empty overrides.
- `paths-invalid-env` fails with exit code 1 when `HOME` is unset or an XDG variable is non-UTF-8.
- `serve-exclusive-lock` prevents a second `memd serve` process from starting against the same store.
- `lifecycle-teardown` stops only the recorded PID and deletes the disposable scratch home while preserving artifacts.

## How to get to it (user POV)

- Run `memd paths` with default or custom `HOME` and `XDG_*` variables.
- Run `memd serve` with `HOME`, `MEMD_TEST_HOME`, `XDG_RUNTIME_DIR`, and `BOTD_MEM_ACCESS_FILE`.
- Run `GET /v1/capabilities` over the resolved `memory.sock`.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded and `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Default paths.** Run `.claude/skills/verify/helpers/ctl.sh paths --run-id "$RUN_ID" HOME=/tmp/memd-check`. Exit code `0` and stdout prints five tab-separated lines (`config`, `minds`, `log`, `index`, `socket`) ending with `socket	/tmp/memd-check/.local/state/botd-mem/run/memory.sock`, and `/tmp/memd-check` is not created.
- **XDG overrides.** Run `.claude/skills/verify/helpers/ctl.sh paths --run-id "$RUN_ID" HOME=/tmp/memd-check XDG_RUNTIME_DIR=/tmp/memd-rt XDG_DATA_HOME=relative`. Exit code `0`, `socket` resolves to `/tmp/memd-rt/botd-mem/memory.sock`, and `minds` falls back to `/tmp/memd-check/.local/share/botd-mem/minds`.
- **Missing HOME error.** Run `.claude/skills/verify/helpers/ctl.sh paths --run-id "$RUN_ID"` with no variables. Exit code `1`, stdout is empty, and stderr prints `memd: HOME is not set`.
- **Invalid UTF-8 env refusal.** Load `BINARY` via `eval "$(.claude/skills/verify/helpers/ctl.sh info --run-id "$RUN_ID")"` and run:
  `python3 -c 'import subprocess, sys; r = subprocess.run([sys.argv[1], "paths"], env={"HOME": b"/tmp/bad-\xff"}, capture_output=True); print(r.returncode, r.stderr.decode(errors="replace").strip()); assert r.returncode == 1 and r.stdout == b"" and b"HOME must be valid UTF-8" in r.stderr' "$BINARY"`.
  Exit code `1`, stdout is empty, and stderr prints `memd: HOME must be valid UTF-8`.
- **Second-server lock refusal.** With `BINARY` and `SCRATCH_DIR` loaded from `ctl.sh info --run-id "$RUN_ID"`, run:
  `env -i HOME="$SCRATCH_DIR" MEMD_TEST_HOME="$SCRATCH_DIR" XDG_RUNTIME_DIR="$SCRATCH_DIR" BOTD_MEM_ACCESS_FILE="$SCRATCH_DIR/access.json" "$BINARY" serve`.
  Exit code `1` immediately because the running daemon already holds exclusive `flock` on the runtime and `minds/` directories; `.claude/skills/verify/helpers/ctl.sh doctor --run-id "$RUN_ID"` still reports `"status": "healthy"`.
- **Capabilities discovery.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET /v1/capabilities`. Response status is `200` and `body.server.name` is `"memd"`.
- **Proof.** Run `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" paths-lifecycle`. Confirm `.verify-artifacts/$RUN_ID/evidence-paths-lifecycle/capabilities.json` shows HTTP `200` and `"name": "memd"`.

## Gotchas

- On macOS, `/tmp` is a symlink to `/private/tmp`. `memd serve` rejects symlinked parent components in `MEMD_TEST_HOME`, so always use `ctl.sh launch` (which resolves `/private/tmp`).
- `memd paths` does not require a running daemon, but `ctl.sh paths` reads the built binary path from the active run state.
- Never stop `memd serve` with `pkill` or `killall`. Use `ctl.sh cleanup --run-id "$RUN_ID"` so only the recorded verified PID exits.
