"""Live end-to-end verification of Phase 3A human-memory weights (DSR + salience + active-day clock) and Mechanisms 1-4."""
from contextlib import ExitStack
import json
import math
import os
import resource
import signal
import stat
import subprocess
import sys
import time
from urllib.parse import quote
from uuid import UUID

from replay import digest, exchange, make_root, policy, start

SERVER = sys.argv[1]
AGENT = "scout"
PIP = "pip"
TOKEN = "ab" * 32
PIP_TOKEN = "cd" * 32
ALL_CALLS = [
    "remember",
    "read",
    "edit",
    "pin",
    "forget",
    "list",
    "prime_with_person",
    "export",
    "import",
]
V1_KEYS = {
    "id",
    "mind",
    "content",
    "recorded_at",
    "updated_at",
    "kind",
    "pinned",
    "channel_id",
    "subject_ids",
    "valid_to",
    "source_type",
    "written_by",
    "payload",
}
PHASE3_KEYS = V1_KEYS | {
    "status",
    "salience",
    "stability",
    "last_reviewed_day",
    "use_count",
    "cues",
    "supersedes",
    "superseded_by",
    "change_reason",
    "change_note",
    "gist",
    "trigger",
    "success_count",
    "failure_count",
    "derived_from",
    "audience_id",
}


class McpClient:
    def __init__(self, stack, sock, env):
        self.proc = stack.enter_context(
            subprocess.Popen(
                [SERVER, "mcp", "--socket", str(sock), "--agent", AGENT],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                text=True,
            )
        )
        stack.callback(self.close)
        self.next_id = 1

    def close(self):
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def request(self, method, params=None):
        req_id = self.next_id
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"MCP closed early on {method}: {self.proc.stderr.read() if self.proc.stderr else ''}"
        reply = json.loads(line)
        assert reply["id"] == req_id, reply
        return reply

    def call_tool(self, name, arguments=None):
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        reply = self.request("tools/call", params)
        assert "result" in reply, reply
        res = reply["result"]
        return res["isError"], json.loads(res["content"][0]["text"])


def write_multi_policy(root, specs):
    expires = int(time.time() * 1000) + 120_000
    grants = [
        {
            "agent": agent,
            "calls": calls,
            "token_sha256": digest(tok),
            "expires": expires,
        }
        for agent, calls, tok in specs
        if calls
    ]
    tmp = root / "access.json.tmp"
    tmp.write_text(json.dumps({"version": 1, "grants": grants}))
    os.chmod(tmp, 0o600)
    os.replace(tmp, root / "access.json")


