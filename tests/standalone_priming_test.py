"""Standalone startup (without MEMD_TEST_HOME), CLI flags, policy prime alignment, scoping, and timeout_ms."""
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from replay import digest, exchange, make_root

SERVER = sys.argv[1]
SCOUT = "scout"
PIP = "pip"
READER = "reader"
SCOUT_TOKEN = "11" * 32
PIP_TOKEN = "22" * 32
READER_TOKEN = "33" * 32
WRONG_TOKEN = "ff" * 32
CH_A = "01938a6e-7c2b-7f3d-9e41-0000000000aa"
CH_B = "01938a6e-7c2b-7f3d-9e41-0000000000bb"


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_access(path: Path, specs: list[tuple[str, list[str], str]]) -> None:
    expires = int(time.time() * 1000) + 180_000
    grants = [
        {
            "agent": agent,
            "calls": calls,
            "token_sha256": digest(tok),
            "expires": expires,
        }
        for agent, calls, tok in specs
    ]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "grants": grants}))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def tcp_exchange(host: str, port: int, agent: str, token: str, method: str, path: str, body: str = ""):
    conn = HTTPConnection(host, port, timeout=5)
    payload = body.encode("utf-8")
    if path == "/v1/capabilities" and not token and not agent:
        headers = {"Connection": "close"}
    else:
        headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(payload)),
            "Connection": "close",
        }
        if agent:
            headers["Memory-Agent"] = agent
        if token:
            headers["Authorization"] = "Bearer " + token
    try:
        conn.request(method, path, headers=headers)
        if payload:
            conn.send(payload)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else None
    finally:
        conn.close()


def wait_unix(proc: subprocess.Popen, sock: Path) -> None:
    for _ in range(250):
        assert proc.poll() is None, f"memd exited early with rc={proc.returncode}"
        try:
            with socket.socket(socket.AF_UNIX) as probe:
                probe.connect(str(sock))
            assert sock.stat().st_mode & 0o777 == 0o600
            return
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.02)
    raise TimeoutError(f"timed out waiting for {sock}")


# 1. CLI flag validation for new standalone flags
for bad_args in (
    ["serve", "--socket"],
    ["serve", "--socket", "relative.sock"],
    ["serve", "--socket", "/"],
    ["serve", "--socket", "/tmp/../bad.sock"],
    ["serve", "--socket", "/tmp/a.sock", "--socket", "/tmp/b.sock"],
    ["serve", "--access-file"],
    ["serve", "--access-file", "access.json"],
    ["serve", "--access-file", "/tmp/a.json", "--access-file", "/tmp/b.json"],
    ["serve", "--data-dir"],
    ["serve", "--data-dir", "data"],
    ["serve", "--data-dir", "/tmp/a", "--data-dir", "/tmp/b"],
):
    res = subprocess.run([SERVER, *bad_args], env={}, capture_output=True, timeout=5)
    assert res.returncode == 2, (bad_args, res.returncode, res.stderr)

