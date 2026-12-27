# Scoped access

Scoped access ensures every request except `GET /v1/capabilities` requires a valid owner-only Bearer grant in `access.json`, isolates each agent to its own mind, and enforces policy revocation immediately without restarting `memd serve`.

## Sub-features

- `access-discovery-anonymous` allows `GET /v1/capabilities` without credentials.
- `access-missing-token` rejects unauthenticated data requests with `403 forbidden`.
- `access-mind-isolation` rejects requests targeting `mind=person` or another agent's mind with `403 forbidden`.
- `access-live-revocation` blocks reads and writes immediately after `access.json` drops the grant, leaving Markdown files untouched.

## How to get to it (user POV)

- Send requests over the Unix socket with or without `Authorization: Bearer <token>` and `Memory-Agent`.
- Replace `access.json` atomically while `memd serve` is running.
- Issue tool calls through `memd mcp` before and after revoking grants.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded and `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Anonymous discovery.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" --omit-token GET /v1/capabilities`. Response status is `200`.
- **Unauthenticated data refusal.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" --omit-token GET /v1/memories`. Response status is `403` and `body.error.code` is `"forbidden"`.
- **Cross-mind refusal.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET "/v1/memories?mind=person"` and `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET "/v1/memories?mind=chief"`. Both return status `403` (`forbidden`).
- **Live revocation.** Run `.claude/skills/verify/helpers/ctl.sh policy --run-id "$RUN_ID" none`, then run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET /v1/memories` and `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/memories '{"kind":"fact","content":"must not save"}'`. Both return status `403` (`forbidden`).
- **Restore grant and verify disk.** Run `.claude/skills/verify/helpers/ctl.sh policy --run-id "$RUN_ID" remember,read,edit,pin,forget,list,prime_with_person,export,import` and `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" scoped-access`. Confirm `memories.json` does not contain `must not save`.

## Gotchas

- Discovery alone proves nothing about authorization. Always pair a `200` on `/v1/capabilities` with an unauthenticated `403` check on `/v1/memories`.
- `access.json` must be mode `0600`, single-linked, and owned by the current UID. Replacing it with `0644` causes every authenticated request to fail closed with `403`.
- Always restore grants after testing revocation if you plan to run additional recipes in the same session.