# ---------------------------------------------------------------------------
# 1. Backwards-compatibility & Mechanism 1 (Supersession with change note)
# ---------------------------------------------------------------------------
with ExitStack() as outer:
    root = make_root(outer)
    write_multi_policy(root, [(AGENT, ALL_CALLS, TOKEN), (PIP, ["list"], PIP_TOKEN)])
    mind = root / ".local/share/botd-mem/minds" / AGENT
    clock_file = root / ".local/state/botd-mem/clocks" / f"{AGENT}.json"

    with ExitStack() as stack:
        sock = start(stack, SERVER, root)

        def call(method, path, status=200, body=None, agent=AGENT, tok=TOKEN):
            raw = "" if body is None else json.dumps(body, ensure_ascii=False)
            code, data = exchange(None, sock, agent, tok, method, path, raw)
            assert code == status, (method, path, code, status, data)
            return data

        # Clock starts at active_day == 0 without creating any files on read
        assert call("GET", "/v1/clock") == {"active_day": 0}
        assert not clock_file.exists()
        assert call("GET", "/v1/clock", agent=PIP, tok=PIP_TOKEN) == {"active_day": 0}
        call("GET", "/v1/clock?mind=pip", status=403)
        call("POST", "/v1/clock/advance", status=403, body={"days": 1}, agent=PIP, tok=PIP_TOKEN)
        for bad_days in ({}, {"days": 0}, {"days": 36501}, {"days": -2}, {"days": "5"}, {"days": 1, "extra": 2}):
            call("POST", "/v1/clock/advance", status=400, body=bad_days)

        # Plain default v1 fact emits exact 13 v1 keys and legacy Markdown on disk
        plain_id = call("POST", "/v1/memories", 201, {"kind": "fact", "content": "Deploy window is Tuesday 09:00 UTC."})["id"]
        assert clock_file.is_file() and stat.S_IMODE(clock_file.lstat().st_mode) == 0o600
        assert all(p.suffix == ".md" for p in mind.iterdir() if p.is_file())

        plain_get = call("GET", f"/v1/memories/{plain_id}")
        assert set(plain_get.keys()) == V1_KEYS, plain_get.keys()
        plain_list = call("GET", "/v1/memories")
        assert set(plain_list["memories"][0].keys()) == V1_KEYS
        plain_patched = call("PATCH", f"/v1/memories/{plain_id}", 200, {"content": "Deploy window is Tuesday 10:00 UTC."})
        assert set(plain_patched.keys()) == V1_KEYS
        disk_text = (mind / f"{plain_id}.md").read_text()
        assert "[cues]" not in disk_text and "salience" not in disk_text and "status" not in disk_text

        # ?include_weights=true exposes all Phase 3A weights even on default records
        plain_weights = call("GET", f"/v1/memories/{plain_id}?include_weights=true")
        assert set(plain_weights.keys()) == PHASE3_KEYS
        assert plain_weights["status"] == "active"
        assert plain_weights["salience"] == 0.0
        assert plain_weights["stability"] == 1.0
        assert plain_weights["last_reviewed_day"] == 0
        assert plain_weights["use_count"] == 0
        assert plain_weights["change_note"] is False
        call("GET", f"/v1/memories/{plain_id}?include_weights=maybe", status=400)

        # Add cues and pin the old record, then supersede it (Mechanism 1)
        with_cues = call(
            "PATCH",
            f"/v1/memories/{plain_id}",
            200,
            {"cues": {"who": ["alice"], "where": ["staging-nas"]}},
        )
        assert with_cues["cues"] == {
            "who": ["alice"],
            "where": ["staging-nas"],
            "task": [],
            "entities": [],
            "topic": [],
        }
        call("PUT", f"/v1/memories/{plain_id}/pin", 200)

        sup = call(
            "POST",
            f"/v1/memories/{plain_id}/supersede",
            201,
            {
                "content": "Deploy window is Thursday 14:00 UTC after green canary.",
                "reason": "Tuesday morning clashed with database maintenance.",
                "cues": {"where": ["prod-nas"], "task": ["deploy"]},
                "outcome_signals": ["correction"],
            },
        )
        new_id = sup["id"]
        note_id = sup["change_note_id"]
        assert UUID(new_id).version == 7 and UUID(note_id).version == 7
        assert sup["superseded_id"] == plain_id
        assert sup["memory"]["status"] == "active"
        assert sup["memory"]["supersedes"] == plain_id
        assert sup["memory"]["change_reason"] == "Tuesday morning clashed with database maintenance."
        assert math.isclose(sup["memory"]["salience"], 0.45, rel_tol=1e-9)
        assert math.isclose(sup["memory"]["stability"], 10.0 ** 0.45, rel_tol=1e-9)

        note = sup["change_note"]
        assert note["change_note"] is True
        assert note["supersedes"] == plain_id
        assert note["content"] == (
            "Was: Deploy window is Tuesday 10:00 UTC.\n"
            "Now: Deploy window is Thursday 14:00 UTC after green canary.\n"
            "Because: Tuesday morning clashed with database maintenance."
        )
        assert note["cues"]["who"] == ["alice"]
        assert note["cues"]["where"] == ["staging-nas", "prod-nas"]
        assert note["cues"]["task"] == ["deploy"]

        # Old record remains directly auditable via GET with status=superseded, superseded_by, valid_to
        old_rec = call("GET", f"/v1/memories/{plain_id}")
        assert old_rec["status"] == "superseded"
        assert old_rec["superseded_by"] == new_id
        assert old_rec["valid_to"] is not None

        # Double supersede and spaced-use on superseded record both fail with 409 conflict
        dup_sup = call(
            "POST",
            f"/v1/memories/{plain_id}/supersede",
            409,
            {"content": "Friday", "reason": "duplicate"},
        )
        assert dup_sup["error"]["code"] == "conflict"
        sup_use = call("POST", f"/v1/memories/{plain_id}/use", 409, {"outcome": "used"})
        assert sup_use["error"]["code"] == "conflict"
        call(
            "POST",
            "/v1/memories/00000000-0000-7000-8000-000000000099/supersede",
            404,
            {"content": "x", "reason": "missing"},
        )

        # Superseded record drops out of active list and ALWAYS drops out of prime (even though it was pinned!)
        active_ids = {m["id"] for m in call("GET", "/v1/memories")["memories"]}
        assert active_ids == {new_id, note_id}
        all_ids = {m["id"] for m in call("GET", "/v1/memories?include_superseded=true")["memories"]}
        assert all_ids == {plain_id, new_id, note_id}

        primed = call("POST", "/v1/prime", 200, {"event": {"text": "Deploy window Tuesday Thursday"}})
        standing_ids = {it["id"] for it in primed["standing"]["items"]}
        cued_ids = {it["id"] for it in primed["cued"]["items"]}
        assert plain_id not in standing_ids and plain_id not in cued_ids
        assert new_id in cued_ids and note_id in cued_ids

        # Single-mechanism ablation (`disable_mechanisms: ["supersession"]`) re-exposes superseded record and hides change_note
        ablation_prime = call(
            "POST",
            "/v1/prime",
            200,
            {
                "event": {"text": "Deploy window Tuesday Thursday"},
                "disable_mechanisms": ["supersession"],
            },
        )
        ablation_all = {it["id"] for it in ablation_prime["standing"]["items"] + ablation_prime["cued"]["items"]}
        assert plain_id in ablation_all and note_id not in ablation_all

        # Advance 365 active days: change_note is non-fading and still recalls cleanly
        assert call("POST", "/v1/clock/advance", 200, {"days": 365}) == {"active_day": 365}
        why_changed = call("POST", "/v1/prime", 200, {"event": {"text": "clashed database maintenance"}})
        assert [it["id"] for it in why_changed["cued"]["items"]] == [note_id]

    # Offline backup and restore preserves all Phase 3A frontmatter & supersession links
    bak_dir = root / "backup-phase3"
    env_bak = {
        "HOME": str(root),
        "XDG_DATA_HOME": str(root / ".local/share"),
        "XDG_STATE_HOME": str(root / ".local/state"),
        "XDG_RUNTIME_DIR": str(root),
    }
    subprocess.run([SERVER, "backup", str(bak_dir)], env=env_bak, check=True)
    restored_root = make_root(outer)
    policy(restored_root, AGENT, ALL_CALLS, TOKEN)
    env_res = {
        "HOME": str(restored_root),
        "XDG_DATA_HOME": str(restored_root / ".local/share"),
        "XDG_STATE_HOME": str(restored_root / ".local/state"),
        "XDG_RUNTIME_DIR": str(restored_root),
    }
    subprocess.run([SERVER, "restore", str(bak_dir)], env=env_res, check=True)
    with ExitStack() as rstack:
        rsock = start(rstack, SERVER, restored_root)
        st, r_old = exchange(None, rsock, AGENT, TOKEN, "GET", f"/v1/memories/{plain_id}", "")
        assert st == 200 and r_old["status"] == "superseded" and r_old["superseded_by"] == new_id
        st, r_note = exchange(None, rsock, AGENT, TOKEN, "GET", f"/v1/memories/{note_id}", "")
        assert st == 200 and r_note["change_note"] is True and r_note["cues"]["where"] == ["staging-nas", "prod-nas"]