# 2. Standalone startup WITHOUT MEMD_TEST_HOME or HOME using --data-dir, --socket, --access-file, --listen
with ExitStack() as stack:
    root = make_root(stack)
    data_dir = root / "standalone-data"
    data_dir.mkdir(mode=0o755)  # verify normal umask parent --data-dir works while subdirs are 0700
    sock_path = root / "run-dir/custom.sock"
    access_path = root / "policies/access.json"
    access_path.parent.mkdir(mode=0o700)
    write_access(
        access_path,
        [
            # Grant uses "prime" (not legacy "prime_with_person")
            (SCOUT, ["prime", "remember", "list", "read", "pin"], SCOUT_TOKEN),
            # Grant uses legacy "prime_with_person"
            (PIP, ["prime_with_person", "remember", "list"], PIP_TOKEN),
            # Reader lacks both prime and prime_with_person
            (READER, ["list"], READER_TOKEN),
        ],
    )
    port = pick_free_port()
    proc = stack.enter_context(
        subprocess.Popen(
            [
                SERVER,
                "serve",
                "--data-dir",
                str(data_dir),
                "--socket",
                str(sock_path),
                "--access-file",
                str(access_path),
                "--listen",
                f"127.0.0.1:{port}",
            ],
            env={},  # ZERO env vars: no MEMD_TEST_HOME, no HOME, no XDG_*, no BOTD_MEM_ACCESS_FILE
            umask=0o077,
            stderr=subprocess.PIPE,
        )
    )
    stack.callback(proc.kill)
    wait_unix(proc, sock_path)

    # Capabilities advertise "prime" over both Unix and TCP
    st_u, caps_u = exchange(None, sock_path, "", "", "GET", "/v1/capabilities", "")
    st_t, caps_t = tcp_exchange("127.0.0.1", port, "", "", "GET", "/v1/capabilities")
    assert st_u == 200 and st_t == 200 and caps_u == caps_t
    assert "prime" in caps_u["calls"], caps_u

    # Policy accepts BOTH "prime" and "prime_with_person" for /v1/prime and /v1/triggers; denies unauthorized
    for agent, tok in ((SCOUT, SCOUT_TOKEN), (PIP, PIP_TOKEN)):
        st, _ = exchange(None, sock_path, agent, tok, "POST", "/v1/prime", json.dumps({"event": {"text": "hello"}}))
        assert st == 200, (agent, st)
        st, _ = tcp_exchange("127.0.0.1", port, agent, tok, "POST", "/v1/triggers", json.dumps({"situation": "hello"}))
        assert st == 200, (agent, st)

    for bad_agent, bad_tok in ((READER, READER_TOKEN), (SCOUT, WRONG_TOKEN), ("unknown", SCOUT_TOKEN)):
        st, body = exchange(None, sock_path, bad_agent, bad_tok, "POST", "/v1/prime", json.dumps({"event": {"text": "hi"}}))
        assert st == 403 and body["error"]["code"] == "forbidden", (bad_agent, st, body)
        st, body = exchange(None, sock_path, bad_agent, bad_tok, "POST", "/v1/triggers", json.dumps({"situation": "hi"}))
        assert st == 403 and body["error"]["code"] == "forbidden", (bad_agent, st, body)

    def post(path: str, payload: dict, expected: int = 200):
        st, body = exchange(None, sock_path, SCOUT, SCOUT_TOKEN, "POST", path, json.dumps(payload))
        assert st == expected, (path, payload, st, body)
        return body

    # Seed records across audiences and channels
    pin_global = post("/v1/memories", {"kind": "fact", "content": "Global safety invariant."}, 201)["id"]
    pin_aud_a = post("/v1/memories", {"kind": "fact", "content": "Audience alpha standing policy.", "audience_id": "aud-a"}, 201)["id"]
    pin_aud_b = post("/v1/memories", {"kind": "fact", "content": "Audience beta confidential policy.", "audience_id": "aud-b"}, 201)["id"]
    for pid in (pin_global, pin_aud_a, pin_aud_b):
        st, _ = exchange(None, sock_path, SCOUT, SCOUT_TOKEN, "PUT", f"/v1/memories/{pid}/pin", "")
        assert st == 200

    cued_global = post("/v1/memories", {"kind": "fact", "content": "Shared orchard deployment checklist."}, 201)["id"]
    cued_a_cha = post("/v1/memories", {"kind": "fact", "content": "Alpha channel-a orchard deployment step.", "audience_id": "aud-a", "channel_id": CH_A}, 201)["id"]
    cued_a_chb = post("/v1/memories", {"kind": "fact", "content": "Alpha channel-b orchard deployment step.", "audience_id": "aud-a", "channel_id": CH_B}, 201)["id"]
    cued_b_cha = post("/v1/memories", {"kind": "fact", "content": "Beta channel-a secret orchard deployment step.", "audience_id": "aud-b", "channel_id": CH_A}, 201)["id"]
    trig_aud_b = post("/v1/memories", {"kind": "skill", "content": "Beta private orchard trigger.", "trigger": ["orchard"], "audience_id": "aud-b"}, 201)["id"]

    # Prime scoped to aud-a + CH_A: includes global + aud-a/CH_A, zero bleed from aud-b or CH_B
    primed_a = post(
        "/v1/prime",
        {"event": {"text": "orchard deployment"}, "audience_id": "aud-a", "channel_id": CH_A, "timeout_ms": 500},
    )
    stand_a = {it["id"] for it in primed_a["standing"]["items"]}
    cued_a = {it["id"] for it in primed_a["cued"]["items"]}
    assert stand_a == {pin_global, pin_aud_a}, stand_a
    assert cued_a == {cued_global, cued_a_cha}, cued_a
    assert pin_aud_b not in stand_a
    assert cued_a_chb not in cued_a and cued_b_cha not in cued_a and trig_aud_b not in cued_a

    # Prime scoped to aud-b + CH_A: sees aud-b records and global, never aud-a
    primed_b = post(
        "/v1/prime",
        {"event": {"text": "orchard deployment"}, "audience_id": "aud-b", "channel_id": CH_A, "timeout_ms": 10},
    )
    stand_b = {it["id"] for it in primed_b["standing"]["items"]}
    cued_b = {it["id"] for it in primed_b["cued"]["items"]}
    assert stand_b == {pin_global, pin_aud_b}, stand_b
    assert cued_b == {trig_aud_b, cued_global, cued_b_cha}, cued_b

    # GET /v1/memories?audience_id=... enforces intra-mind audience scoping
    st, list_a = exchange(None, sock_path, SCOUT, SCOUT_TOKEN, "GET", "/v1/memories?audience_id=aud-a", "")
    assert st == 200
    list_a_ids = {m["id"] for m in list_a["memories"]}
    assert {pin_global, pin_aud_a, cued_global, cued_a_cha, cued_a_chb} == list_a_ids, list_a_ids
    assert pin_aud_b not in list_a_ids and cued_b_cha not in list_a_ids and trig_aud_b not in list_a_ids

    for bad_q in ("audience_id=", "audience_id=aud-a&audience_id=aud-b"):
        st, _ = exchange(None, sock_path, SCOUT, SCOUT_TOKEN, "GET", f"/v1/memories?{bad_q}", "")
        assert st == 400, (bad_q, st)

    # Validation for timeout_ms (10..=10000) and audience_id on POST /v1/prime
    post("/v1/prime", {"event": {"text": "orchard"}, "timeout_ms": 10000, "audience_id": None}, 200)
    post("/v1/prime", {"event": {"text": "orchard"}, "timeout_ms": None}, 200)
    for bad_timeout in (0, 9, 10001, -1, 1.5, "500"):
        post("/v1/prime", {"event": {"text": "orchard"}, "timeout_ms": bad_timeout}, 400)
    for bad_aud in ("", "a" * 129, 123, "bad\tctrl"):
        post("/v1/prime", {"event": {"text": "orchard"}, "audience_id": bad_aud}, 400)

    # Deterministic budget enforcement over both Unix and TCP
    first_s_tok = primed_a["standing"]["items"][0]["tokens"]
    first_c_tok = primed_a["cued"]["items"][0]["tokens"]
    tight_req = {
        "event": {"text": "orchard deployment"},
        "audience_id": "aud-a",
        "channel_id": CH_A,
        "budget": {"standing": first_s_tok, "cued": first_c_tok},
    }
    tight_u = post("/v1/prime", tight_req, 200)
    st_t, tight_t = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "POST", "/v1/prime", json.dumps(tight_req))
    assert st_t == 200
    assert len(tight_u["standing"]["items"]) == 1 and tight_u["left_out"]["standing"] == 1
    assert len(tight_u["cued"]["items"]) == 1 and tight_u["left_out"]["cued"] == 1
    assert [i["id"] for i in tight_u["standing"]["items"]] == [i["id"] for i in tight_t["standing"]["items"]]
    assert [i["id"] for i in tight_u["cued"]["items"]] == [i["id"] for i in tight_t["cued"]["items"]]

