"""Live end-to-end verification of Phase 3B never-lost invariants, dreaming consolidation (`POST /v1/dream` + `memd dream`), and Mechanisms 5-8."""
from contextlib import ExitStack
import json
import os
import stat
import subprocess
import sys
import time
from urllib.parse import quote
from uuid import UUID

from replay import digest, exchange, make_root, policy, start

SERVER = sys.argv[1]
SCOUT = "scout"
PIP = "pip"
SCOUT_TOKEN = "ab" * 32
PIP_TOKEN = "cd" * 32
READONLY_TOKEN = "ef" * 32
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


def make_xdg_env(home):
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_RUNTIME_DIR": str(home),
    }


class McpClient:
    def __init__(self, stack, sock, env, agent=SCOUT):
        self.proc = stack.enter_context(
            subprocess.Popen(
                [SERVER, "mcp", "--socket", str(sock), "--agent", agent],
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


# ---------------------------------------------------------------------------
# 1. Never-lost invariants & Mechanism 5 (Fade to gist, never delete)
# ---------------------------------------------------------------------------
with ExitStack() as stack:
    root = make_root(stack)
    policy(root, SCOUT, ALL_CALLS, SCOUT_TOKEN)
    sock = start(stack, SERVER, root)
    mind = root / ".local/share/botd-mem/minds" / SCOUT

    def call1(method, path, status=200, body=None):
        raw = "" if body is None else body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        code, data = exchange(None, sock, SCOUT, SCOUT_TOKEN, method, path, raw)
        assert code == status, (method, path, code, status, data)
        return data

    ch_id = "01938a6e-7c2b-7f3d-9e41-000000000a01"
    sub_id = "01938a6e-7c2b-7f3d-9e41-000000000b01"

    # Protected records (by rule, even at low stability = 1.0 after 60 active days!)
    pinned_id = call1("POST", "/v1/memories", 201, {"kind": "fact", "content": "Pinned harbour safety invariant."})["id"]
    call1("PUT", f"/v1/memories/{pinned_id}/pin", 200)

    trait_id = call1("POST", "/v1/memories", 201, {"kind": "trait", "content": "Operator prefers concise diffs without boilerplate."})["id"]
    narrative_id = call1("POST", "/v1/memories", 201, {"kind": "narrative", "content": "Migrated storage layer to pure Blood 0.0.22."})["id"]
    open_intent_id = call1("POST", "/v1/memories", 201, {"kind": "intent", "content": "Audit NAS snapshots before Q1 freeze."})["id"]

    base_sup_id = call1("POST", "/v1/memories", 201, {"kind": "fact", "content": "Backup retention is 7 days."})["id"]
    sup_res = call1(
        "POST",
        f"/v1/memories/{base_sup_id}/supersede",
        201,
        {"content": "Backup retention is 30 days.", "reason": "Compliance audit increased window."},
    )
    sup_replacement_id = sup_res["id"]
    change_note_id = sup_res["change_note_id"]

    # Non-protected records (unpinned plain fact + episode with rich index)
    ephemeral_fact_id = call1(
        "POST",
        "/v1/memories",
        201,
        {"kind": "fact", "content": "Temporary staging bench host is bench-04. Decommission scheduled later."},
    )["id"]
    episode_id = call1(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "episode",
            "content": "Upgraded memd to v0.1.0 on alpha-nas. Extended packet capture diagnostics were archived to cold glacier vault.",
            "channel_id": ch_id,
            "subject_ids": [sub_id],
            "cues": {"who": ["alice"], "where": ["alpha-nas"], "topic": ["upgrade"]},
            "audience_id": "team-alpha",
        },
    )["id"]
    ep_before = call1("GET", f"/v1/memories/{episode_id}")
    md_files_before = sorted(p.name for p in mind.glob("*.md"))

    # Advance 60 active days so R(60, 1.0) = 0.258 < default fade_threshold 0.35
    assert call1("POST", "/v1/clock/advance", 200, {"days": 60}) == {"active_day": 60}

    # Validate POST /v1/dream input validation first
    for bad_dream in (
        {"fade_threshold": 0.0},
        {"fade_threshold": 1.0},
        {"fade_threshold": "0.35"},
        {"min_cluster_size": 1},
        {"min_cluster_size": 21},
        {"extra": 1},
    ):
        call1("POST", "/v1/dream", 400, bad_dream)

    # Run dream pass with empty body (defaults: fade_threshold=0.35, min_cluster_size=2)
    dream1 = call1("POST", "/v1/dream", 200, "")
    assert dream1["active_day"] == 60
    assert dream1["skipped_protected"] == 5, dream1
    faded_set = set(dream1["faded_ids"])
    protected_set = {pinned_id, trait_id, narrative_id, open_intent_id, change_note_id}
    assert faded_set.isdisjoint(protected_set), (faded_set, protected_set)
    assert {ephemeral_fact_id, episode_id, sup_replacement_id} == faded_set, dream1

    # NEVER deletes any file on disk!
    assert sorted(p.name for p in mind.glob("*.md")) == md_files_before
    for pid in protected_set:
        prec = call1("GET", f"/v1/memories/{pid}?include_weights=true")
        assert prec["status"] == "active" and prec["gist"] is None, (pid, prec)

    # Episode faded to concise gist while keeping every index field and raw file intact
    ep_after = call1("GET", f"/v1/memories/{episode_id}")
    assert ep_after["status"] == "faded"
    assert isinstance(ep_after["gist"], str) and 1 <= len(ep_after["gist"]) <= 240
    assert "alpha-nas" in ep_after["gist"] and "v0.1.0 on alpha-nas." in ep_after["gist"]
    assert "glacier vault" not in ep_after["gist"]
    assert ep_after["id"] == ep_before["id"]
    assert ep_after["recorded_at"] == ep_before["recorded_at"]
    assert ep_after["cues"] == ep_before["cues"]
    assert ep_after["subject_ids"] == [sub_id]
    assert ep_after["channel_id"] == ch_id
    assert ep_after["audience_id"] == "team-alpha"

    # Faded records drop out of automatic POST /v1/prime cued layer (unless "fade" is disabled)
    primed_auto = call1("POST", "/v1/prime", 200, {"event": {"text": "alpha-nas glacier vault upgrade"}})
    auto_cued_ids = {it["id"] for it in primed_auto["cued"]["items"]}
    assert episode_id not in auto_cued_ids
    assert pinned_id in {it["id"] for it in primed_auto["standing"]["items"]}

    primed_no_fade = call1(
        "POST",
        "/v1/prime",
        200,
        {
            "event": {"text": "alpha-nas glacier vault upgrade"},
            "disable_mechanisms": ["fade"],
        },
    )
    assert episode_id in {it["id"] for it in primed_no_fade["cued"]["items"]}

    # Plain GET /v1/memories (no q, no include_faded=true) excludes faded/superseded records;
    # ?include_faded=true lists faded records; ?q=... directly finds faded records!
    plain_list_ids = {m["id"] for m in call1("GET", "/v1/memories")["memories"]}
    assert plain_list_ids == protected_set
    with_faded_ids = {m["id"] for m in call1("GET", "/v1/memories?include_faded=true")["memories"]}
    assert with_faded_ids == protected_set | faded_set
    call1("GET", "/v1/memories?include_faded=maybe", 400)

    q_raw_hits = {m["id"] for m in call1("GET", "/v1/memories?q=glacier")["memories"]}
    assert episode_id in q_raw_hits
    q_fact_hits = {m["id"] for m in call1("GET", "/v1/memories?q=bench")["memories"]}
    assert ephemeral_fact_id in q_fact_hits
    edited = call1("PATCH", f"/v1/memories/{ephemeral_fact_id}", 200, {"content": "Updated text."})
    assert edited.get("status", "active") == "active" and edited.get("gist") is None
    assert ephemeral_fact_id not in {m["id"] for m in call1("GET", "/v1/memories?q=bench")["memories"]}
    pinned = call1("PUT", f"/v1/memories/{episode_id}/pin", 200)
    assert pinned["pinned"] and pinned["status"] == "active"
    assert episode_id in {m["id"] for m in call1("POST", "/v1/prime", 200, {"event": {"text": "vault"}})["standing"]["items"]}

print("Never-lost protection rules and Mechanism 5 (fade-to-gist, never delete, direct read/search, prime ablation) passed")

# ---------------------------------------------------------------------------
# 2. Mechanism 6 — Prospective/procedural Triggers & automatic Skill Demotion
# ---------------------------------------------------------------------------
with ExitStack() as stack:
    root = make_root(stack)
    policy(root, SCOUT, ALL_CALLS, SCOUT_TOKEN)
    sock = start(stack, SERVER, root)

    def call2(method, path, status=200, body=None):
        raw = "" if body is None else json.dumps(body, ensure_ascii=False)
        code, data = exchange(None, sock, SCOUT, SCOUT_TOKEN, method, path, raw)
        assert code == status, (method, path, code, status, data)
        return data

    # Armed open intent + armed active skills + unarmed fact
    armed_intent_id = call2(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "intent",
            "content": "Notify database oncall before schema switch.",
            "trigger": ["prod cutover", "schema deploy"],
            "cues": {"where": ["prod-db"]},
        },
    )["id"]
    reliable_skill_id = call2(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "skill",
            "content": "Verify replica lag under 100ms before promoting primary.",
            "trigger": ["prod cutover"],
        },
    )["id"]
    flaky_skill_id = call2(
        "POST",
        "/v1/memories",
        201,
        {
            "kind": "skill",
            "content": "Run legacy warm-cache curl script.",
            "trigger": ["prod cutover"],
        },
    )["id"]
    unarmed_fact_id = call2(
        "POST",
        "/v1/memories",
        201,
        {"kind": "fact", "content": "General note about prod cutover history."},
    )["id"]

    # Validate POST /v1/triggers input validation
    for bad_trig in ({}, {"situation": ""}, {"situation": "ok", "limit": 0}, {"situation": "ok", "limit": 51}, {"situation": "ok", "extra": 1}):
        call2("POST", "/v1/triggers", 400, bad_trig)

    # POST /v1/triggers fires open intent and active skills (intent ranks #1 with cue reinforcement)
    fired = call2(
        "POST",
        "/v1/triggers",
        200,
        {"situation": "Starting prod cutover window now", "cues": {"where": ["prod-db"]}},
    )["fired"]
    fired_ids = [m["id"] for m in fired]
    assert fired_ids[0] == armed_intent_id, fired_ids
    assert set(fired_ids) == {armed_intent_id, reliable_skill_id, flaky_skill_id}
    assert unarmed_fact_id not in fired_ids

    # POST /v1/prime fires matching triggers into cued with why == "triggered" even with zero content lexical overlap!
    primed_trig = call2("POST", "/v1/prime", 200, {"event": {"text": "Executing prod cutover checklist"}})
    by_id = {it["id"]: it for it in primed_trig["cued"]["items"]}
    assert by_id[armed_intent_id]["why"] == "triggered"
    assert by_id[reliable_skill_id]["why"] == "triggered"
    assert by_id[flaky_skill_id]["why"] == "triggered"
    assert 'why="triggered"' in primed_trig["cued"]["text"]

    # Disabling "triggers" prevents non-lexical triggered items from firing via triggers
    primed_no_trig = call2(
        "POST",
        "/v1/prime",
        200,
        {"event": {"text": "Executing prod cutover checklist"}, "disable_mechanisms": ["triggers"]},
    )
    assert {it["id"]: it["why"] for it in primed_no_trig["cued"]["items"]} == {
        unarmed_fact_id: "matches_event",
        armed_intent_id: "matches_event",
    }

    # PATCH can update trigger list
    patched_skill = call2(
        "PATCH",
        f"/v1/memories/{reliable_skill_id}",
        200,
        {"trigger": ["prod cutover", "failover drill"]},
    )
    assert patched_skill["trigger"] == ["prod cutover", "failover drill"]

    # Skill outcomes & automatic demotion once failure_count >= 3 and failure_count > success_count
    u1 = call2("POST", f"/v1/memories/{flaky_skill_id}/use", 200, {"outcome": "succeeded"})
    assert u1["status"] == "active" and u1["success_count"] == 1 and u1["failure_count"] == 0 and u1["stability"] > 1.0
    u2 = call2("POST", f"/v1/memories/{flaky_skill_id}/use", 200, {"outcome": "failed"})
    assert u2["status"] == "active" and u2["success_count"] == 1 and u2["failure_count"] == 1
    u3 = call2("POST", f"/v1/memories/{flaky_skill_id}/use", 200, {"outcome": "corrected"})
    assert u3["status"] == "active" and u3["success_count"] == 1 and u3["failure_count"] == 2
    u4 = call2("POST", f"/v1/memories/{flaky_skill_id}/use", 200, {"outcome": "failed"})
    assert u4["status"] == "demoted" and u4["success_count"] == 1 and u4["failure_count"] == 3

    # Repeat /use on demoted skill fails with 409 conflict
    dem_conflict = call2("POST", f"/v1/memories/{flaky_skill_id}/use", 409, {"outcome": "succeeded"})
    assert dem_conflict["error"]["code"] == "conflict"

    # Demoted skill drops out of POST /v1/triggers, POST /v1/prime, and GET /v1/memories, while staying directly readable
    fired_after = call2("POST", "/v1/triggers", 200, {"situation": "Starting prod cutover window now"})["fired"]
    assert {m["id"] for m in fired_after} == {armed_intent_id, reliable_skill_id}
    primed_after = call2("POST", "/v1/prime", 200, {"event": {"text": "Starting prod cutover legacy warm-cache"}})
    assert flaky_skill_id not in {it["id"] for it in primed_after["cued"]["items"]}
    assert flaky_skill_id not in {m["id"] for m in call2("GET", "/v1/memories")["memories"]}
    direct_demoted = call2("GET", f"/v1/memories/{flaky_skill_id}")
    assert direct_demoted["status"] == "demoted" and direct_demoted["failure_count"] == 3