print("Mechanism 1 (supersession + non-fading change note + backup/restore) and v1 wire compatibility passed")

# ---------------------------------------------------------------------------
# 2. Mechanism 2 — Structured cue recall (IDF-weighted) + relevance floor
# ---------------------------------------------------------------------------
with ExitStack() as stack:
    root = make_root(stack)
    policy(root, AGENT, ALL_CALLS, TOKEN)
    sock = start(stack, SERVER, root)

    def call2(method, path, status=200, body=None):
        raw = "" if body is None else json.dumps(body, ensure_ascii=False)
        code, data = exchange(None, sock, AGENT, TOKEN, method, path, raw)
        assert code == status, (method, path, code, status, data)
        return data

    # Seed 6 records: 1 rare cue ("mercury-cluster", df=1), 5 common cues ("shared-staging", df=5), all sharing topic "ops" (df=6)
    rare_id = call2(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "skill",
            "content": "Run runbook verification checklist before cutover.",
            "cues": {"where": ["mercury-cluster"], "who": ["oncall"], "topic": ["ops"]},
        },
    )["id"]
    common_ids = []
    for idx in range(5):
        content = (
            "Run runbook verification checklist before cutover."
            if idx < 4
            else "Run runbook verification checklist uniquealmond."
        )
        cid = call2(
            "POST",
            "/v1/memories",
            201,
            {
                "kind": "skill",
                "content": content,
                "cues": {"where": ["shared-staging"], "who": ["oncall"], "topic": ["ops"]},
            },
        )["id"]
        common_ids.append(cid)

    # Rare cue strictly outranks common cue despite identical lexical body and being older!
    cue_page = call2(
        "GET",
        "/v1/memories?q=runbook&cue=where:mercury-cluster&cue=where:shared-staging",
    )
    assert cue_page["memories"][0]["id"] == rare_id, cue_page

    cue_prime = call2(
        "POST",
        "/v1/prime",
        200,
        {
            "event": {
                "text": "status check without lexical overlap",
                "cues": {"where": ["mercury-cluster"]},
            }
        },
    )
    assert [it["id"] for it in cue_prime["cued"]["items"]] == [rare_id]

    # Disabling "cues" ablation drops cue-only match to empty
    no_cues_prime = call2(
        "POST",
        "/v1/prime",
        200,
        {
            "event": {
                "text": "status check without lexical overlap",
                "cues": {"where": ["mercury-cluster"]},
            },
            "disable_mechanisms": ["cues"],
        },
    )
    assert no_cues_prime["cued"]["items"] == []

    # Calibrated relevance floor: irrelevant noise query matching only ubiquitous word ("runbook", df=6/6) abstains!
    noise_list = call2("GET", f"/v1/memories?q={quote('runbook quantum sourdough telescope')}")
    assert noise_list["memories"] == [], noise_list
    noise_prime = call2(
        "POST",
        "/v1/prime",
        200,
        {"event": {"text": "runbook quantum sourdough telescope"}},
    )
    assert noise_prime["cued"]["items"] == [] and noise_prime["cued"]["text"] == ""

    # Ubiquitous cue-only query (topic:ops has df=6/6 -> cue_idf < 0.35) with no lexical match abstains!
    ubiq_cue_list = call2("GET", "/v1/memories?cue=topic:ops")
    assert ubiq_cue_list["memories"] == []

    # Disabling "floor" ablation restores weak matches
    unfloored = call2("GET", f"/v1/memories?q={quote('runbook quantum sourdough telescope')}&disable=floor")
    assert len(unfloored["memories"]) == 6

    # Genuine single-term match in N >= 5 corpus STILL succeeds cleanly!
    single_hit = call2("GET", "/v1/memories?q=uniquealmond")
    assert [m["id"] for m in single_hit["memories"]] == [common_ids[-1]]

    # Invalid cue params/bodies rejected with 400
    call2("GET", "/v1/memories?cue=badfield:val", status=400)
    call2("GET", "/v1/memories?cue=", status=400)
    call2("GET", "/v1/memories?disable=unknown_mech", status=400)
    call2("POST", "/v1/memories", 400, {"kind": "fact", "content": "x", "cues": {"unknown": ["a"]}})
    call2("POST", "/v1/memories", 400, {"kind": "fact", "content": "x", "cues": {"who": [""]}})