# 3. Standalone XDG startup WITHOUT MEMD_TEST_HOME: canonical $XDG_RUNTIME_DIR/botd-mem/memory.sock and fallback
with ExitStack() as stack:
    root = make_root(stack)
    xdg_rt = root / "runtime"
    xdg_rt.mkdir(mode=0o700)
    cfg_dir = root / ".config/botd-mem"
    cfg_dir.mkdir(parents=True, mode=0o700)
    write_access(cfg_dir / "access.json", [(SCOUT, ["prime", "list"], SCOUT_TOKEN)])
    # Uses default access.json under $HOME/.config/botd-mem/access.json and canonical $XDG_RUNTIME_DIR/botd-mem/memory.sock
    proc = stack.enter_context(
        subprocess.Popen(
            [SERVER, "serve"],
            env={"HOME": str(root), "XDG_RUNTIME_DIR": str(xdg_rt)},
            umask=0o077,
            stderr=subprocess.PIPE,
        )
    )
    stack.callback(proc.kill)
    canonical_sock = xdg_rt / "botd-mem/memory.sock"
    wait_unix(proc, canonical_sock)
    st, listed = exchange(None, canonical_sock, SCOUT, SCOUT_TOKEN, "GET", "/v1/memories", "")
    assert st == 200 and listed["memories"] == []

# 4. Fallback socket $XDG_STATE_HOME/botd-mem/run/memory.sock when XDG_RUNTIME_DIR is unset (no MEMD_TEST_HOME)
with ExitStack() as stack:
    root = make_root(stack)
    state_home = root / "state"
    state_home.mkdir(mode=0o700)
    cfg_dir = root / ".config/botd-mem"
    cfg_dir.mkdir(parents=True, mode=0o700)
    write_access(cfg_dir / "access.json", [(SCOUT, ["prime", "list"], SCOUT_TOKEN)])
    proc = stack.enter_context(
        subprocess.Popen(
            [SERVER, "serve"],
            env={"HOME": str(root), "XDG_STATE_HOME": str(state_home)},
            umask=0o077,
            stderr=subprocess.PIPE,
        )
    )
    stack.callback(proc.kill)
    fallback_sock = state_home / "botd-mem/run/memory.sock"
    wait_unix(proc, fallback_sock)
    st, caps = exchange(None, fallback_sock, "", "", "GET", "/v1/capabilities", "")
    assert st == 200 and "prime" in caps["calls"]

print("standalone startup, CLI flags, policy prime alignment, scoping, and timeout_ms passed")
