# Search and priming

Search and priming lets an agent list memories newest-first with cursor pagination, rank matching facts with BM25, assemble standing and cued context layers for an incoming event, reuse cached standing layers with `standing_hash`, and record private priming decisions in `primings.jsonl`.

## Sub-features

- `search-chronological` lists memories newest `recorded_at` first with `limit` and `cursor` pagination.
- `search-bm25` ranks matching facts by BM25 while stripping English stopwords.
- `prime-layers` places pinned facts into `standing` and relevant unpinned facts into `cued`.
- `prime-standing-cache` returns `standing.unchanged = true` with the same `context_hash` when `standing_hash` matches.
- `prime-decision-log` appends one `0600` JSON line per prime in `primings.jsonl` with no fact content, event text, or bearer token.

## How to get to it (user POV)

- Call `GET /v1/memories?q=<query>&pinned=<bool>&limit=<n>&cursor=<c>` over the Unix socket or `memory_recall` via `memd mcp`.
- Call `POST /v1/prime` over the Unix socket or `memory_prime` via `memd mcp`.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded with baseline seeded facts (`Orchard gate opens at dawn.` and `Store every timestamp in UTC RFC3339.`).
- `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Paginate baseline memories.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET "/v1/memories?limit=1"`. Response status is `200`, `body.memories` has 1 item, and `body.next` is `"1"`.
- **BM25 search.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET "/v1/memories?q=orchard"`. Response status is `200` and returns only the orchard fact.
- **Pin UTC fact for standing layer.** Identify the UUID of `Store every timestamp in UTC RFC3339.` (`$UTC_ID`) and run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" PUT "/v1/memories/$UTC_ID/pin"`. Response status is `200` with `pinned: true`.
- **Prime event.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/prime '{"event":{"text":"When does the orchard gate open?"}}'`. Response status is `200`, `body.standing.items` contains `$UTC_ID`, `body.cued.items` contains the orchard fact, and `body.context_hash` is a 64-character hex SHA-256 digest. Save `body.standing.hash` as `$SHASH` and `body.context_hash` as `$CHASH`.
- **Cached standing prime.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/prime "{\"event\":{\"text\":\"When does the orchard gate open?\"},\"standing_hash\":\"$SHASH\"}"`. Response status is `200`, `body.standing.unchanged` is `true`, and `body.context_hash` equals `$CHASH`.
- **Proof.** Run `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" search-priming`. Inspect `.verify-artifacts/$RUN_ID/evidence-search-priming/primings.jsonl`: confirm two JSON lines exist, both reference the returned `decision_id` values, and neither line contains `"orchard"`, `"UTC"`, or the bearer token.

## Gotchas

- Querying with only stopwords (such as `q=the`) returns an empty list, not an error.
- `POST /v1/prime` uses the first 1,000 event characters for cued search, while `GET /v1/memories?q=...` uses the full query.
- Unpin `$UTC_ID` if a subsequent recipe expects no standing facts.