print("Mechanism 2 (IDF-weighted structured cues + relevance floor + ablations) passed")

# ---------------------------------------------------------------------------
# 3. Mechanism 3 — Spaced use vs cramming, confirmation vs correction,
#    zero strengthening from read/list/prime, & active-day holiday invariance
# ---------------------------------------------------------------------------
with ExitStack() as stack:
    root = make_root(stack)
    policy(root, AGENT, ALL_CALLS, TOKEN)
    sock = start(stack, SERVER, root)
    clock_file = root / ".local/state/botd-mem/clocks" / f"{AGENT}.json"

    def call3(method, path, status=200, body=None):
        raw = "" if body is None else json.dumps(body, ensure_ascii=False)
        code, data = exchange(None, sock, AGENT, TOKEN, method, path, raw)
        assert code == status, (method, path, code, status, data)
        return data

    m_untouched = call3("POST", "/v1/memories", 201, {"kind": "fact", "content": "harbor beacon cadence alpha"})["id"]
    m_crammed = call3("POST", "/v1/memories", 201, {"kind": "fact", "content": "harbor beacon cadence bravo"})["id"]
    m_spaced = call3("POST", "/v1/memories", 201, {"kind": "fact", "content": "harbor beacon cadence charlie"})["id"]
    m_confirmed = call3("POST", "/v1/memories", 201, {"kind": "fact", "content": "harbor beacon cadence delta"})["id"]

    # 10 consecutive GET, list, and prime calls MUST NOT modify stability, use_count, or last_reviewed_day!
    for _ in range(10):
        r_one = call3("GET", f"/v1/memories/{m_untouched}?include_weights=true")
        assert r_one["stability"] == 1.0 and r_one["use_count"] == 0 and r_one["last_reviewed_day"] == 0
        r_list = call3("GET", "/v1/memories?q=harbor&include_weights=true")
        assert len(r_list["memories"]) == 4
        r_prime = call3("POST", "/v1/prime", 200, {"event": {"text": "harbor beacon cadence"}})
        assert len(r_prime["cued"]["items"]) == 4

    after_reads = call3("GET", f"/v1/memories/{m_untouched}?include_weights=true")
    assert after_reads["stability"] == 1.0 and after_reads["use_count"] == 0 and after_reads["last_reviewed_day"] == 0

    # Holiday invariance: simulate 60 idle calendar days passing with zero work.
    clock_doc = json.loads(clock_file.read_text())
    assert clock_doc["active_days"] == 0
    clock_file.write_text(json.dumps({"active_days": 0, "last_calendar_day": "2020-01-01"}))
    os.chmod(clock_file, 0o600)
    # Reading clock or memories after 60+ idle holiday days causes ZERO decay!
    assert call3("GET", "/v1/clock") == {"active_day": 0}
    # When work resumes on today's date, active_day increments by ONLY 1 (not thousands of calendar days!)
    cram_1 = call3("POST", f"/v1/memories/{m_crammed}/use", 200, {"outcome": "used"})
    assert call3("GET", "/v1/clock") == {"active_day": 1}
    cram_2 = call3("POST", f"/v1/memories/{m_crammed}/use", 200, {"outcome": "used"})
    assert cram_2["use_count"] == 2 and cram_2["last_reviewed_day"] == 1

    # Advance 12 active days (active_day = 13), then apply ONE spaced use and ONE person confirmation
    assert call3("POST", "/v1/clock/advance", 200, {"days": 12}) == {"active_day": 13}
    spaced_1 = call3("POST", f"/v1/memories/{m_spaced}/use", 200, {"outcome": "used"})
    confirmed_1 = call3("POST", f"/v1/memories/{m_confirmed}/use", 200, {"outcome": "confirmed"})

    assert confirmed_1["stability"] > spaced_1["stability"], (confirmed_1["stability"], spaced_1["stability"])
    assert spaced_1["stability"] > cram_2["stability"], (spaced_1["stability"], cram_2["stability"])
    assert cram_2["stability"] > 1.0

    # Advance another 25 active days (active_day = 38) so unreviewed/low-stability records decay
    assert call3("POST", "/v1/clock/advance", 200, {"days": 25}) == {"active_day": 38}
    ranked_list = call3("GET", "/v1/memories?q=harbor")
    assert [m["id"] for m in ranked_list["memories"]] == [
        m_confirmed,
        m_spaced,
        m_crammed,
        m_untouched,
    ], ranked_list
    ranked_prime = call3("POST", "/v1/prime", 200, {"event": {"text": "harbor beacon cadence"}})
    assert [it["id"] for it in ranked_prime["cued"]["items"]] == [
        m_confirmed,
        m_spaced,
        m_crammed,
        m_untouched,
    ]

    # Correction drops stability
    prev_stab = confirmed_1["stability"]
    corrected = call3("POST", f"/v1/memories/{m_confirmed}/use", 200, {"outcome": "corrected"})
    assert math.isclose(corrected["stability"], max(0.5, prev_stab * 0.45), rel_tol=1e-9)
    assert corrected["use_count"] == 2 and corrected["last_reviewed_day"] == 38

    # Invalid outcomes rejected with 400
    for bad_use in ({}, {"outcome": "viewed"}, {"outcome": 123}, {"outcome": "used", "extra": 1}):
        call3("POST", f"/v1/memories/{m_spaced}/use", 400, bad_use)

    # Clock file security: 0644 mode, hardlink, and symlink fail closed (500) without touching target
    saved_clock = clock_file.read_bytes()
    clock_file.chmod(0o644)
    call3("GET", "/v1/clock", status=500)
    call3("POST", "/v1/clock/advance", status=500, body={"days": 1})
    clock_file.chmod(0o600)
    assert call3("GET", "/v1/clock") == {"active_day": 38}

    decoy_clock = root / "decoy-clock.json"
    decoy_clock.write_bytes(b"untouched")
    decoy_clock.chmod(0o600)
    clock_file.unlink()
    clock_file.symlink_to(decoy_clock)
    call3("GET", "/v1/clock", status=500)
    call3("POST", "/v1/clock/advance", status=500, body={"days": 1})
    assert decoy_clock.read_bytes() == b"untouched"
    clock_file.unlink()
    clock_file.write_bytes(saved_clock)
    clock_file.chmod(0o600)
    assert call3("GET", "/v1/clock") == {"active_day": 38}

