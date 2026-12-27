"""Verify CRUD for all 7 memory kinds, full v1 metadata, priming XML, export/import, and offline backup/restore."""
from contextlib import ExitStack
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from replay import digest, exchange, make_root, policy, start

SERVER = sys.argv[1]
KINDS = ("fact", "episode", "intent", "skill", "trait", "narrative", "belief")


def make_env(home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_DATA_HOME"] = str(home / ".local/share")
    env["XDG_STATE_HOME"] = str(home / ".local/state")
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_RUNTIME_DIR"] = str(home)
    return env


with ExitStack() as outer:
    root = make_root(outer)
    token = "cd" * 32
    pip_token = "de" * 32
    grants = ["remember", "read", "edit", "pin", "forget", "list", "prime_with_person", "export", "import"]
    access_file = root / "access.json"
    expires = int(time.time() * 1000) + 120000
    access_file.write_text(json.dumps({
        "version": 1,
        "grants": [
            {"agent": "scout", "token_sha256": digest(token), "expires": expires, "calls": grants},
            {"agent": "pip", "token_sha256": digest(pip_token), "expires": expires, "calls": grants},
        ],
    }))
    access_file.chmod(0o600)

    with ExitStack() as stack:
        sock = start(stack, SERVER, root)

        def call(agent, method, path, status=200, body=None):
            tok = token if agent == "scout" else pip_token
            code, data = exchange(None, sock, agent, tok, method, path,
                                  json.dumps(body) if body is not None else "")
            assert code == status, (agent, method, path, code, data)
            return data

        # 1. Create all 7 kinds with metadata
        ch = "01938a6e-7c2b-7f3d-9e41-0000000000aa"
        s1 = "01938a6e-7c2b-7f3d-9e41-0000000000bb"
        ids_by_kind = {}
        for kind in KINDS:
            body = {
                "kind": kind,
                "content": f"typed orchard {kind} memory",
                "channel_id": ch if kind == "intent" else None,
            }
            if kind != "intent":
                del body["channel_id"]
            if kind == "intent":
                body["subject_ids"] = [s1]
                body["valid_to"] = "2020-01-01T00:00:00Z"  # overdue
                body["source_type"] = "user_stated"
                body["payload"] = {
                    "priority": 1,
                    "active": True,
                    "score": 2.5,
                    "tags": ["phase1", "urgent"],
                    "meta": {"owner": "scout"},
                }
            elif kind == "narrative":
                body["valid_to"] = "2099-01-01T00:00:00Z"  # future
            created = call("scout", "POST", "/v1/memories", 201, body)
            uid = created["id"]
            ids_by_kind[kind] = uid

            rec = call("scout", "GET", f"/v1/memories/{uid}", 200)
            assert rec["kind"] == kind, rec
            assert rec["content"] == f"typed orchard {kind} memory"
            if kind == "intent":
                assert rec["channel_id"] == ch
                assert rec["subject_ids"] == [s1]
                assert rec["valid_to"] == "2020-01-01T00:00:00Z"
                assert rec["source_type"] == "user_stated"
                assert rec["payload"] == {
                    "priority": 1,
                    "active": True,
                    "score": 2.5,
                    "tags": ["phase1", "urgent"],
                    "meta": {"owner": "scout"},
                }

        # 2. Invalid requests rejected with 400
        call("scout", "POST", "/v1/memories", 400, {"kind": "bogus", "content": "nope"})
        call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "nope", "unknown_field": 1})
        call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "nope", "payload": {"n": None}})
        call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "nope", "payload": {"n": 2**63}})
        err_msg = call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "nope", "payload": {"n": None}})
        assert err_msg["error"]["message"] == "`payload` must be an object with no null in it and no integer outside the signed 64-bit range."
        call("scout", "PATCH", f"/v1/memories/{ids_by_kind['fact']}", 400, {})
        call("scout", "PATCH", f"/v1/memories/{ids_by_kind['fact']}", 400, {"bogus": 1})
        for non_nullable in ("subject_ids", "payload", "source_type"):
            call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "nope", non_nullable: None})
        call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "nope", "source_type": "R&D"})

        # 2b. UTF-8 keys/values, max nesting depth (32 ok, 33 400 without damaging disk), and duplicate JSON keys
        uni_created = call("scout", "POST", "/v1/memories", 201, {
            "kind": "fact",
            "content": "unicode café 日本語",
            "payload": {"café 😁": "résumé, 💕, 日本語", "ctrl": "line\r\n\t\b\f\\\x00\x7f"},
        })
        uni_id = uni_created["id"]
        uni_rec = call("scout", "GET", f"/v1/memories/{uni_id}", 200)
        assert uni_rec["payload"]["café 😁"] == "résumé, 💕, 日本語", uni_rec
        assert uni_rec["payload"]["ctrl"] == "line\r\n\t\b\f\\\x00\x7f", uni_rec

        depth32 = json.loads("[" * 32 + "1" + "]" * 32)
        depth33 = json.loads("[" * 33 + "1" + "]" * 33)
        call("scout", "PATCH", f"/v1/memories/{uni_id}", 200, {"payload": {"item": depth32}})
        assert call("scout", "GET", f"/v1/memories/{uni_id}", 200)["payload"] == {"item": depth32}
        call("scout", "PATCH", f"/v1/memories/{uni_id}", 400, {"payload": {"item": depth33}})
        assert call("scout", "GET", f"/v1/memories/{uni_id}", 200)["payload"] == {"item": depth32}
        call("scout", "POST", "/v1/memories", 400, {"kind": "fact", "content": "deep", "payload": {"item": depth33}})

        for dup_raw in ('{"payload":{"n":0,"n":1}}', '{"payload":{"obj":{"n":0,"n":1}}}',
                        '{"kind":"fact","content":"dup","payload":{"obj":{"n":0,"n":1}}}'):
            method = "POST" if '"kind"' in dup_raw else "PATCH"
            target = "/v1/memories" if method == "POST" else f"/v1/memories/{uni_id}"
            code, err_data = exchange(None, sock, "scout", token, method, target, dup_raw)
            assert code == 400 and err_data["error"]["code"] == "bad_request", (dup_raw, code, err_data)
        assert call("scout", "GET", f"/v1/memories/{uni_id}", 200)["payload"] == {"item": depth32}
        call("scout", "DELETE", f"/v1/memories/{uni_id}", 204)

        # 3. Filter by ?kind=
        for kind in KINDS:
            page = call("scout", "GET", f"/v1/memories?kind={kind}", 200)
            assert [m["id"] for m in page["memories"]] == [ids_by_kind[kind]], (kind, page)
        call("scout", "GET", "/v1/memories?kind=bogus", 400)

        # 4. Priming XML reflects kind, valid_to, overdue
        primed = call("scout", "POST", "/v1/prime", 200, {"event": {"text": "typed orchard memory"}})
        cued_text = primed["cued"]["text"]
        ET.fromstring(cued_text)
        cued_items = {it["id"]: it for it in primed["cued"]["items"]}
        intent_item = cued_items[ids_by_kind["intent"]]
        assert intent_item["kind"] == "intent"
        assert intent_item["valid_to"] == "2020-01-01T00:00:00Z"
        assert intent_item["overdue"] is True
        assert 'kind="intent"' in cued_text
        assert 'valid_to="2020-01-01T00:00:00Z" overdue="true"' in cued_text

        narr_item = cued_items[ids_by_kind["narrative"]]
        assert narr_item["kind"] == "narrative"
        assert narr_item["valid_to"] == "2099-01-01T00:00:00Z"
        assert narr_item["overdue"] is False
        assert 'valid_to="2099-01-01T00:00:00Z"' in cued_text

        fact_item = cued_items[ids_by_kind["fact"]]
        assert fact_item["kind"] == "fact"
        assert fact_item["valid_to"] is None
        assert fact_item["overdue"] is False

        # 5. PATCH updating kind, channel_id, subject_ids, valid_to, payload, and clearing nullable fields
        patched = call("scout", "PATCH", f"/v1/memories/{ids_by_kind['intent']}", 200, {
            "kind": "belief",
            "channel_id": None,
            "valid_to": None,
            "subject_ids": [],
            "payload": {"resolved": True},
        })
        assert patched["kind"] == "belief"
        assert patched["channel_id"] is None
        assert patched["valid_to"] is None
        assert patched["subject_ids"] == []
        assert patched["payload"] == {"resolved": True}
        assert patched["content"] == "typed orchard intent memory"

        # 6. Export and import into another mind preserving all kinds + minimal note import
        exported = call("scout", "GET", "/v1/export", 200)
        assert len(exported["files"]) == len(KINDS)
        minimal_notes = [
            {"path": "notes/skill.md", "content": "+++\nkind = \"skill\"\n+++\nUse ripgrep\n"},
            {"path": "notes/belief.md", "content": "+++\nkind = \"belief\"\n+++\nSimple wins\n"},
        ]
        imported = call("pip", "POST", "/v1/import", 200, {"files": exported["files"] + minimal_notes})
        assert imported["imported"] == len(KINDS) + 2 and imported["refused"] == []
        pip_skills = call("pip", "GET", "/v1/memories?kind=skill", 200)
        assert len(pip_skills["memories"]) == 2
        pip_beliefs = call("pip", "GET", "/v1/memories?kind=belief", 200)
        assert len(pip_beliefs["memories"]) == 3

        # 6b. Import enforces valid_source_type and strict numeric payload syntax
        def raw_doc(uid, source="inferred", extra=""):
            return (
                f'+++\nid = "{uid}"\nkind = "intent"\nrecorded_at = 2026-12-24T00:00:00Z\n'
                f'written_by = "agent"\nsource_type = "{source}"\npinned = false\n'
                f'subject_ids = []\n{extra}+++\norchard\n'
            )

        bad_import = call("pip", "POST", "/v1/import", 200, {"files": [
            {"path": "bad_src.md", "content": raw_doc("01938a6e-7c2b-7f3d-9e41-111111111101", source="R&D")},
            {"path": "lead_zero.md", "content": raw_doc("01938a6e-7c2b-7f3d-9e41-111111111102", extra="[payload]\nx = 01\n")},
            {"path": "lead_dot.md", "content": raw_doc("01938a6e-7c2b-7f3d-9e41-111111111103", extra="[payload]\nx = .5\n")},
            {"path": "trail_dot.md", "content": raw_doc("01938a6e-7c2b-7f3d-9e41-111111111104", extra="[payload]\nx = 1.\n")},
            {"path": "overflow.md", "content": raw_doc("01938a6e-7c2b-7f3d-9e41-111111111105", extra="[payload]\nx = 9223372036854775808\n")},
        ]})
        assert bad_import["imported"] == 0 and len(bad_import["refused"]) == 5, bad_import

        good_num_id = "01938a6e-7c2b-7f3d-9e41-111111111106"
        good_import = call("pip", "POST", "/v1/import", 200, {"files": [{
            "path": "good_nums.md",
            "content": raw_doc(
                good_num_id,
                extra="[payload]\na = +1\nb = +2.5\nc = 1e-2\nd = -9223372036854775808\ne = 9223372036854775807\n",
            ),
        }]})
        assert good_import["imported"] == 1 and good_import["refused"] == [], good_import
        good_rec = call("pip", "GET", f"/v1/memories/{good_num_id}", 200)
        assert good_rec["payload"] == {
            "a": 1,
            "b": 2.5,
            "c": 0.01,
            "d": -9223372036854775808,
            "e": 9223372036854775807,
        }, good_rec

    # 7. Offline backup & restore preserves non-fact kinds
    backup_dir = root / "backup-kinds"
    subprocess.run([SERVER, "backup", str(backup_dir)], env=make_env(root), check=True)

    restore_root = make_root(outer)
    policy(restore_root, "scout", grants, token)
    subprocess.run([SERVER, "restore", str(backup_dir)], env=make_env(restore_root), check=True)
    with ExitStack() as stack:
        sock = start(stack, SERVER, restore_root)
        code, page = exchange(None, sock, "scout", token, "GET", "/v1/memories?kind=narrative", "")
        assert code == 200 and len(page["memories"]) == 1
        assert page["memories"][0]["kind"] == "narrative"
        assert page["memories"][0]["valid_to"] == "2099-01-01T00:00:00Z"

    print("kinds CRUD, filtering, priming XML, PATCH clear/set, export/import, and backup/restore passed")
