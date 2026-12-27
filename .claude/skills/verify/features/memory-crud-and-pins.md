# Memory CRUD and pins

Memory CRUD and pins lets an authorized agent create a Markdown fact, read it back, edit its content while preserving its recording timestamp, toggle its standing pin, and archive it into `forgotten/`.

## Sub-features

- `crud-remember` creates a UUIDv7 Markdown file in `minds/<agent>/<id>.md` with mode `0600`.
- `crud-read` returns the canonical JSON fields for one UUID.
- `crud-edit` updates content and `updated_at` while keeping `recorded_at` and `pinned` unchanged.
- `crud-pin-unpin` sets and clears `pinned` idempotently via `PUT` and `DELETE /v1/memories/<id>/pin`.
- `crud-forget` moves the active Markdown file to `minds/<agent>/forgotten/<id>.md` and returns `204`.

## How to get to it (user POV)

- Call `POST /v1/memories`, `GET /v1/memories/<id>`, `PATCH /v1/memories/<id>`, `PUT /v1/memories/<id>/pin`, `DELETE /v1/memories/<id>/pin`, and `DELETE /v1/memories/<id>` over the Unix socket.
- Call the matching MCP tools (`memory_remember`, `memory_read`, `memory_edit`, `memory_pin`, `memory_forget`) via `memd mcp`.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded and `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Remember a fact.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/memories '{"kind":"fact","content":"Release freeze begins Friday at 18:00 UTC."}'`. Response status is `201` with a UUIDv7 `body.id`. Save that ID as `$MID`.
- **Read back.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET "/v1/memories/$MID"`. Response status is `200`, `body.kind` is `"fact"`, `body.content` matches, and `body.pinned` is `false`.
- **Pin the fact.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" PUT "/v1/memories/$MID/pin"`. Response status is `200` and `body.pinned` is `true`.
- **Edit while pinned.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" PATCH "/v1/memories/$MID" '{"content":"Release freeze begins Friday at 17:00 UTC."}'`. Response status is `200`, `body.content` reflects the update, `body.pinned` stays `true`, and `body.recorded_at` is unchanged.
- **Unpin the fact.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" DELETE "/v1/memories/$MID/pin"`. Response status is `200` and `body.pinned` is `false`.
- **Proof before forget.** Run `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" crud-active`. Confirm `disk-minds.json` contains `scout/<MID>.md` with mode `0o600` and the edited content.
- **Forget the fact.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" DELETE "/v1/memories/$MID"` followed by `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET "/v1/memories/$MID"`. First call returns `204`, second returns `404` (`not_found`).
- **Proof after forget.** Run `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" crud-forgotten`. Confirm `disk-minds.json` shows `scout/forgotten/<MID>.md` and no active `scout/<MID>.md`.

## Gotchas

- `POST /v1/memories` returns only `{"id": "..."}` with status `201`. Issue `GET /v1/memories/<id>` to inspect normalized timestamps and metadata.
- Repeating `PUT /v1/memories/<id>/pin` on an already pinned record returns `200` without rewriting the file mtime.
- Only `kind = "fact"` is supported. Other valid kinds (`episode`, `intent`, `trait`) return `501 unsupported`.