print("Mechanism 3 (spaced use > cramming, confirmed > used, corrected drop, zero read side effects, holiday invariance) passed")

# ---------------------------------------------------------------------------
# 4. Mechanism 4 — Outcome-only salience (wording-immune & write-once) + MCP live
# ---------------------------------------------------------------------------
with ExitStack() as stack:
    root = make_root(stack)
    policy(root, AGENT, ALL_CALLS, TOKEN)
    sock = start(stack, SERVER, root)
    mind = root / ".local/share/botd-mem/minds" / AGENT

    def call4(method, path, status=200, body=None):
        raw = "" if body is None else json.dumps(body, ensure_ascii=False)
        code, data = exchange(None, sock, AGENT, TOKEN, method, path, raw)
        assert code == status, (method, path, code, status, data)
        return data

    # Write calm high-outcome-salience memory FIRST (older), and shouting 0-salience memory SECOND (newer!)
    calm_id = call4(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "fact",
            "content": "orchard failover quorum setting",
            "outcome_signals": ["correction", "high_stakes", "correction"],
        },
    )["id"]
    time.sleep(0.02)
    shout_id = call4(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "fact",
            "content": "CRITICAL!!! URGENT!!! orchard failover",
        },
    )["id"]

    shout_rec = call4("GET", f"/v1/memories/{shout_id}?include_weights=true")
    calm_rec = call4("GET", f"/v1/memories/{calm_id}?include_weights=true")
    assert shout_rec["salience"] == 0.0 and shout_rec["stability"] == 1.0
    assert math.isclose(calm_rec["salience"], 0.9, rel_tol=1e-9)
    assert math.isclose(calm_rec["stability"], 10.0 ** 0.9, rel_tol=1e-9)

    # Equal-token query "orchard failover": calm high-salience memory outranks newer shouting 0-salience memory!
    sal_ranked = call4("GET", f"/v1/memories?q={quote('orchard failover')}")
    assert [m["id"] for m in sal_ranked["memories"]] == [calm_id, shout_id]

    # Disabling salience via ablation flips tie/length order back to shorter/newer lexical score!
    no_sal_ranked = call4("GET", f"/v1/memories?q={quote('orchard failover')}&disable=salience")
    assert [m["id"] for m in no_sal_ranked["memories"]] == [shout_id, calm_id]

    # Write-once enforcement: salience cannot be forged on POST or mutated on PATCH
    call4("POST", "/v1/memories", 400, {"kind": "fact", "content": "x", "salience": 1.0})
    call4("POST", "/v1/memories", 400, {"kind": "fact", "content": "x", "outcome_signals": ["CRITICAL!!!"]})
    calm_bytes_before = (mind / f"{calm_id}.md").read_bytes()
    call4("PATCH", f"/v1/memories/{calm_id}", 400, {"salience": 0.0})
    call4("PATCH", f"/v1/memories/{calm_id}", 400, {"outcome_signals": ["surprise"]})
    assert (mind / f"{calm_id}.md").read_bytes() == calm_bytes_before

    # Live MCP end-to-end verification for memory_remember (cues + outcome_signals), memory_use, memory_supersede, memory_prime
    with ExitStack() as mcp_stack:
        mcp = McpClient(mcp_stack, sock, {"HOME": str(root), "MEMD_TEST_TOKEN": TOKEN})
        assert mcp.request("initialize")["result"]["serverInfo"]["name"] == "memd"

        is_err, rem = mcp.call_tool(
            "memory_remember",
            {
                "content": "Rotate NAS TLS cert 14 days before expiry.",
                "kind": "intent",
                "cues": {"where": ["nas-01"], "task": ["tls-renewal"]},
                "outcome_signals": ["high_stakes"],
            },
        )
        assert not is_err
        mcp_id = rem["id"]

        is_err, used = mcp.call_tool("memory_use", {"id": mcp_id, "outcome": "confirmed"})
        assert not is_err and used["use_count"] == 1 and used["stability"] > 10.0 ** 0.45

        is_err, sup_mcp = mcp.call_tool(
            "memory_supersede",
            {
                "id": mcp_id,
                "content": "Rotate NAS TLS cert 30 days before expiry.",
                "reason": "CA shortened max validity window.",
                "cues": {"where": ["nas-01", "nas-02"]},
            },
        )
        assert not is_err and sup_mcp["superseded_id"] == mcp_id
        new_mcp_id = sup_mcp["id"]
        note_mcp_id = sup_mcp["change_note_id"]

        is_err, recalled_active = mcp.call_tool("memory_recall", {"cue": ["where:nas-01"]})
        assert not is_err
        recalled_ids = {m["id"] for m in recalled_active["memories"]}
        assert new_mcp_id in recalled_ids and note_mcp_id in recalled_ids and mcp_id not in recalled_ids

        is_err, recalled_all = mcp.call_tool(
            "memory_recall",
            {"cue": ["where:nas-01"], "include_superseded": True, "include_weights": True},
        )
        assert not is_err and mcp_id in {m["id"] for m in recalled_all["memories"]}

        is_err, primed_mcp = mcp.call_tool(
            "memory_prime",
            {"text": "check certificate renewal", "cues": {"where": ["nas-02"]}},
        )
        assert not is_err
        primed_mcp_ids = {it["id"] for it in primed_mcp["cued"]["items"]}
        assert new_mcp_id in primed_mcp_ids and mcp_id not in primed_mcp_ids

        # Strict MCP -32602 schema validation on invalid Phase 3 tool calls
        for bad_name, bad_args in (
            ("memory_use", {"id": new_mcp_id, "outcome": "invalid"}),
            ("memory_supersede", {"id": new_mcp_id, "content": "x"}),
            ("memory_supersede", {"id": new_mcp_id, "content": "bye", "reason": "changed", "subject_ids": ["bad"]}),
            ("memory_supersede", {"id": new_mcp_id, "content": "bye", "reason": "changed", "channel_id": "bad"}),
            ("memory_supersede", {"id": new_mcp_id, "content": "bye", "reason": "changed", "valid_to": "bad"}),
            ("memory_supersede", {"id": new_mcp_id, "content": "bye", "reason": "changed", "source_type": ""}),
            ("memory_supersede", {"id": new_mcp_id, "content": "bye", "reason": "changed", "payload": {"x": None}}),
            ("memory_edit", {"id": new_mcp_id, "salience": 0.1}),
            ("memory_remember", {"content": "x", "outcome_signals": ["bogus"]}),
        ):
            err_reply = mcp.request("tools/call", {"name": bad_name, "arguments": bad_args})
            assert "error" in err_reply and err_reply["error"]["code"] == -32602, (bad_name, bad_args, err_reply)

