# memd

`memd` is a standalone memory daemon written in Blood 0.0.22. It stores editable Markdown memories in private per-agent minds, enforces per-request scoped access over an owner-only Unix socket by default (with an explicit opt-in `--listen <ip:port>` TCP listener for NAS or container deployments), and exposes an open Model Context Protocol (MCP) stdio bridge.

See [docs/architecture.md](docs/architecture.md) for the workspace layout, locking model, and request flows.

## Commands

`memd` provides seven subcommands:

- `memd paths` prints the resolved `config`, `minds`, `log`, `index`, and `socket` paths without creating files or opening a socket.
- `memd serve [--listen <ip:port>]` locks the runtime directory and `minds/` directory, validates the access policy, and serves the memory HTTP/1.1 protocol on an owner-only `0600` Unix socket (and, only when `--listen <ip:port>` is explicitly passed, also on that TCP socket address in the same single-writer poll loop).
- `memd backup <dest>` copies `minds/`, `primings.jsonl`, `clocks/`, and `working-self/` offline into a new `0700` destination directory via atomic staging.
- `memd restore <src>` preflight-validates and restores a backup offline into an empty store with `0700` directories and `0600` files (preserving backwards compatibility with older backups that have no `clocks/` or `working-self/` directory).
- `memd reindex [--agent <name>]` rebuilds and verifies the per-agent `0600` local index cache offline.
- `memd dream [--agent <name>]` runs the offline fade-to-gist and per-mind, per-audience episode consolidation pass under exclusive `Store` locking.
- `memd mcp [--socket <path> | --endpoint tcp://<ip>:<port>] [--agent <name>]` runs the open MCP JSON-RPC 2.0 stdio bridge against a local `memd serve` Unix socket or a remote `memd serve --listen` TCP endpoint.

## Quickstart

Build and start a disposable server in a resolved private `0700` directory (works on both macOS and Linux; `cd "$work" && pwd -P` resolves `/tmp` to `/private/tmp` on macOS and keeps the Unix socket path short, and `env -i` avoids inheriting user `XDG_*` variables):

```sh
work=$(mktemp -d /tmp/memd-demo.XXXXXX)
work=$(cd "$work" && pwd -P)
chmod 700 "$work"

blood build memd.main -o "$work/memd"
env -i HOME="$work" "$work/memd" paths

token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
digest=$(python3 -c 'import hashlib, sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$token")
expires=$(( ($(date +%s) + 3600) * 1000 ))
cat > "$work/access.json" <<EOF
{"version":1,"grants":[{"agent":"scout","calls":["remember","read","edit","pin","forget","list","prime_with_person","export","import"],"token_sha256":"$digest","expires":$expires}]}
EOF
chmod 600 "$work/access.json"

env -i HOME="$work" MEMD_TEST_HOME="$work" XDG_RUNTIME_DIR="$work" \
  BOTD_MEM_ACCESS_FILE="$work/access.json" \
  "$work/memd" serve
```

Look for `serving on <work>/botd-mem/memory.sock` on stderr. Default `memd serve` opens zero network sockets; passing `--listen <ip:port>` (for example `memd serve --listen 0.0.0.0:8787` inside an isolated NAS container or Tailscale interface) keeps the local `0600` Unix socket active, binds TCP only after locking runtime and `minds/`, and also logs `listening on tcp://<ip:port>` on stderr. Every data endpoint reloads `access.json` before reading the request body and checks grants again at dispatch (plus peer UID verification on the local Unix socket). Only `GET /v1/capabilities` is anonymous.

## Markdown fact format

`memd` reads and writes a strict canonical Markdown fact subset (max 1 MiB per file, UTF-8, trailing newline):

- **Agent-written facts** (`written_by = "agent"`, `source_type = "inferred"`): TOML front matter delimited by `+++` lines with exact keys in order (`id`, `kind = "fact"`, `recorded_at` RFC 3339 timestamp, `written_by = "agent"`, `source_type = "inferred"`, `pinned`, `subject_ids = []`), followed by the UTF-8 body.
- **Person-written notes** (`written_by = "person"`, `source_type = "user_stated"`): `+++` front matter with `kind = "fact"`, `id`, `recorded_at`, and optional `pinned`, followed by the UTF-8 body.
- **Minimal import notes** (`POST /v1/import`): `+++` front matter containing only `kind = "fact"` derives a deterministic RFC 9562 UUIDv5 ID from `botmemd:import/<agent>/<path>`.

Files outside this subset (non-fact kinds, arbitrary extra TOML keys, comments, or missing/invalid fields) are omitted on read and cause mutations on that mind to fail closed until repaired or removed.

## Open MCP setup

Connect any MCP client over stdio with `memd mcp`. Point `BOTD_MEM_SOCKET_CREDENTIALS` to a `0600` JSON credentials file:

