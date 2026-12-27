# Open MCP

Open MCP lets any Model Context Protocol client (such as Claude, OpenCode, or an IDE) discover and invoke `memd` memory operations over stdio JSON-RPC 2.0 while preserving `memd serve` single-writer locking and live `access.json` policy enforcement.

## Sub-features

- `mcp-handshake` negotiates `initialize` (`2025-06-18`, `2025-03-26`, or `2024-11-05`), ignores `notifications/initialized`, and answers `ping`.
- `mcp-discovery` advertises all thirteen `memory_*` tools (`memory_capabilities`, `memory_remember`, `memory_read`, `memory_edit`, `memory_pin`, `memory_forget`, `memory_recall`, `memory_prime`, `memory_supersede`, `memory_use`, `memory_triggers`, `memory_dream`, `memory_working_self`) via `tools/list` and `memd://capabilities` via `resources/list` and `resources/read`.
- `mcp-crud-and-prime` invokes `memory_remember`, `memory_read`, `memory_edit`, `memory_pin`, `memory_recall`, `memory_prime`, `memory_supersede`, `memory_use`, `memory_triggers`, `memory_dream`, `memory_working_self`, and `memory_forget` through the live daemon socket.
- `mcp-credentials-file` authenticates with a `0600` `BOTD_MEM_SOCKET_CREDENTIALS` file and rejects lax permissions.
- `mcp-live-revocation` returns `isError: true` and preserves disk files when grants are revoked in `access.json`.

## How to get to it (user POV)

- Start `memd mcp --socket <path> --agent <name>` (or `memd mcp --endpoint tcp://<ip>:<port> --agent <name>` for a remote NAS `memd serve --listen` instance) with `BOTD_MEM_SOCKET_CREDENTIALS` (or `MEMD_MCP_TOKEN` / `MEMD_TEST_TOKEN`) and exchange newline-delimited JSON-RPC 2.0 messages on stdin and stdout.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded and `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Handshake and discovery.** Run:
  `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"ping"}' '{"jsonrpc":"2.0","id":3,"method":"tools/list"}' '{"jsonrpc":"2.0","id":4,"method":"resources/list"}' '{"jsonrpc":"2.0","id":5,"method":"resources/read","params":{"uri":"memd://capabilities"}}'`.
  Stdout returns five JSON-RPC replies (IDs `1`, `2`, `3`, `4`, `5`, with no reply for the notification), `serverInfo.name` is `"memd"`, `tools/list` contains all ten `memory_*` tools, `resources/list` lists `memd://capabilities`, and `resources/read` returns the daemon capabilities JSON inside `result.contents[0].text`.
- **Remember via MCP.** Run:
  `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" '{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"memory_remember","arguments":{"content":"MCP smoke verification fact."}}}'`.
  Reply has `result.isError: false` and a UUIDv7 `id` inside `result.content[0].text`. Save it as `$MCP_ID`.
- **Read, edit, and pin via MCP.** Run:
  `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" "{\"jsonrpc\":\"2.0\",\"id\":11,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_read\",\"arguments\":{\"id\":\"$MCP_ID\"}}}" "{\"jsonrpc\":\"2.0\",\"id\":12,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_edit\",\"arguments\":{\"id\":\"$MCP_ID\",\"content\":\"MCP smoke verification fact edited.\"}}}" "{\"jsonrpc\":\"2.0\",\"id\":13,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_pin\",\"arguments\":{\"id\":\"$MCP_ID\",\"pinned\":true}}}"`.
  All three replies have `result.isError: false`; `memory_read` returns the original content, `memory_edit` returns the edited content, and `memory_pin` returns `pinned: true`.
- **Unpin, recall, and prime via MCP.** Run:
  `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" "{\"jsonrpc\":\"2.0\",\"id\":14,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_pin\",\"arguments\":{\"id\":\"$MCP_ID\",\"pinned\":false}}}" '{"jsonrpc":"2.0","id":15,"method":"tools/call","params":{"name":"memory_recall","arguments":{"q":"smoke"}}}' '{"jsonrpc":"2.0","id":16,"method":"tools/call","params":{"name":"memory_prime","arguments":{"text":"smoke verification"}}}'`.
  All three replies have `isError: false`; `memory_pin` returns `pinned: false`, and both `memory_recall` and `memory_prime` include `$MCP_ID`.
- **Revoke policy and prove MCP fails closed.** Run `.claude/skills/verify/helpers/ctl.sh policy --run-id "$RUN_ID" none`, then run:
  `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" "{\"jsonrpc\":\"2.0\",\"id\":17,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_forget\",\"arguments\":{\"id\":\"$MCP_ID\"}}}"`.
  Reply has `result.isError: true` and error code `"forbidden"`.
- **Restore policy, prove file survived, then forget.** Run `.claude/skills/verify/helpers/ctl.sh policy --run-id "$RUN_ID" remember,read,edit,pin,forget,list,prime_with_person,export,import`, capture evidence with `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" open-mcp-before-forget`, confirm `scout/$MCP_ID.md` exists in `disk-minds.json`, then run:
  `.claude/skills/verify/helpers/ctl.sh mcp --run-id "$RUN_ID" "{\"jsonrpc\":\"2.0\",\"id\":18,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_forget\",\"arguments\":{\"id\":\"$MCP_ID\"}}}"`.
  Reply has `result.isError: false` and `{"forgotten":true}`. Capture `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" open-mcp-after-forget` and confirm `scout/$MCP_ID.md` moved to `scout/forgotten/$MCP_ID.md`.

## Gotchas

- Never set both `BOTD_MEM_SOCKET_CREDENTIALS` and `MEMD_TEST_TOKEN`. `memd mcp` exits with code `2` if both are present.
- `ctl.sh mcp` uses `BOTD_MEM_SOCKET_CREDENTIALS` by default so every verification run exercises the real `0600` credentials-file path. Pass `--use-test-token` only when explicitly testing `MEMD_TEST_TOKEN`.
- `tools/call` wraps the daemon JSON payload inside `result.content[0].text` with `result.isError` reflecting HTTP status outside `200..299`, while `resources/read` wraps capabilities inside `result.contents[0].text` and returns JSON-RPC error `-32000` on non-200 or socket failure.