print("Mechanism 4 (outcome-only write-once salience) and live MCP memory_use / memory_supersede passed")

# ---------------------------------------------------------------------------
# 5. Review regressions: supersession rollback under RLIMIT_FSIZE, PATCH clock
#    preflight, day-1+ v1 wire compatibility, import write-once salience &
#    superseded resurrection refusal, stability cap, 256-char field:value cue,
#    duplicate JSON keys on /v1/prime, strict Gregorian clock dates, and u64::MAX
#    counter safety
# ---------------------------------------------------------------------------
def _limit_fsize_2048():
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (2048, 2048))


with ExitStack() as outer:
    # 5a. Supersession atomicity / rollback on partial write failure (RLIMIT_FSIZE)
    atomic_root = make_root(outer)
    policy(atomic_root, AGENT, ALL_CALLS, TOKEN)
    with ExitStack() as limited_stack:
        lim_sock = start(limited_stack, SERVER, atomic_root, preexec_fn=_limit_fsize_2048, stderr=subprocess.DEVNULL)
        st, created = exchange(
            None,
            lim_sock,
            AGENT,
            TOKEN,
            "POST",
            "/v1/memories",
            json.dumps({"kind": "fact", "content": "A" * 1400}),
        )
        assert st == 201, (st, created)
        orig_id = created["id"]
        st, sup_err = exchange(
            None,
            lim_sock,
            AGENT,
            TOKEN,
            "POST",
            f"/v1/memories/{orig_id}/supersede",
            json.dumps({"content": "B" * 1000, "reason": "changed"}),
        )
        assert st == 500, (st, sup_err)

    with ExitStack() as verify_stack:
        ver_sock = start(verify_stack, SERVER, atomic_root)
        st, listed = exchange(None, ver_sock, AGENT, TOKEN, "GET", "/v1/memories?include_weights=true", "")
        assert st == 200
        assert [(m["id"], m["status"], m["change_note"]) for m in listed["memories"]] == [
            (orig_id, "active", False)
        ], listed

    # 5b. Remaining regressions on one live daemon
    root = make_root(outer)
    policy(root, AGENT, ALL_CALLS, TOKEN)
    sock = start(outer, SERVER, root, stderr=subprocess.DEVNULL)
    clock_file = root / ".local/state/botd-mem/clocks" / f"{AGENT}.json"

    def call5(method, path, status=200, body=None):
        raw = "" if body is None else body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        code, data = exchange(None, sock, AGENT, TOKEN, method, path, raw)
        assert code == status, (method, path, code, status, data)
        return data

    # PATCH fails closed before mutating disk when clock permissions are unsafe (0644)
    p_id = call5("POST", "/v1/memories", 201, {"kind": "fact", "content": "before-patch"})["id"]
    clock_file.chmod(0o644)
    call5("PATCH", f"/v1/memories/{p_id}", 500, {"content": "after-patch"})
    clock_file.chmod(0o600)
    assert call5("GET", f"/v1/memories/{p_id}")["content"] == "before-patch"

    # Plain v1 fact created on active_day > 0 keeps exact 13-key v1 wire format while anchoring last_reviewed_day
    assert call5("POST", "/v1/clock/advance", 200, {"days": 1}) == {"active_day": 1}
    day1_id = call5("POST", "/v1/memories", 201, {"kind": "fact", "content": "day1 plain"})["id"]
    assert set(call5("GET", f"/v1/memories/{day1_id}").keys()) == V1_KEYS
    assert all(set(m.keys()) == V1_KEYS for m in call5("GET", "/v1/memories")["memories"])
    assert set(call5("PATCH", f"/v1/memories/{day1_id}", 200, {"content": "day1 plain edited"}).keys()) == V1_KEYS
    assert set(call5("PUT", f"/v1/memories/{day1_id}/pin", 200).keys()) == V1_KEYS
    assert call5("GET", f"/v1/memories/{day1_id}?include_weights=true")["last_reviewed_day"] == 1

    # Import refuses modifying write-once salience or resurrecting superseded records
    sal_id = call5(
        "POST",
        "/v1/memories",
        201,
        {"kind": "fact", "content": "salience locked", "outcome_signals": ["correction"]},
    )["id"]
    exported = call5("GET", "/v1/export")
    sal_doc = next(d for d in exported["files"] if d["path"] == f"{sal_id}.md")
    tampered_sal = "\n".join(
        "salience = 1.0" if line.startswith("salience = ") else line
        for line in sal_doc["content"].split("\n")
    )
    imp_sal = call5("POST", "/v1/import", 200, {"files": [{"path": sal_doc["path"], "content": tampered_sal}]})
    assert imp_sal["imported"] == 0 and len(imp_sal["refused"]) == 1, imp_sal
    assert math.isclose(call5("GET", f"/v1/memories/{sal_id}")["salience"], 0.45, rel_tol=1e-9)

    sup_base_id = call5("POST", "/v1/memories", 201, {"kind": "fact", "content": "pre-supersede"})["id"]
    pre_sup_doc = next(d for d in call5("GET", "/v1/export")["files"] if d["path"] == f"{sup_base_id}.md")
    call5("POST", f"/v1/memories/{sup_base_id}/supersede", 201, {"content": "post-supersede", "reason": "updated"})
    imp_resurrect = call5("POST", "/v1/import", 200, {"files": [pre_sup_doc]})
    assert imp_resurrect["imported"] == 0 and len(imp_resurrect["refused"]) == 1, imp_resurrect
    assert call5("GET", f"/v1/memories/{sup_base_id}?include_weights=true")["status"] == "superseded"
    call5("POST", f"/v1/memories/{sup_base_id}/supersede", 409, {"content": "again", "reason": "retry"})

    # Stability cap unified at 3650.0 (4000.0 refused on import; 3650.0 never drops on confirmation)
    stab_id = call5("POST", "/v1/memories", 201, {"kind": "fact", "content": "stability cap check"})["id"]
    stab_doc = next(d for d in call5("GET", "/v1/export")["files"] if d["path"] == f"{stab_id}.md")
    over_stab = stab_doc["content"].replace("subject_ids = []", "subject_ids = []\nstability = 4000.0")
    imp_over = call5("POST", "/v1/import", 200, {"files": [{"path": stab_doc["path"], "content": over_stab}]})
    assert imp_over["imported"] == 0 and len(imp_over["refused"]) == 1, imp_over
    max_stab = stab_doc["content"].replace("subject_ids = []", "subject_ids = []\nstability = 3650.0")
    imp_max = call5("POST", "/v1/import", 200, {"files": [{"path": stab_doc["path"], "content": max_stab}]})
    assert imp_max["imported"] == 1 and imp_max["refused"] == [], imp_max
    assert call5("POST", f"/v1/memories/{stab_id}/use", 200, {"outcome": "confirmed"})["stability"] == 3650.0

    # Max-length 256-char cue recalls via both raw ?cue=<v> and ?cue=where:<v>
    max_v = "x" * 256
    cue256_id = call5("POST", "/v1/memories", 201, {"kind": "fact", "content": "max cue fact", "cues": {"where": [max_v]}})["id"]
    assert any(m["id"] == cue256_id for m in call5("GET", f"/v1/memories?cue={max_v}")["memories"])
    assert any(m["id"] == cue256_id for m in call5("GET", f"/v1/memories?cue=where:{max_v}")["memories"])
    call5("GET", f"/v1/memories?cue=where:{'x' * 257}", 400)

    # Duplicate disable_mechanisms keys in POST /v1/prime rejected with 400
    call5(
        "POST",
        "/v1/prime",
        400,
        '{"event":{"text":"old"},"disable_mechanisms":["supersession"],"disable_mechanisms":["bogus"]}',
    )

    # Saturating u64::MAX use_count never traps on /use
    u64_max = 2**64 - 1
    cnt_id = call5("POST", "/v1/memories", 201, {"kind": "fact", "content": "max counter"})["id"]
    cnt_doc = next(d for d in call5("GET", "/v1/export")["files"] if d["path"] == f"{cnt_id}.md")
    cnt_max_md = cnt_doc["content"].replace("subject_ids = []", f"subject_ids = []\nuse_count = {u64_max}")
    assert call5("POST", "/v1/import", 200, {"files": [{"path": cnt_doc["path"], "content": cnt_max_md}]})["imported"] == 1
    used_max = call5("POST", f"/v1/memories/{cnt_id}/use", 200, {"outcome": "used"})
    assert used_max["use_count"] == u64_max

    # Invalid calendar date rejected with 500; leap day 2020-02-29 accepted; u64::MAX active_days fails closed without trapping
    clock_file.write_text(json.dumps({"active_days": 5, "last_calendar_day": "2026-02-31"}))
    clock_file.chmod(0o600)
    call5("GET", "/v1/clock", 500)
    call5("POST", f"/v1/memories/{cnt_id}/use", 500, {"outcome": "used"})

    clock_file.write_text(json.dumps({"active_days": u64_max, "last_calendar_day": "2020-02-29"}))
    clock_file.chmod(0o600)
    assert call5("GET", "/v1/clock") == {"active_day": u64_max}
    call5("POST", "/v1/clock/advance", 500, {"days": 1})
    call5("POST", f"/v1/memories/{cnt_id}/use", 500, {"outcome": "used"})

print("Review regressions (supersession rollback, PATCH clock preflight, day-1+ v1 wire, import invariants, caps, cues, dates, u64::MAX) passed")