```json
{
	"version": 1,
	"socket": "/path/to/botd-mem/memory.sock",
	"tokens": [
		{ "agent": "scout", "token": "<64-char-hex-token>" }
	]
}
```

Example MCP client configuration:

```json
{
	"mcpServers": {
		"memd": {
			"command": "/path/to/memd",
			"args": ["mcp", "--socket", "/path/to/botd-mem/memory.sock", "--agent", "scout"],
			"env": {
				"BOTD_MEM_SOCKET_CREDENTIALS": "/path/to/credentials.json"
			}
		}
	}
}
```

For remote NAS TCP connections (`memd mcp --endpoint tcp://<ip>:<port> --agent scout`), bind the `0600` credentials file to `"endpoint"` instead of `"socket"` (the two keys are mutually exclusive and require an exact match):

```json
{
  "version": 1,
  "endpoint": "tcp://192.168.1.50:8787",
  "tokens": [
    { "agent": "scout", "token": "<64-char-hex-token>" }
  ]
}
```

You may also supply a direct bearer token via `MEMD_MCP_TOKEN` (or `MEMD_TEST_TOKEN` in local test scripts), but never set more than one credential environment variable at once. Protected TCP tool calls always require a valid bearer token; anonymous discovery (`memd://capabilities` and `memory_capabilities`) works without a token.

`memd mcp` advertises thirteen tools (`memory_capabilities`, `memory_remember`, `memory_read`, `memory_edit`, `memory_pin`, `memory_forget`, `memory_recall`, `memory_prime`, `memory_supersede`, `memory_use`, `memory_triggers`, `memory_dream`, `memory_working_self`) and one resource (`memd://capabilities`). All tool calls go through `memd serve`, so revoking a grant in `access.json` immediately blocks MCP reads and mutations.

## Where it keeps things

`memd paths` honors absolute XDG overrides and falls back to defaults for empty, relative, or unset values. Non-UTF-8 environment variables fail closed with exit code 1.

| Output | Base variable | Default path |
| --- | --- | --- |
| `config` | `XDG_CONFIG_HOME` | `~/.config/botd-mem/config.toml` |
| `minds` | `XDG_DATA_HOME` | `~/.local/share/botd-mem/minds` |
| `log` | `XDG_STATE_HOME` | `~/.local/state/botd-mem/primings.jsonl` |
| `index` | `XDG_CACHE_HOME` | `~/.cache/botd-mem/index.db` |
| `socket` | `XDG_RUNTIME_DIR` | `$XDG_STATE_HOME/botd-mem/run/memory.sock` |

With an absolute `XDG_RUNTIME_DIR`, the socket path is `$XDG_RUNTIME_DIR/botd-mem/memory.sock`.

## Back up and restore

1. Stop `memd serve` before copying. `memd backup` acquires the exclusive `flock` on `minds/` and refuses to run while a daemon holds the store.
2. Run `memd backup "$HOME/memory-backup"` with a new absolute destination path. Confirm `backed up to` on stdout.
3. On a stopped empty destination, run `memd restore "$HOME/memory-backup"`. Confirm `restored from` on stdout.

Both commands reject symlinks, hard links, and special files in `minds/`, `clocks/`, `working-self/`, and at `primings.jsonl`.

## Verification

Run the full Blood check, VM unit tests, pinned memory v1 exchange replay, and behavioral test suite:

```sh
blood check
blood test --engine vm
bash tests/verify.sh
```

Set `MEMLIB_CLIENT` to the absolute path of a built `memlib` client executable to also replay the pinned exchange corpus through the client SDK.

## Offline memory evaluations

Run `python3 evals/run_evals.py /path/to/memd` with Python 3.10+ to generate `eval-results/report.md` and `report.json`. Add `--require-ship` to fail the command when a mechanism misses its comparison threshold or isolation checks fail.

The [evaluation guide](docs/evaluations.md) explains the eight read-time ablations, three capped `MEMORY.md` strategies, paired bootstrap intervals, and crossover at 50, 200, 500 and 1,000 writes. Scores measure retrieval on synthetic tasks, not answer quality.

## Container & NAS deployment

Build the reproducible multi-arch container image (`linux/arm64` and `linux/amd64`, verifying SHA-256 digests of Blood `0.0.22`):

```sh
docker build -f docker/Dockerfile -t memd:local .
```

To run the full two-container NAS integration suite (`memd-nas` serving `--listen 0.0.0.0:8787` on a persistent volume + `memlib-client` running `memlib` and `memd mcp --endpoint tcp://<nas-ip>:8787` across an isolated Docker bridge network):

```sh
python3 -B tests/nas_docker_test.py --memlib-dir ../memlib
```

## License

[MIT](LICENSE)
