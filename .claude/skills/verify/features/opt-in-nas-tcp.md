# Opt-in NAS TCP and remote MCP

Opt-in NAS TCP allows `memd serve --listen <ip:port>` to expose an authenticated TCP listener alongside the local `0600` Unix socket while keeping default `memd serve` strictly Unix-socket-only with zero network listeners, and allows `memd mcp --endpoint tcp://<ip>:<port>` to bridge stdio MCP clients to a remote `memd` host.

## Sub-features

- `default-zero-tcp` keeps `memd serve` (no `--listen`) bound strictly to one `0600` Unix socket with zero open TCP descriptors.
- `opt-in-dual-listener` binds `--listen <ip:port>` (`port > 0`) only after acquiring runtime and `minds/` `flock`s, emits `listening on tcp://<ip:port>` on stderr, and polls both Unix and TCP listeners against one exclusive `Store`.
- `tcp-auth-and-deadlines` enforces anonymous-only `GET /v1/capabilities`, constant-time SHA-256 `Policy.allows` bearer checks before body read and at dispatch, mind isolation, 1 MiB body limit, and 3-second receive/send deadlines over TCP.
- `mcp-tcp-endpoint` connects `memd mcp --endpoint tcp://<ip>:<port>` (mutually exclusive with `--socket`), supports anonymous capabilities discovery, and requires a bearer token (`MEMD_MCP_TOKEN` or a `0600` credentials file bound with `"endpoint": "tcp://<ip>:<port>"`) for protected calls.
- `nas-docker-multi-container` builds multi-arch `docker/Dockerfile` (`linux/arm64` and `linux/amd64`) and verifies `memlib` and `memd mcp --endpoint` across an isolated Docker bridge network and persistent volume.

## How to get to it (user POV)

- Run `memd serve --listen <ip:port>` (for example `127.0.0.1:8787` locally or `0.0.0.0:8787` inside an isolated NAS container).
- Run `memd mcp --endpoint tcp://<ip>:<port> [--agent <name>]` with `BOTD_MEM_SOCKET_CREDENTIALS` (containing `"endpoint": "tcp://<ip>:<port>"`) or `MEMD_MCP_TOKEN`.
- Build `docker build -f docker/Dockerfile -t memd:local .` or run `python3 -B tests/nas_docker_test.py --memlib-dir ../memlib`.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded and `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Default zero-TCP check.** Load `PID` and `BINARY` via `eval "$(.claude/skills/verify/helpers/ctl.sh info --run-id "$RUN_ID")"`. Confirm `lsof -Pan -p "$PID" -iTCP` (or `/proc/$PID/fd` socket inode inspection on Linux) returns zero TCP sockets for the default `ctl.sh`-launched daemon.
- **Invalid flag refusal.** Run `"$BINARY" serve --listen 127.0.0.1:0` and `"$BINARY" mcp --socket /tmp/a.sock --endpoint tcp://127.0.0.1:8787`. Both exit immediately with code `2`.
- **Full TCP and remote MCP behavioral suite.** Run `python3 -B tests/tcp_test.py "$BINARY"`. Exit code `0` and stdout prints `opt-in TCP listener, zero-TCP default, dual poll loop, auth, deadlines, and remote MCP passed`.
- **Multi-container Docker NAS suite (when Docker and `memlib` checkout are available).** Run `python3 -B tests/nas_docker_test.py --memlib-dir ../memlib`. Exit code `0` and stdout prints `all 6 multi-container NAS TCP scenarios passed` with zero leaked containers, networks, or volumes.

## Gotchas

- `--listen` rejects hostnames (such as `localhost:8787`) and port `0` with exit code `2`; always pass an explicit IPv4 or bracketed IPv6 literal and non-zero port.
- In `BOTD_MEM_SOCKET_CREDENTIALS`, `"socket"` and `"endpoint"` are mutually exclusive and must match the active transport verbatim; mismatches or duplicate entries fail closed (`unavailable`).
- Never set more than one of `BOTD_MEM_SOCKET_CREDENTIALS`, `MEMD_MCP_TOKEN`, or `MEMD_TEST_TOKEN` when running `memd mcp` (exits `2`).
