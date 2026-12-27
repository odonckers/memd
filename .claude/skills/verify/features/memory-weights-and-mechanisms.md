# Human memory weights and Mechanisms 1–4

`memd` models human memory retention and recall using FSRS DSR retrievability (`stability` in active work days + `last_reviewed_day`), write-once outcome `salience`, and Mechanisms 1–4 (supersession with non-fading change notes, IDF-weighted structured cue recall with a `0.35` relevance floor, spaced-use strengthening, and wording-immune outcome salience) while keeping default v1 `fact` records at the exact 13 v1 JSON keys on the wire across all active days (and byte-for-byte legacy Markdown on day 0).

## Sub-features

- `v1-wire-compat` keeps plain default `fact` records at the exact 13 v1 JSON keys unless `?include_weights=true` is passed or Phase 3 metadata is non-default.
- `active-day-clock` tracks per-mind active work days in `<XDG_STATE_HOME>/botd-mem/clocks/<agent>.json` (mode `0600`, holiday-invariant) and exposes `GET /v1/clock` and `POST /v1/clock/advance`.
- `supersession-with-note` (`POST /v1/memories/<id>/supersede` / MCP `memory_supersede`) creates an active replacement record and a non-fading `Was / Now / Because` change note, marks the old record `status = "superseded"`, and drops it from active `list` and `prime`.
- `cue-idf-and-floor` indexes structured `cues` (`who`, `where`, `task`, `entities`, `topic`) by IDF so rare cues outrank common cues, and applies a `0.35` relevance floor (`N >= 5`) so irrelevant noise queries abstain (`[]`).
- `spaced-use-strength` (`POST /v1/memories/<id>/use` / MCP `memory_use`) strengthens stability more after a spacing gap than same-day cramming, strengthens most on `"confirmed"`, drops stability on `"corrected"`, and never strengthens from read/list/prime alone.
- `outcome-only-salience` computes write-once `salience` strictly from `outcome_signals` (`correction`, `high_stakes`, `surprise`, `confirmation`), ignoring urgency wording in `content` and rejecting `PATCH` mutations to `salience`.

## How to get to it (user POV)

- `POST /v1/memories` (with optional `cues`, `outcome_signals`), `PATCH /v1/memories/<id>` (optional `cues`), `POST /v1/memories/<id>/supersede`, `POST /v1/memories/<id>/use`, `GET /v1/memories` (`?include_weights=true`, `?include_superseded=true`, `?cue=...`, `?disable=...`), `POST /v1/prime` (`event.cues`, `disable_mechanisms`), `GET /v1/clock`, and `POST /v1/clock/advance`.
- `memd mcp` tools `memory_supersede`, `memory_use`, `memory_remember`, `memory_edit`, `memory_read`, `memory_recall`, and `memory_prime`.

## Driving it with ctl.sh

Preconditions: baseline instance launched with `ctl.sh launch --run-id "$RUN_ID"` and `ctl.sh doctor --run-id "$RUN_ID"` healthy.

- **Write memory with cues and outcome salience:** run `ctl.sh drive --run-id "$RUN_ID" POST /v1/memories '{"kind":"fact","content":"Rotate NAS keys every 30 days.","cues":{"where":["prod-nas"],"task":["key-rotation"]},"outcome_signals":["correction","high_stakes"]}'` and confirm `201`, then inspect `GET /v1/memories/<id>?include_weights=true` for `salience == 0.9` and `stability == 10^0.9`.
- **Advance active days and apply spaced use:** run `ctl.sh drive --run-id "$RUN_ID" POST /v1/clock/advance '{"days":10}'` (`{"active_day":10}`), then `ctl.sh drive --run-id "$RUN_ID" POST "/v1/memories/<id>/use" '{"outcome":"confirmed"}'` and confirm `stability` increased, `use_count == 1`, and `last_reviewed_day == 10`.
- **Supersede with change note:** run `ctl.sh drive --run-id "$RUN_ID" POST "/v1/memories/<id>/supersede" '{"content":"Rotate NAS keys every 14 days.","reason":"Audit policy update."}'` and confirm `201` with `id`, `superseded_id`, `change_note_id`, active replacement + `Was / Now / Because` change note, and exclusion of `<id>` from `GET /v1/memories` and `POST /v1/prime`.
- **Verify full automated suite:** run `python3 -B tests/memory_model_test.py <memd-bin>` and confirm exit `0`.

## Gotchas

- `salience` is write-once from `outcome_signals` on `POST /v1/memories` or `POST /v1/memories/<id>/supersede`; passing `salience` directly on `POST` or `PATCH` returns `400 bad_request`.
- Active-day clock files live under `<XDG_STATE_HOME>/botd-mem/clocks/<agent>.json` (`0600`), never inside `minds/<agent>/`.
- Superseded records cannot be superseded again or strengthened via `/use` (both return `409 conflict`).