print("Mechanism 6 (POST /v1/triggers, prime why=triggered, skill outcomes, and automatic skill demotion) passed")

# ---------------------------------------------------------------------------
# 3. Mechanism 7 — Per-mind/audience consolidation (`POST /v1/dream` & `memd dream` CLI)
#    + Narrative episode grounding + zero cross-mind/cross-audience leaks
# ---------------------------------------------------------------------------
with ExitStack() as outer:
    root = make_root(outer)
    write_multi_policy(root, [(SCOUT, ALL_CALLS, SCOUT_TOKEN), (PIP, ALL_CALLS, PIP_TOKEN)])
    scout_mind = root / ".local/share/botd-mem/minds" / SCOUT
    pip_mind = root / ".local/share/botd-mem/minds" / PIP

    with ExitStack() as stack:
        sock = start(stack, SERVER, root)

        def call3(method, path, status=200, body=None, agent=SCOUT, tok=SCOUT_TOKEN):
            raw = "" if body is None else json.dumps(body, ensure_ascii=False)
            code, data = exchange(None, sock, agent, tok, method, path, raw)
            assert code == status, (agent, method, path, code, status, data)
            return data

        # Seed episodes across minds ("scout" vs "pip") and audiences ("aud-eng", "aud-fin", None)
        eng_eps = []
        for idx, text in enumerate(
            [
                "Observed primary replication jitter during peak batch.",
                "Tuned wal_compression and checkpoint_timeout on replica.",
                "Verified zero replication lag across 24h canary load.",
            ]
        ):
            eid = call3(
                "POST",
                "/v1/memories",
                201,
                {
                    "kind": "episode",
                    "content": text,
                    "cues": {"topic": ["pg-replication"], "entities": [f"node-{idx}"]},
                    "audience_id": "aud-eng",
                },
            )["id"]
            eng_eps.append(eid)

        fin_eps = []
        for text in (
            "Exported Q4 ledger snapshot from billing replica.",
            "Reconciled billing replica row counts with archive.",
        ):
            fid = call3(
                "POST",
                "/v1/memories",
                201,
                {
                    "kind": "episode",
                    "content": text,
                    "cues": {"topic": ["pg-replication"]},  # SAME cue topic, DIFFERENT audience_id!
                    "audience_id": "aud-fin",
                },
            )["id"]
            fin_eps.append(fid)

        # Singleton episode with audience_id = None sharing topic "pg-replication" -> must NOT blend into aud-eng or aud-fin!
        unscoped_ep = call3(
            "POST",
            "/v1/memories",
            201,
            {
                "kind": "episode",
                "content": "Unscoped scratch note on replication.",
                "cues": {"topic": ["pg-replication"]},
            },
        )["id"]

        # Plain fact in scout (non-episode) for narrative grounding rejection check
        plain_non_ep = call3("POST", "/v1/memories", 201, {"kind": "fact", "content": "Not an episode."})["id"]

        # Episodes in PIP mind sharing exact same audience_id "aud-eng" and topic "pg-replication" -> must NEVER leak into scout!
        pip_eps = []
        for text in (
            "Pip private vault incident alpha.",
            "Pip private vault incident beta.",
        ):
            pid = call3(
                "POST",
                "/v1/memories",
                201,
                {
                    "kind": "episode",
                    "content": text,
                    "cues": {"topic": ["pg-replication"]},
                    "audience_id": "aud-eng",
                },
                agent=PIP,
                tok=PIP_TOKEN,
            )["id"]
            pip_eps.append(pid)

        # Narrative grounding validation on POST /v1/memories:
        # 1) Dangling UUID rejected with 400
        call3(
            "POST",
            "/v1/memories",
            400,
            {
                "kind": "narrative",
                "content": "Dangling lineage.",
                "derived_from": ["01938a6e-7c2b-7f3d-9e41-999999999999"],
            },
        )
        # 2) Non-episode UUID in same mind rejected with 400
        call3(
            "POST",
            "/v1/memories",
            400,
            {
                "kind": "narrative",
                "content": "Fact lineage invalid.",
                "derived_from": [plain_non_ep],
            },
        )
        # 3) Episode UUID from ANOTHER mind (PIP) rejected with 400!
        call3(
            "POST",
            "/v1/memories",
            400,
            {
                "kind": "narrative",
                "content": "Cross-mind lineage invalid.",
                "derived_from": [pip_eps[0]],
            },
        )
        call3("POST", "/v1/memories", 400, {
            "kind": "narrative", "content": "Mixed lineage.",
            "audience_id": "aud-eng", "derived_from": [eng_eps[0], fin_eps[0]],
        })
        scoped = call3("POST", "/v1/memories", 201, {
            "kind": "skill", "content": "Initial schedule.", "audience_id": "aud-eng", "trigger": ["rollout"],
        })
        changed = call3("POST", f"/v1/memories/{scoped['id']}/supersede", 201, {
            "content": "Updated schedule.", "reason": "Shift changed.",
        })
        assert changed["memory"]["audience_id"] == changed["change_note"]["audience_id"] == "aud-eng"
        assert changed["memory"]["trigger"] == ["rollout"]
        manual_belief_id = call3(
            "POST",
            "/v1/memories",
            201,
            {
                "kind": "belief",
                "content": "Manual grounded belief from unscoped episode.",
                "derived_from": [unscoped_ep],
            },
        )["id"]
        assert call3("GET", f"/v1/memories/{manual_belief_id}")["derived_from"] == [unscoped_ep]

        # Capture source episode bytes on disk before dreaming to prove episodes are NEVER modified or deleted
        eng_bytes_before = {eid: (scout_mind / f"{eid}.md").read_bytes() for eid in eng_eps}
        fin_bytes_before = {fid: (scout_mind / f"{fid}.md").read_bytes() for fid in fin_eps}
        pip_files_before = sorted(p.name for p in pip_mind.glob("*.md"))

        # Live CLI `memd dream` while daemon holds exclusive lock MUST fail closed
        live_cli = subprocess.run([SERVER, "dream"], env=make_xdg_env(root), capture_output=True, text=True)
        assert live_cli.returncode != 0

        # Online POST /v1/dream for scout
        dream_scout = call3("POST", "/v1/dream", 200, {"min_cluster_size": 2})
        assert dream_scout["faded_ids"] == []
        assert len(dream_scout["consolidated_ids"]) == 2, dream_scout

        cons_records = [call3("GET", f"/v1/memories/{cid}") for cid in dream_scout["consolidated_ids"]]
        by_aud = {r["audience_id"]: r for r in cons_records}
        assert set(by_aud.keys()) == {"aud-eng", "aud-fin"}, cons_records

        eng_cons = by_aud["aud-eng"]
        assert eng_cons["kind"] == "narrative"  # 3 episodes -> narrative
        assert eng_cons["source_type"] == "consolidated"
        assert eng_cons["derived_from"] == sorted(eng_eps)
        assert "billing" not in eng_cons["content"] and "Unscoped" not in eng_cons["content"] and "Pip private" not in eng_cons["content"]

        fin_cons = by_aud["aud-fin"]
        assert fin_cons["kind"] == "belief"  # 2 episodes -> belief
        assert fin_cons["source_type"] == "consolidated"
        assert fin_cons["derived_from"] == sorted(fin_eps)
        assert "checkpoint_timeout" not in fin_cons["content"] and "Unscoped" not in fin_cons["content"] and "Pip private" not in fin_cons["content"]

        # Source episodes untouched on disk; PIP mind untouched
        for eid, raw in eng_bytes_before.items():
            assert (scout_mind / f"{eid}.md").read_bytes() == raw
        for fid, raw in fin_bytes_before.items():
            assert (scout_mind / f"{fid}.md").read_bytes() == raw
        assert sorted(p.name for p in pip_mind.glob("*.md")) == pip_files_before

        # Idempotence: second POST /v1/dream creates zero duplicate consolidated records
        dream_again = call3("POST", "/v1/dream", 200, {})
        assert dream_again["consolidated_ids"] == [] and dream_again["faded_ids"] == []

        # Consolidation ablation hides consolidated records
        assert eng_cons["id"] in {m["id"] for m in call3("GET", "/v1/memories?q=replication")["memories"]}
        assert eng_cons["id"] not in {
            m["id"] for m in call3("GET", "/v1/memories?q=replication&disable=consolidation")["memories"]
        }
        doc = next(d for d in call3("GET", "/v1/export")["files"] if d["path"] == fin_cons["id"] + ".md")
        refusal = call3("POST", "/v1/import", 200, {"files": [doc]}, PIP, PIP_TOKEN)
        assert refusal["imported"] == 0 and len(refusal["refused"]) == 1
        call3("POST", f"/v1/memories/{eng_cons['id']}/supersede", 201,
              {"content": "Corrected replication policy.", "reason": "New evidence."})
        call3("DELETE", f"/v1/memories/{fin_eps[0]}", 204)
        assert call3("POST", "/v1/dream", 200, {})["consolidated_ids"] == []
        recall = call3("POST", "/v1/prime", 200, {"event": {"text": "billing replication"}})
        assert fin_cons["id"] not in {item["id"] for item in recall["cued"]["items"]}

    # Daemon stopped -> test offline `memd dream` CLI (flag validation, per-agent run, and full-store idempotence)
    for bad_cli in (["dream", "--unknown"], ["dream", "--agent"], ["dream", "--agent", "person"], ["dream", "--agent", "BAD_NAME"]):
        bad_run = subprocess.run([SERVER, *bad_cli], env=make_xdg_env(root), capture_output=True, text=True)
        assert bad_run.returncode == 2, (bad_cli, bad_run)

    cli_pip = subprocess.run(
        [SERVER, "dream", "--agent", PIP],
        env=make_xdg_env(root),
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"dreamed {PIP}: faded=0 consolidated=1" in cli_pip.stdout, cli_pip.stdout

    cli_all_idem = subprocess.run(
        [SERVER, "dream"],
        env=make_xdg_env(root),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "0 faded, 0 consolidated" in cli_all_idem.stdout, cli_all_idem.stdout

    with ExitStack() as verify_stack:
        vsock = start(verify_stack, SERVER, root)
        st, pip_list = exchange(None, vsock, PIP, PIP_TOKEN, "GET", "/v1/memories", "")
        assert st == 200
        pip_cons = [m for m in pip_list["memories"] if m["source_type"] == "consolidated"]
        assert len(pip_cons) == 1
        assert pip_cons[0]["kind"] == "belief"
        assert pip_cons[0]["audience_id"] == "aud-eng"
        assert pip_cons[0]["derived_from"] == sorted(pip_eps)
        assert "checkpoint_timeout" not in pip_cons[0]["content"]

print("Mechanism 7 (POST /v1/dream, offline memd dream CLI, narrative episode grounding, idempotence, and zero cross-mind/audience leaks) passed")

# ---------------------------------------------------------------------------
# 4. Mechanism 8 — Working Self (persistence, restart, backup/restore, prime goal bias)
#    + Live MCP end-to-end for memory_triggers, memory_dream, memory_working_self
# ---------------------------------------------------------------------------
with ExitStack() as outer:
    root = make_root(outer)
    write_multi_policy(
        root,
        [
            (SCOUT, ALL_CALLS, SCOUT_TOKEN),
            (PIP, ["list", "read"], READONLY_TOKEN),
        ],
    )
    ws_file = root / ".local/state/botd-mem/working-self" / f"{SCOUT}.json"

    with ExitStack() as stack:
        sock = start(stack, SERVER, root)

        def call4(method, path, status=200, body=None, agent=SCOUT, tok=SCOUT_TOKEN):
            raw = "" if body is None else body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            code, data = exchange(None, sock, agent, tok, method, path, raw)
            assert code == status, (agent, method, path, code, status, data)
            return data

        # Empty working-self starts at [] without creating files; enforces auth & own_mind
        assert call4("GET", "/v1/working-self") == {"agent": SCOUT, "goals": []}
        assert not ws_file.exists()
        call4("GET", "/v1/working-self?mind=pip", 403)
        call4("POST", "/v1/working-self?mind=pip", 403, {"goals": ["x"]})
        assert call4("GET", "/v1/working-self", agent=PIP, tok=READONLY_TOKEN) == {"agent": PIP, "goals": []}
        call4("POST", "/v1/working-self", 403, {"goals": ["x"]}, agent=PIP, tok=READONLY_TOKEN)

        # Validation on POST /v1/working-self
        for bad_ws in (
            {},
            {"goals": "not-a-list"},
            {"goals": [""]},
            {"goals": ["   "]},
            {"goals": ["x" * 501]},
            {"goals": [f"g{i}" for i in range(21)]},
            {"goals": ["ok"], "extra": 1},
            '{"goals":["a"],"goals":["b"]}',
        ):
            call4("POST", "/v1/working-self", 400, bad_ws)

        # Persist active working-self goals (0600 file mode)
        goals = ["complete zfs snapshot verification", "harden tls rotation"]
        assert call4("POST", "/v1/working-self", 200, {"goals": goals}) == {"agent": SCOUT, "goals": goals}
        assert ws_file.is_file() and stat.S_IMODE(ws_file.lstat().st_mode) == 0o600

        # Working-self file security: 0644 and symlink fail closed (500) without touching target
        saved_ws = ws_file.read_bytes()
        ws_file.chmod(0o644)
        call4("GET", "/v1/working-self", 500)
        call4("POST", "/v1/working-self", 500, {"goals": ["tamper"]})
        ws_file.chmod(0o600)

        decoy = root / "decoy-ws.json"
        decoy.write_bytes(b"do-not-overwrite")
        decoy.chmod(0o600)
        ws_file.unlink()
        ws_file.symlink_to(decoy)
        call4("GET", "/v1/working-self", 500)
        call4("POST", "/v1/working-self", 500, {"goals": ["tamper"]})
        assert decoy.read_bytes() == b"do-not-overwrite"
        ws_file.unlink()
        ws_file.write_bytes(saved_ws)
        ws_file.chmod(0o600)
        assert call4("GET", "/v1/working-self") == {"agent": SCOUT, "goals": goals}

        # Seed older goal-relevant memory FIRST and newer shorter non-goal memory SECOND
        zfs_mem_id = call4(
            "POST",
            "/v1/memories",
            201,
            {"kind": "fact", "content": "Infrastructure checklist item for zfs snapshot verification workflow."},
        )["id"]
        time.sleep(0.02)
        other_mem_id = call4(
            "POST",
            "/v1/memories",
            201,
            {"kind": "fact", "content": "Infrastructure checklist item for printer toner."},
        )["id"]

        # 1) When both match event.text, persisted working-self goal biases zfs_mem_id above newer/shorter other_mem_id!
        primed_biased = call4("POST", "/v1/prime", 200, {"event": {"text": "Infrastructure checklist item"}})
        assert [it["id"] for it in primed_biased["cued"]["items"]] == [zfs_mem_id, other_mem_id]

        # 2) Disabling "working_self" flips ranking back to shorter/newer lexical match!
        primed_unbiased = call4(
            "POST",
            "/v1/prime",
            200,
            {"event": {"text": "Infrastructure checklist item"}, "disable_mechanisms": ["working_self"]},
        )
        assert [it["id"] for it in primed_unbiased["cued"]["items"]] == [other_mem_id, zfs_mem_id]

        # 3) Generic event with zero lexical overlap surfaces goal-relevant memory via working-self!
        primed_goal_surface = call4("POST", "/v1/prime", 200, {"event": {"text": "Morning focus planning"}})
        assert [it["id"] for it in primed_goal_surface["cued"]["items"]] == [zfs_mem_id]

        # 4) Ad-hoc request `goals` on POST /v1/prime also work and merge with persisted working-self
        primed_req_goal = call4(
            "POST",
            "/v1/prime",
            200,
            {"event": {"text": "Infrastructure checklist item"}, "goals": ["printer toner replacement"]},
        )
        assert set(it["id"] for it in primed_req_goal["cued"]["items"]) == {zfs_mem_id, other_mem_id}

        # 5) Live MCP verification for memory_working_self, memory_triggers, memory_dream, memory_remember, memory_prime
        with ExitStack() as mcp_stack:
            mcp = McpClient(mcp_stack, sock, {"HOME": str(root), "MEMD_TEST_TOKEN": SCOUT_TOKEN})
            assert mcp.request("initialize")["result"]["serverInfo"]["name"] == "memd"
            tool_names = {t["name"] for t in mcp.request("tools/list")["result"]["tools"]}
            assert {"memory_triggers", "memory_dream", "memory_working_self"}.issubset(tool_names)

            is_err, ws_read = mcp.call_tool("memory_working_self")
            assert not is_err and ws_read == {"agent": SCOUT, "goals": goals}

            new_goals = ["ship phase 3b cleanly"]
            is_err, ws_updated = mcp.call_tool("memory_working_self", {"goals": new_goals})
            assert not is_err and ws_updated == {"agent": SCOUT, "goals": new_goals}

            is_err, ep_a = mcp.call_tool(
                "memory_remember",
                {
                    "kind": "episode",
                    "content": "Completed MCP trigger integration test.",
                    "cues": {"topic": ["phase3b-mcp"]},
                    "audience_id": "mcp-suite",
                },
            )
            assert not is_err
            is_err, ep_b = mcp.call_tool(
                "memory_remember",
                {
                    "kind": "episode",
                    "content": "Completed MCP dream consolidation test.",
                    "cues": {"topic": ["phase3b-mcp"]},
                    "audience_id": "mcp-suite",
                },
            )
            assert not is_err

            is_err, mcp_skill = mcp.call_tool(
                "memory_remember",
                {
                    "kind": "skill",
                    "content": "Run `blood test --engine vm` before full verify.",
                    "trigger": ["pre-commit verification"],
                    "audience_id": "mcp-suite",
                },
            )
            assert not is_err
            skill_id = mcp_skill["id"]

            is_err, trig_res = mcp.call_tool("memory_triggers", {"situation": "Running pre-commit verification", "limit": 5})
            assert not is_err and [m["id"] for m in trig_res["fired"]] == [skill_id]

            is_err, use_ok = mcp.call_tool("memory_use", {"id": skill_id, "outcome": "succeeded"})
            assert not is_err and use_ok["success_count"] == 1

            is_err, dream_mcp = mcp.call_tool("memory_dream", {"min_cluster_size": 2})
            assert not is_err and len(dream_mcp["consolidated_ids"]) == 1

            is_err, primed_mcp = mcp.call_tool(
                "memory_prime",
                {"text": "Running pre-commit verification", "goals": ["verify zfs snapshot"]},
            )
            assert not is_err
            assert any(it["id"] == skill_id and it["why"] == "triggered" for it in primed_mcp["cued"]["items"])

            # Strict MCP -32602 validation on Phase 3B tools
            for bad_name, bad_args in (
                ("memory_triggers", {}),
                ("memory_triggers", {"situation": "ok", "limit": 99}),
                ("memory_dream", {"fade_threshold": 1.5}),
                ("memory_dream", {"min_cluster_size": 1}),
                ("memory_working_self", {"goals": [""]}),
                ("memory_remember", {"content": "x", "derived_from": ["not-a-uuid"]}),
                ("memory_remember", {"content": "x", "audience_id": ""}),
            ):
                err_reply = mcp.request("tools/call", {"name": bad_name, "arguments": bad_args})
                assert "error" in err_reply and err_reply["error"]["code"] == -32602, (bad_name, bad_args, err_reply)

    # Restart persistence + offline backup & restore (including legacy backup compatibility without working-self/)
    bak_dir = root / "backup-phase3b"
    subprocess.run([SERVER, "backup", str(bak_dir)], env=make_xdg_env(root), check=True)
    assert (bak_dir / "working-self").stat().st_mode & 0o777 == 0o700
    assert (bak_dir / "working-self" / f"{SCOUT}.json").stat().st_mode & 0o777 == 0o600

    restored_root = make_root(outer)
    policy(restored_root, SCOUT, ALL_CALLS, SCOUT_TOKEN)
    subprocess.run([SERVER, "restore", str(bak_dir)], env=make_xdg_env(restored_root), check=True)

    with ExitStack() as rstack:
        rsock = start(rstack, SERVER, restored_root)
        st, r_ws = exchange(None, rsock, SCOUT, SCOUT_TOKEN, "GET", "/v1/working-self", "")
        assert st == 200 and r_ws == {"agent": SCOUT, "goals": ["ship phase 3b cleanly"]}

    # Legacy backup without working-self/ still restores cleanly
    (bak_dir / "working-self" / f"{SCOUT}.json").unlink()
    (bak_dir / "working-self").rmdir()
    legacy_root = make_root(outer)
    policy(legacy_root, SCOUT, ALL_CALLS, SCOUT_TOKEN)
    subprocess.run([SERVER, "restore", str(bak_dir)], env=make_xdg_env(legacy_root), check=True)
    with ExitStack() as lstack:
        lsock = start(lstack, SERVER, legacy_root)
        st, l_ws = exchange(None, lsock, SCOUT, SCOUT_TOKEN, "GET", "/v1/working-self", "")
        assert st == 200 and l_ws == {"agent": SCOUT, "goals": []}

print("Mechanism 8 (working-self persistence, restart + backup/restore durability, goal bias) and live MCP Phase 3B tools passed")
