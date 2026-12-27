# Transfer, damage, and recovery

Transfer, damage, and recovery lets a user export and import active Markdown facts over the scoped socket, ensures damaged files never corrupt mutations, and backs up or restores `minds/` and `primings.jsonl` offline with strict lock and mode enforcement.

## Sub-features

- `transfer-export-import` round-trips canonical facts and derives deterministic UUIDv5 IDs for minimal `kind = "fact"` notes.
- `transfer-conflict-refusal` rejects duplicate IDs inside one import payload with `409 conflict` before writing any file.
- `damage-fail-closed` omits damaged active files from reads while refusing mutations with `500 internal` and leaving files untouched.
- `backup-flock-guard` refuses `memd backup` while `memd serve` holds the exclusive `minds/` lock.
- `backup-restore-roundtrip` copies `minds/`, `forgotten/`, and `primings.jsonl` offline with `0700` directories and `0600` files.

## How to get to it (user POV)

- Call `GET /v1/export` and `POST /v1/import` over the Unix socket.
- Run `memd backup <dest>` and `memd restore <src>` offline against a stopped store.

## Driving it with ctl.sh

Preconditions:

- `ctl.sh launch --run-id "$RUN_ID"` has succeeded and `ctl.sh doctor --run-id "$RUN_ID"` reports `"status": "healthy"`.

- **Export active facts.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET /v1/export`. Response status is `200` and `body.files` lists active `.md` files in filename order.
- **Import minimal fact.** Run `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/import '{"files":[{"path":"notes/policy.md","content":"+++\nkind = \"fact\"\n+++\nKeep backups offline.\n"}]}'`. Response status is `200`, `body.imported` is `1`, and `body.refused` is `[]`.
- **Idempotent re-import.** Repeat the exact `POST /v1/import` call. Response status is `200`, `body.imported` is `1`, and the recorded timestamp on disk stays unchanged.
- **Duplicate-ID import refusal (`409`).** Run:
  `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/import '{"files":[{"path":"a.md","content":"+++\nid = \"01938a6e-7c2b-7f3d-9e41-2a5b6c7d8e9f\"\nkind = \"fact\"\nrecorded_at = 2026-01-01T00:00:00Z\nwritten_by = \"agent\"\nsource_type = \"inferred\"\npinned = false\nsubject_ids = []\n+++\nfirst\n"},{"path":"b.md","content":"+++\nid = \"01938a6e-7c2b-7f3d-9e41-2a5b6c7d8e9f\"\nkind = \"fact\"\nrecorded_at = 2026-01-01T00:00:00Z\nwritten_by = \"agent\"\nsource_type = \"inferred\"\npinned = false\nsubject_ids = []\n+++\nsecond\n"}]}'`.
  Response status is `409`, `body.error.code` is `"conflict"`, and neither file is written to disk.
- **Damaged Markdown refusal.** Load `SCRATCH_DIR` via `eval "$(.claude/skills/verify/helpers/ctl.sh info --run-id "$RUN_ID")"`, place a damaged file at `"$SCRATCH_DIR/.local/share/botd-mem/minds/scout/broken.md"` (`printf 'not front matter\n' > "$SCRATCH_DIR/.local/share/botd-mem/minds/scout/broken.md" && chmod 600 "$SCRATCH_DIR/.local/share/botd-mem/minds/scout/broken.md"`), verify `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" GET /v1/memories` still returns `200` omitting `broken.md`, while `.claude/skills/verify/helpers/ctl.sh drive --run-id "$RUN_ID" POST /v1/import '{"files":[{"path":"notes/clean.md","content":"+++\nkind = \"fact\"\n+++\nShould fail closed.\n"}]}'` returns `500` (`internal`) without writing `clean.md`. Then remove `broken.md` (`rm -f "$SCRATCH_DIR/.local/share/botd-mem/minds/scout/broken.md"`).
- **Reject live backup.** With `BINARY` and `SCRATCH_DIR` loaded from `ctl.sh info --run-id "$RUN_ID"`, run `env -i HOME="$SCRATCH_DIR" "$BINARY" backup "$SCRATCH_DIR/live-backup"`. Exit code is `1` and `$SCRATCH_DIR/live-backup` is not created because `memd serve` holds `flock` on `minds/`.
- **Offline backup and restore suite.** Run `python3 -B tests/backup_test.py "$BINARY"` to verify offline backup, overlap refusal, staging cleanup, symlink/hardlink refusal, restore preflight, and custom XDG consistency.
- **Proof.** Run `.claude/skills/verify/helpers/ctl.sh evidence --run-id "$RUN_ID" transfer-recovery`. Confirm `disk-minds.json` includes the imported UUIDv5 note with exact SHA-256 digest and `0o600` mode.

## Gotchas

- Never run `memd backup` or `memd restore` against a path under a symlinked parent (such as `/tmp` on macOS). Always use resolved real paths (`/private/tmp/...` on macOS).
- `memd restore` refuses non-empty destination `minds/` trees, preflight-validates source `minds/` and optional source `primings.jsonl` before writing any byte, and refuses if destination `primings.jsonl` already exists (even as a dangling symlink) when the backup contains `primings.jsonl`.
- Stopping the daemon manually outside `ctl.sh` invalidates `ctl.sh doctor`. Always finish with `ctl.sh cleanup --run-id "$RUN_ID"`.
