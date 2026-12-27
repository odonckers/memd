# Dreaming consolidation, never-lost invariants, and Mechanisms 5–8

`memd` preserves identity, traits, narratives, open intents, pinned records, and supersession change notes strictly by rule, fades decayed unprotected records to a concise `gist` (`<= 240` chars) without ever deleting files or episode indices, fires prospective/procedural `trigger` cues while automatically demoting unreliable skills, consolidates episodes per mind and per `audience_id` via `POST /v1/dream` and `memd dream`, and biases priming toward persisted `working-self` goals.

## Sub-features

- `never-lost-by-rule` guarantees pinned facts, `trait` and `narrative` records, open `intent` records, and `change_note` records never fade regardless of elapsed active days or DSR weight.
- `fade-to-gist` transitions decayed unprotected active records to `status = "faded"` with `gist` (`<= 240` chars), drops them from automatic `POST /v1/prime` cued layers (unless `"fade"` is in `disable_mechanisms`), keeps episode index metadata and files intact, and preserves direct `GET /v1/memories/<id>` reads and `GET /v1/memories?q=...` searches.
- `triggers-and-skill-demotion` fires active `intent` and `skill` records matching `trigger` cues via `POST /v1/triggers` and `POST /v1/prime` (`why = "triggered"`), and demotes `skill` records to `status = "demoted"` once `failure_count >= 3 && failure_count > success_count`.
- `dream-consolidation` (`POST /v1/dream` + offline `memd dream [--agent <name>]`) clusters episodes per mind and per `audience_id` into idempotent `belief` (2 episodes) and `narrative` (3+ episodes) records with `derived_from` lineage beside untouched source episodes, and validates `derived_from` episode grounding on `POST /v1/memories`.
- `working-self-goals` persists per-mind active goals under `<XDG_STATE_HOME>/botd-mem/working-self/<agent>.json` (`0600`, included in `memd backup` and `memd restore`) via `GET /v1/working-self` and `POST /v1/working-self`, biasing `POST /v1/prime` toward goal-relevant records.

## How to get to it (user POV)

- `POST /v1/dream`, `POST /v1/triggers`, `GET /v1/working-self`, `POST /v1/working-self`, `POST /v1/memories` (`trigger`, `derived_from`, `audience_id`), `PATCH /v1/memories/<id>` (`trigger`, `audience_id`), `POST /v1/memories/<id>/use` (`succeeded`, `failed`), `GET /v1/memories?include_faded=true`, and `POST /v1/prime` (`goals`, `disable_mechanisms`).
- Offline CLI `memd dream [--agent <name>]`, `memd backup <dest>`, and `memd restore <src>`.
- `memd mcp` tools `memory_dream`, `memory_triggers`, `memory_working_self`, `memory_remember`, `memory_edit`, `memory_use`, `memory_recall`, and `memory_prime`.

## Driving it with ctl.sh

Preconditions: baseline instance launched with `ctl.sh launch --run-id "$RUN_ID"` and `ctl.sh doctor --run-id "$RUN_ID"` healthy.

- **Set working-self goals:** run `ctl.sh drive --run-id "$RUN_ID" POST /v1/working-self '{"goals":["verify nas snapshot replication"]}'` and confirm `200` with `{"agent":"scout","goals":["verify nas snapshot replication"]}` and read-back via `GET /v1/working-self`.
- **Arm and fire a skill trigger, then demote on 3+ failures:** write a `skill` with `"trigger":["cutover check"]`, run `ctl.sh drive --run-id "$RUN_ID" POST /v1/triggers '{"situation":"Running cutover check"}'` and confirm it appears in `fired`, then send three `{"outcome":"failed"}` calls to `POST /v1/memories/<id>/use` and confirm `status == "demoted"` and `fired == []`.
- **Consolidate episodes via dream pass:** write 3 `episode` records sharing `"cues":{"topic":["rollout"]}` and `"audience_id":"team-ops"`, run `ctl.sh drive --run-id "$RUN_ID" POST /v1/dream '{}'`, confirm `consolidated_ids` has 1 `narrative` with `derived_from` listing all 3 episode UUIDs, and re-run `POST /v1/dream '{}'` to confirm `consolidated_ids == []`.
- **Verify full automated suite:** run `python3 -B tests/dream_and_mechanisms_test.py <memd-bin>` and confirm exit `0`.

## Gotchas

- `derived_from` on `POST /v1/memories` requires every referenced UUID to exist in the same mind with `kind == "episode"`; dangling, cross-mind, or non-episode UUIDs fail with `400 bad_request`.
- Offline `memd dream` acquires the exclusive `flock` on `minds/` and refuses to run while `memd serve` is active; use `POST /v1/dream` (or MCP `memory_dream`) against a live daemon.
- Fading never deletes Markdown files or strips `episode` index metadata; faded records remain directly readable by ID and searchable via `?q=...`.
