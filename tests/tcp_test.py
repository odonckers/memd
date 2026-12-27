"""Live TCP listener (`memd serve --listen`) and remote MCP (`memd mcp --endpoint`) behavioral suite."""
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from uuid import UUID
import xml.etree.ElementTree as ET

from replay import digest, exchange, make_root, start

SERVER = sys.argv[1]
SCOUT = "scout"
PIP = "pip"
SCOUT_TOKEN = "ab" * 32
PIP_TOKEN = "cd" * 32
WRONG_TOKEN = "ef" * 32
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
KINDS = ("fact", "episode", "intent", "skill", "trait", "narrative", "belief")


def write_policy(root: Path, grants_spec: list[tuple[str, list[str], str]]) -> None:
    expires = int(time.time() * 1000) + 120_000
    grants = [
        {
            "agent": agent,
            "calls": calls,
            "token_sha256": digest(tok),
            "expires": expires,
        }
        for agent, calls, tok in grants_spec
        if calls
    ]
    tmp = root / "access.json.tmp"
    tmp.write_text(json.dumps({"version": 1, "grants": grants}))
    os.chmod(tmp, 0o600)
    os.replace(tmp, root / "access.json")


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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


def assert_zero_tcp_sockets(pid: int) -> None:
    checked = False
    proc_fd = Path(f"/proc/{pid}/fd")
    if proc_fd.is_dir():
        inodes = set()
        for entry in proc_fd.iterdir():
            try:
                target = os.readlink(entry)
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                inodes.add(target[8:-1])
        tcp_inodes = set()
        for table in (f"/proc/{pid}/net/tcp", f"/proc/{pid}/net/tcp6"):
            p = Path(table)
            if p.is_file():
                for line in p.read_text().splitlines()[1:]:
                    cols = line.split()
                    if len(cols) >= 10:
                        tcp_inodes.add(cols[9])
        leaked = inodes & tcp_inodes
        assert not leaked, f"default memd serve opened TCP socket inodes: {leaked}"
        checked = True

    lsof = shutil.which("lsof")
    if lsof:
        res = subprocess.run(
            [lsof, "-Pan", "-p", str(pid), "-iTCP"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        lines = [ln for ln in res.stdout.splitlines() if ln.strip() and not ln.startswith("COMMAND")]
        assert not lines, f"default memd serve opened TCP sockets:\n{res.stdout}"
        checked = True

    assert checked, "neither /proc/<pid>/fd nor lsof was available to inspect open TCP sockets"


def start_tcp(stack: ExitStack, root: Path):
    sock = root / "botd-mem/memory.sock"
    env = {
        "HOME": str(root),
        "MEMD_TEST_HOME": str(root),
        "XDG_RUNTIME_DIR": str(root),
        "BOTD_MEM_ACCESS_FILE": str(root / "access.json"),
    }
    for attempt in range(5):
        port = pick_free_port()
        err_path = root / f"serve-{attempt}.err"
        err_file = stack.enter_context(open(err_path, "wb"))
        proc = subprocess.Popen(
            [SERVER, "serve", "--listen", f"127.0.0.1:{port}"],
            env=env,
            umask=0o077,
            stderr=err_file,
        )
        ready = False
        for _ in range(250):
            if proc.poll() is not None:
                break
            try:
                st, body = tcp_exchange("127.0.0.1", port, "", "", "GET", "/v1/capabilities")
                with socket.socket(socket.AF_UNIX) as uprobe:
                    uprobe.connect(str(sock))
                if st == 200 and body["server"]["name"] == "memd":
                    ready = True
                    break
            except OSError:
                time.sleep(0.02)
        if ready:
            stack.callback(proc.kill)
            assert sock.stat().st_mode & 0o777 == 0o600
            return proc, sock, port, err_path
        proc.kill()
        proc.wait(timeout=2)
    raise RuntimeError("failed to bind memd serve --listen on an ephemeral loopback port")


class TcpMcpSession:
    def __init__(self, stack: ExitStack, endpoint: str, env: dict[str, str], agent: str | None = SCOUT):
        cmd = [SERVER, "mcp", "--endpoint", endpoint]
        if agent is not None:
            cmd.extend(["--agent", agent])
        self.proc = stack.enter_context(
            subprocess.Popen(
                cmd,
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

    def request(self, method: str, params=None):
        req_id = self.next_id
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"MCP closed early on {method}: stderr={self.proc.stderr.read() if self.proc.stderr else ''}"
        reply = json.loads(line)
        assert reply["jsonrpc"] == "2.0" and reply["id"] == req_id, reply
        return reply

    def call_tool(self, name: str, arguments=None):
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        reply = self.request("tools/call", params)
        assert "result" in reply, reply
        res = reply["result"]
        return res["isError"], json.loads(res["content"][0]["text"])


# 1. CLI flag validation (exit code 2 on malformed/ambiguous/duplicate flags)
for bad_serve in (
    ["serve", "--listen"],
    ["serve", "--listen", "127.0.0.1:0"],
    ["serve", "--listen", "[::1]:0"],
    ["serve", "--listen", "localhost:8787"],
    ["serve", "--listen", "127.0.0.1:99999"],
    ["serve", "--unknown"],
    ["serve", "--listen", "127.0.0.1:8787", "--listen", "127.0.0.1:8788"],
):
    r = subprocess.run([SERVER, *bad_serve], env={}, capture_output=True, timeout=5)
    assert r.returncode == 2, (bad_serve, r.returncode, r.stderr)

for bad_mcp, bad_env in (
    (["mcp", "--socket", "/tmp/a.sock", "--endpoint", "tcp://127.0.0.1:8787"], {}),
    (["mcp", "--endpoint", "tcp://127.0.0.1:0"], {}),
    (["mcp", "--endpoint", "tcp://localhost:8787"], {}),
    (["mcp", "--endpoint", "http://127.0.0.1:8787"], {}),
    (["mcp", "--endpoint"], {}),
    (["mcp", "--endpoint", "tcp://127.0.0.1:8787", "--endpoint", "tcp://127.0.0.1:8788"], {}),
    (
        ["mcp", "--endpoint", "tcp://127.0.0.1:8787"],
        {"BOTD_MEM_SOCKET_CREDENTIALS": "/tmp/c.json", "MEMD_MCP_TOKEN": SCOUT_TOKEN},
    ),
    (
        ["mcp", "--endpoint", "tcp://127.0.0.1:8787"],
        {"MEMD_TEST_TOKEN": SCOUT_TOKEN, "MEMD_MCP_TOKEN": SCOUT_TOKEN},
    ),
):
    r = subprocess.run([SERVER, *bad_mcp], env=bad_env, capture_output=True, timeout=5)
    assert r.returncode == 2, (bad_mcp, bad_env, r.returncode, r.stderr)

# 2. Default `memd serve` binds ONLY the 0600 Unix socket and ZERO TCP sockets
with ExitStack() as default_stack:
    default_root = make_root(default_stack)
    write_policy(default_root, [(SCOUT, ALL_CALLS, SCOUT_TOKEN)])
    err_log = default_root / "default.err"
    err_fh = default_stack.enter_context(open(err_log, "wb"))
    default_env = {
        "HOME": str(default_root),
        "MEMD_TEST_HOME": str(default_root),
        "XDG_RUNTIME_DIR": str(default_root),
        "BOTD_MEM_ACCESS_FILE": str(default_root / "access.json"),
    }
    default_proc = default_stack.enter_context(
        subprocess.Popen([SERVER, "serve"], env=default_env, umask=0o077, stderr=err_fh)
    )
    default_stack.callback(default_proc.kill)
    default_sock = default_root / "botd-mem/memory.sock"
    for _ in range(250):
        assert default_proc.poll() is None
        try:
            st, caps = exchange(None, default_sock, SCOUT, "", "GET", "/v1/capabilities", "")
            if st == 200 and caps["server"]["name"] == "memd":
                break
        except OSError:
            time.sleep(0.02)
    else:
        raise TimeoutError(default_sock)

    assert_zero_tcp_sockets(default_proc.pid)
    err_text = err_log.read_text(encoding="utf-8")
    assert "serving on " in err_text and "listening on tcp://" not in err_text, err_text

    # Second `memd serve --listen` against an already-locked store must fail closed with exit 1
    spare_port = pick_free_port()
    dup = subprocess.run(
        [SERVER, "serve", "--listen", f"127.0.0.1:{spare_port}"],
        env=default_env,
        capture_output=True,
        timeout=5,
    )
    assert dup.returncode == 1, (dup.returncode, dup.stderr)

# 3. Opt-in `memd serve --listen 127.0.0.1:<port>` dual-listener + full protocol invariants
with ExitStack() as stack:
    root = make_root(stack)
    write_policy(
        root,
        [
            (SCOUT, ALL_CALLS, SCOUT_TOKEN),
            (PIP, ALL_CALLS, PIP_TOKEN),
        ],
    )
    proc, sock, port, err_path = start_tcp(stack, root)
    endpoint = f"tcp://127.0.0.1:{port}"
    stderr_boot = err_path.read_text(encoding="utf-8")
    assert f"serving on {sock}" in stderr_boot, stderr_boot
    assert f"listening on {endpoint}" in stderr_boot, stderr_boot

    # 3a. Anonymous discovery works on TCP; protected routes enforce auth
    st, caps = tcp_exchange("127.0.0.1", port, "", "", "GET", "/v1/capabilities")
    assert st == 200 and caps["server"]["name"] == "memd", (st, caps)

    st, err_missing = tcp_exchange("127.0.0.1", port, SCOUT, "", "GET", "/v1/memories")
    assert st == 403 and err_missing["error"]["code"] == "forbidden", (st, err_missing)

    # Large POST body with wrong token must return clean HTTP 403 JSON without TCP RST
    big_body = json.dumps({"kind": "fact", "content": "x" * 16000})
    st, err_wrong = tcp_exchange("127.0.0.1", port, SCOUT, WRONG_TOKEN, "POST", "/v1/memories", big_body)
    assert st == 403 and err_wrong["error"]["code"] == "forbidden", (st, err_wrong)

    # 3b. Dual-listener coherence: write over TCP across all 7 kinds, read over Unix & TCP
    ch_id = "01938a6e-7c2b-7f3d-9e41-0000000000aa"
    sub_id = "01938a6e-7c2b-7f3d-9e41-0000000000bb"
    ids_by_kind: dict[str, str] = {}
    for kind in KINDS:
        rec_body: dict = {"kind": kind, "content": f"nas orchard {kind} record"}
        if kind == "intent":
            rec_body["channel_id"] = ch_id
            rec_body["subject_ids"] = [sub_id]
            rec_body["valid_to"] = "2020-01-01T00:00:00Z"
            rec_body["source_type"] = "user_stated"
            rec_body["payload"] = {"priority": 1, "tags": ["nas", "tcp"]}
        st, created = tcp_exchange(
            "127.0.0.1", port, SCOUT, SCOUT_TOKEN, "POST", "/v1/memories", json.dumps(rec_body)
        )
        assert st == 201 and UUID(created["id"]).version == 7, (kind, st, created)
        ids_by_kind[kind] = created["id"]

        # Verify immediately readable over the local 0600 Unix socket too
        ust, urec = exchange(None, sock, SCOUT, SCOUT_TOKEN, "GET", f"/v1/memories/{created['id']}", "")
        assert ust == 200 and urec["kind"] == kind and urec["content"] == f"nas orchard {kind} record"

    # Edit, pin, list, and prime over TCP
    fact_id = ids_by_kind["fact"]
    st, edited = tcp_exchange(
        "127.0.0.1",
        port,
        SCOUT,
        SCOUT_TOKEN,
        "PATCH",
        f"/v1/memories/{fact_id}",
        json.dumps({"content": "nas orchard fact record updated"}),
    )
    assert st == 200 and edited["content"] == "nas orchard fact record updated"

    st, pinned = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "PUT", f"/v1/memories/{fact_id}/pin")
    assert st == 200 and pinned["pinned"] is True

    st, listed = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "GET", "/v1/memories?kind=intent")
    assert st == 200 and [m["id"] for m in listed["memories"]] == [ids_by_kind["intent"]]

    st, primed = tcp_exchange(
        "127.0.0.1",
        port,
        SCOUT,
        SCOUT_TOKEN,
        "POST",
        "/v1/prime",
        json.dumps({"event": {"text": "nas orchard intent record"}}),
    )
    assert st == 200, primed
    assert [m["id"] for m in primed["standing"]["items"]] == [fact_id]
    ET.fromstring(primed["cued"]["text"])
    assert any(m["id"] == ids_by_kind["intent"] and m["overdue"] is True for m in primed["cued"]["items"])

    # 3c. Cross-mind isolation over TCP
    for bad_mind in ("pip", "person"):
        st, cm_err = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "GET", f"/v1/memories?mind={bad_mind}")
        assert st == 403 and cm_err["error"]["code"] == "forbidden", (bad_mind, st, cm_err)

    st, pip_read = tcp_exchange("127.0.0.1", port, PIP, PIP_TOKEN, "GET", f"/v1/memories/{fact_id}")
    assert st == 404 and pip_read["error"]["code"] == "not_found", (st, pip_read)
    st, pip_del = tcp_exchange("127.0.0.1", port, PIP, PIP_TOKEN, "DELETE", f"/v1/memories/{fact_id}")
    assert st == 404 and pip_del["error"]["code"] == "not_found", (st, pip_del)

    # 3d. Live policy revocation over TCP
    fact_file = root / ".local/share/botd-mem/minds" / SCOUT / f"{fact_id}.md"
    bytes_before = fact_file.read_bytes()
    write_policy(root, [(PIP, ALL_CALLS, PIP_TOKEN)])
    st, rev_read = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "GET", f"/v1/memories/{fact_id}")
    assert st == 403 and rev_read["error"]["code"] == "forbidden"
    st, rev_del = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "DELETE", f"/v1/memories/{fact_id}")
    assert st == 403 and rev_del["error"]["code"] == "forbidden"
    assert fact_file.read_bytes() == bytes_before

    # Restore grant
    write_policy(root, [(SCOUT, ALL_CALLS, SCOUT_TOKEN), (PIP, ALL_CALLS, PIP_TOKEN)])
    st, ok_again = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "GET", f"/v1/memories/{fact_id}")
    assert st == 200 and ok_again["id"] == fact_id

    # 3e. 3s receive deadline and truncated frame fail-closed over TCP
    t0 = time.monotonic()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as stalled:
        stalled.sendall(b"GET /v1/memories")
        stalled.settimeout(4.5)
        assert stalled.recv(1024) == b""
    elapsed = time.monotonic() - t0
    assert 2.5 <= elapsed <= 4.5, f"expected ~3s deadline, got {elapsed:.2f}s"

    trunc_payload = b'{"kind":"fact","content":"never saved"}'
    with socket.create_connection(("127.0.0.1", port), timeout=5) as trunc:
        raw_req = (
            b"POST /v1/memories HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{port}\r\n".encode()
            + f"Memory-Agent: {SCOUT}\r\n".encode()
            + f"Authorization: Bearer {SCOUT_TOKEN}\r\n".encode()
            + b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(trunc_payload)}\r\n\r\n".encode()
            + trunc_payload[:-4]
        )
        trunc.sendall(raw_req)
        trunc.shutdown(socket.SHUT_WR)
        reply_wire = trunc.recv(4096)
        assert reply_wire.startswith(b"HTTP/1.1 400 "), reply_wire

    # Healthy TCP & Unix requests immediately succeed afterwards
    st, check_list = tcp_exchange("127.0.0.1", port, SCOUT, SCOUT_TOKEN, "GET", "/v1/memories")
    assert st == 200 and len(check_list["memories"]) == len(KINDS)
    assert all("never saved" not in m["content"] for m in check_list["memories"])

    # 4. `memd mcp --endpoint tcp://127.0.0.1:<port>`
    # 4a. Anonymous discovery without token; protected calls rejected without token
    with ExitStack() as anon_stack:
        anon_mcp = TcpMcpSession(anon_stack, endpoint, {"HOME": str(root)}, agent=None)
        assert anon_mcp.request("initialize")["result"]["serverInfo"]["name"] == "memd"
        cap_res = anon_mcp.request("resources/read", {"uri": "memd://capabilities"})["result"]["contents"][0]
        assert json.loads(cap_res["text"])["server"]["name"] == "memd"
        is_err, tool_caps = anon_mcp.call_tool("memory_capabilities")
        assert not is_err and tool_caps["server"]["name"] == "memd"

        is_err, no_tok_err = anon_mcp.call_tool("memory_remember", {"content": "anonymous write forbidden"})
        assert is_err and no_tok_err["error"]["code"] == "unavailable", no_tok_err

    # 4b. Authenticated MCP over TCP via MEMD_MCP_TOKEN
    with ExitStack() as tok_stack:
        mcp = TcpMcpSession(tok_stack, endpoint, {"HOME": str(root), "MEMD_MCP_TOKEN": SCOUT_TOKEN})
        assert mcp.request("initialize")["result"]["protocolVersion"] == "2025-06-18"
        is_err, created_mcp = mcp.call_tool(
            "memory_remember",
            {"kind": "skill", "content": "Verify NAS backups weekly.", "payload": {"cadence": "weekly"}},
        )
        assert not is_err and UUID(created_mcp["id"]).version == 7
        mcp_id = created_mcp["id"]

        is_err, read_mcp = mcp.call_tool("memory_read", {"id": mcp_id})
        assert not is_err and read_mcp["kind"] == "skill" and read_mcp["payload"] == {"cadence": "weekly"}

        is_err, recalled_mcp = mcp.call_tool("memory_recall", {"kind": "skill", "q": "backups"})
        assert not is_err and any(m["id"] == mcp_id for m in recalled_mcp["memories"])

        is_err, forgotten_mcp = mcp.call_tool("memory_forget", {"id": mcp_id})
        assert not is_err and forgotten_mcp == {"forgotten": True}

    # 4c. Credentials file binding with `"endpoint": "tcp://127.0.0.1:<port>"`
    creds_path = root / "tcp-credentials.json"
    creds_path.write_text(
        json.dumps(
            {
                "version": 1,
                "endpoint": endpoint,
                "tokens": [{"agent": SCOUT, "token": SCOUT_TOKEN}],
            }
        )
    )
    os.chmod(creds_path, 0o600)

    with ExitStack() as cred_stack:
        cmcp = TcpMcpSession(
            cred_stack,
            endpoint,
            {"HOME": str(root), "BOTD_MEM_SOCKET_CREDENTIALS": str(creds_path)},
        )
        is_err, rfact = cmcp.call_tool("memory_read", {"id": fact_id})
        assert not is_err and rfact["id"] == fact_id

    # Mismatched endpoint, socket-bound doc on TCP, and ambiguous socket+endpoint docs all fail closed
    for bad_doc in (
        {
            "version": 1,
            "endpoint": f"tcp://127.0.0.1:{port + 1 if port < 65000 else port - 1}",
            "tokens": [{"agent": SCOUT, "token": SCOUT_TOKEN}],
        },
        {
            "version": 1,
            "socket": str(sock),
            "tokens": [{"agent": SCOUT, "token": SCOUT_TOKEN}],
        },
        {
            "version": 1,
            "socket": str(sock),
            "endpoint": endpoint,
            "tokens": [{"agent": SCOUT, "token": SCOUT_TOKEN}],
        },
    ):
        creds_path.write_text(json.dumps(bad_doc))
        os.chmod(creds_path, 0o600)
        with ExitStack() as bad_stack:
            bmcp = TcpMcpSession(
                bad_stack,
                endpoint,
                {"HOME": str(root), "BOTD_MEM_SOCKET_CREDENTIALS": str(creds_path)},
            )
            is_err, err_out = bmcp.call_tool("memory_read", {"id": fact_id})
            assert is_err and err_out["error"]["code"] == "unavailable", (bad_doc, err_out)

    # 4d. Closed port & truncated HTTP frame fail closed on `memd mcp --endpoint`
    closed_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    closed_srv.bind(("127.0.0.1", 0))
    closed_port = closed_srv.getsockname()[1]
    closed_srv.close()

    with ExitStack() as closed_stack:
        xmcp = TcpMcpSession(
            closed_stack,
            f"tcp://127.0.0.1:{closed_port}",
            {"HOME": str(root), "MEMD_MCP_TOKEN": SCOUT_TOKEN},
        )
        res_err = xmcp.request("resources/read", {"uri": "memd://capabilities"})
        assert "error" in res_err and res_err["error"]["code"] == -32000, res_err
        is_err, tool_err = xmcp.call_tool("memory_read", {"id": fact_id})
        assert is_err and tool_err["error"]["code"] == "unavailable", tool_err

    mock_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    mock_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    mock_srv.bind(("127.0.0.1", 0))
    mock_port = mock_srv.getsockname()[1]
    mock_srv.listen(1)

    def serve_truncated():
        try:
            conn, _ = mock_srv.accept()
            conn.recv(4096)
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 30\r\n\r\n{\"truncated\""
            )
            conn.close()
        finally:
            mock_srv.close()

    th = threading.Thread(target=serve_truncated, daemon=True)
    th.start()
    with ExitStack() as trunc_stack:
        tmcp = TcpMcpSession(
            trunc_stack,
            f"tcp://127.0.0.1:{mock_port}",
            {"HOME": str(root), "MEMD_MCP_TOKEN": SCOUT_TOKEN},
        )
        is_err, trunc_err = tmcp.call_tool("memory_capabilities")
        assert is_err and trunc_err["error"]["code"] == "unavailable", trunc_err
    th.join(timeout=2)

print("opt-in TCP listener, zero-TCP default, dual poll loop, auth, deadlines, and remote MCP passed")
