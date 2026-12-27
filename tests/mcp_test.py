"""Live end-to-end test of the open MCP stdio bridge (`memd mcp`) against `memd serve`."""
from contextlib import ExitStack
import json
import os
import subprocess
import sys

from replay import make_root, policy, start
from uuid import UUID

SERVER = sys.argv[1]
AGENT = "scout"
TOKEN = "ab" * 32
ALL_CALLS = ["remember", "read", "edit", "pin", "forget", "list", "prime_with_person"]
EXPECTED_TOOLS = {
    "memory_capabilities",
    "memory_remember",
    "memory_read",
    "memory_edit",
    "memory_pin",
    "memory_forget",
    "memory_recall",
    "memory_prime",
    "memory_supersede",
    "memory_use",
    "memory_triggers",
    "memory_dream",
    "memory_working_self",
}


class McpSession:
    def __init__(self, stack, sock, env):
        self.proc = stack.enter_context(subprocess.Popen(
            [SERVER, "mcp", "--socket", str(sock), "--agent", AGENT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        ))
        stack.callback(self.close)
        self.next_id = 1

    def close(self):
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None):
        req_id = self.next_id
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"MCP closed early on {method}: stderr={self.proc.stderr.read()}"
        reply = json.loads(line)
        assert reply["jsonrpc"] == "2.0" and reply["id"] == req_id, reply
        return reply

    def raw_line(self, text):
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"MCP closed early on {text!r}: stderr={self.proc.stderr.read()}"
        return json.loads(line)

    def send_only(self, text):
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def call_tool(self, name, arguments=None):
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        reply = self.request("tools/call", params)
        assert "result" in reply, reply
        res = reply["result"]
        text = res["content"][0]["text"]
        return res["isError"], json.loads(text)


with ExitStack() as stack:
    root = make_root(stack)
    policy(root, AGENT, ALL_CALLS, TOKEN)
    sock = start(stack, SERVER, root)
    mind = root / ".local/share/botd-mem/minds" / AGENT

    # 1. Full MCP session using MEMD_TEST_TOKEN.
    with ExitStack() as mcp_stack:
        mcp = McpSession(mcp_stack, sock, {"HOME": str(root), "MEMD_TEST_TOKEN": TOKEN})

        init = mcp.request("initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test"}})
        assert init["result"]["protocolVersion"] == "2025-03-26"
        assert init["result"]["serverInfo"]["name"] == "memd"

        # Notification must produce no reply; ping proves the stream stayed aligned.
        mcp.notify("notifications/initialized")
        assert mcp.request("ping")["result"] == {}

        tools_resp = mcp.request("tools/list")["result"]["tools"]
        assert {t["name"] for t in tools_resp} == EXPECTED_TOOLS, tools_resp

        resources = mcp.request("resources/list")["result"]["resources"]
        assert [r["uri"] for r in resources] == ["memd://capabilities"]
        cap_res = mcp.request("resources/read", {"uri": "memd://capabilities"})["result"]["contents"][0]
        assert cap_res["uri"] == "memd://capabilities"
        assert json.loads(cap_res["text"])["server"]["name"] == "memd"

        is_err, caps = mcp.call_tool("memory_capabilities")
        assert not is_err and caps["server"]["name"] == "memd"

        # Remember two facts: one standing (pinned) and one cued.
        is_err, first = mcp.call_tool("memory_remember", {"content": "Always store timestamps in UTC."})
        assert not is_err and UUID(first["id"]).version == 7
        mid1 = first["id"]
        file1 = mind / f"{mid1}.md"
        assert file1.is_file()

        is_err, second = mcp.call_tool("memory_remember", {"content": "The orchard gate opens at dawn."})
        assert not is_err and UUID(second["id"]).version == 7
        mid2 = second["id"]

        # Read back and edit.
        is_err, read1 = mcp.call_tool("memory_read", {"id": mid1})
        assert not is_err and read1["kind"] == "fact" and read1["content"] == "Always store timestamps in UTC."

        is_err, edited1 = mcp.call_tool("memory_edit", {"id": mid1, "content": "Always store timestamps in UTC RFC3339."})
        assert not is_err and edited1["content"] == "Always store timestamps in UTC RFC3339."

        # Pin first fact for standing layer.
        is_err, pinned1 = mcp.call_tool("memory_pin", {"id": mid1, "pinned": True})
        assert not is_err and pinned1["pinned"] is True

        # Recall with search query and pinned filter.
        is_err, recalled = mcp.call_tool("memory_recall", {"q": "orchard", "limit": 10})
        assert not is_err and [m["id"] for m in recalled["memories"]] == [mid2]

        is_err, pinned_list = mcp.call_tool("memory_recall", {"pinned": True})
        assert not is_err and [m["id"] for m in pinned_list["memories"]] == [mid1]

        # Prime: standing + cued, then cached standing_hash.
        is_err, primed = mcp.call_tool("memory_prime", {"text": "Check the orchard gate schedule"})
        assert not is_err
        assert [m["id"] for m in primed["standing"]["items"]] == [mid1]
        assert [m["id"] for m in primed["cued"]["items"]] == [mid2]

        is_err, primed_cached = mcp.call_tool("memory_prime", {
            "text": "Check the orchard gate schedule",
            "standing_hash": primed["standing"]["hash"],
        })
        assert not is_err
        assert primed_cached["standing"]["unchanged"] is True
        assert primed_cached["context_hash"] == primed["context_hash"]

        # Unpin first fact.
        is_err, unpinned1 = mcp.call_tool("memory_pin", {"id": mid1, "pinned": False})
        assert not is_err and unpinned1["pinned"] is False

        # Negative/security path: revoke grant and confirm MCP fails closed without touching disk.
        policy(root, AGENT, [], TOKEN)
        disk_before = file1.read_bytes()
        is_err, denied_read = mcp.call_tool("memory_read", {"id": mid1})
        assert is_err and denied_read["error"]["code"] == "forbidden", denied_read
        is_err, denied_forget = mcp.call_tool("memory_forget", {"id": mid1})
        assert is_err and denied_forget["error"]["code"] == "forbidden", denied_forget
        assert file1.is_file() and file1.read_bytes() == disk_before

        # Restore grant and forget mid1.
        policy(root, AGENT, ALL_CALLS, TOKEN)
        is_err, forgotten = mcp.call_tool("memory_forget", {"id": mid1})
        assert not is_err and forgotten == {"forgotten": True}
        assert not file1.exists()
        assert (mind / "forgotten" / f"{mid1}.md").is_file()

    # 2. Verify JSON-RPC 2.0 strict validation, protocol versions, and batching live.
    with ExitStack() as proto_stack:
        pmcp = McpSession(proto_stack, sock, {"HOME": str(root), "MEMD_TEST_TOKEN": TOKEN})

        # Default protocol version is 2025-06-18; 2024-11-05 is also negotiated.
        assert pmcp.request("initialize")["result"]["protocolVersion"] == "2025-06-18"
        assert pmcp.request("initialize", {"protocolVersion": "2024-11-05"})["result"]["protocolVersion"] == "2024-11-05"

        # Missing or wrong jsonrpc version -> -32600.
        r_no_ver = pmcp.raw_line(json.dumps({"id": 1, "method": "ping"}))
        assert r_no_ver["error"]["code"] == -32600 and r_no_ver["id"] == 1, r_no_ver
        r_old_ver = pmcp.raw_line(json.dumps({"jsonrpc": "1.0", "id": 2, "method": "ping"}))
        assert r_old_ver["error"]["code"] == -32600 and r_old_ver["id"] == 2, r_old_ver

        # Empty object and missing method -> -32600 with id null (never ignored).
        for raw in ("{}", json.dumps({"jsonrpc": "2.0"})):
            err = pmcp.raw_line(raw)
            assert err["error"]["code"] == -32600 and err["id"] is None, (raw, err)

        # Invalid id types -> -32600 with id null.
        for bad_id in (True, {}, [], None, 1.5):
            err = pmcp.raw_line(json.dumps({"jsonrpc": "2.0", "id": bad_id, "method": "ping"}))
            assert err["error"]["code"] == -32600 and err["id"] is None, (bad_id, err)
        err_exp = pmcp.raw_line('{"jsonrpc":"2.0","id":1e2,"method":"ping"}')
        assert err_exp["error"]["code"] == -32600 and err_exp["id"] is None, err_exp

        # Non-object params -> -32602.
        for bad_params in (123, "scalar", [], None):
            err = pmcp.raw_line(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping", "params": bad_params}))
            assert err["error"]["code"] == -32602 and err["id"] == 9, (bad_params, err)

        # Tool argument schema enforcement (additionalProperties: false, non-null payload, field types) -> -32602
        mid2_before = (mind / f"{mid2}.md").read_bytes()
        files_before = set(mind.glob("*.md"))
        bad_tool_calls = [
            ("memory_edit", {"id": mid2, "content": 42}),
            ("memory_edit", {"id": mid2, "kind": "belief", "valid_too": "2028-01-01T00:00:00Z"}),
            ("memory_edit", {"id": mid2, "payload": None}),
            ("memory_remember", {"content": "peach", "payload": None}),
            ("memory_remember", {"content": "peach", "payload": []}),
            ("memory_remember", {"content": "peach", "subject_ids": [123]}),
            ("memory_remember", {"content": "peach", "extra_key": True}),
            ("memory_recall", {"kind": ""}),
            ("memory_recall", {"kind": None}),
            ("memory_capabilities", {"unexpected": 1}),
        ]
        for name, bad_args in bad_tool_calls:
            reply = pmcp.request("tools/call", {"name": name, "arguments": bad_args})
            assert "error" in reply and reply["error"]["code"] == -32602, (name, bad_args, reply)
        assert (mind / f"{mid2}.md").read_bytes() == mid2_before
        assert set(mind.glob("*.md")) == files_before

        # Batch requests, empty batch, and all-notification batch.
        batch_reply = pmcp.raw_line(json.dumps([
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]))
        assert batch_reply == [
            {"jsonrpc": "2.0", "id": 1, "result": {}},
            {"jsonrpc": "2.0", "id": 2, "result": {}},
        ], batch_reply

        empty_batch = pmcp.raw_line("[]")
        assert empty_batch["error"]["code"] == -32600 and empty_batch["id"] is None, empty_batch

        pmcp.send_only(json.dumps([{"jsonrpc": "2.0", "method": "notifications/initialized"}]))
        assert pmcp.request("ping")["result"] == {}

    # 3. Verify BOTD_MEM_SOCKET_CREDENTIALS (0600 credentials file) works with `memd mcp`.
    creds_path = root / "credentials.json"
    creds_path.write_text(json.dumps({
        "version": 1,
        "socket": str(sock),
        "tokens": [{"agent": AGENT, "token": TOKEN}],
    }))
    os.chmod(creds_path, 0o600)

    with ExitStack() as cred_stack:
        mcp2 = McpSession(cred_stack, sock, {
            "HOME": str(root),
            "BOTD_MEM_SOCKET_CREDENTIALS": str(creds_path),
        })
        assert mcp2.request("initialize")["result"]["serverInfo"]["name"] == "memd"
        is_err, read2 = mcp2.call_tool("memory_read", {"id": mid2})
        assert not is_err and read2["content"] == "The orchard gate opens at dawn."

    # Also verify a world-readable credentials file (0644) is rejected.
    os.chmod(creds_path, 0o644)
    with ExitStack() as bad_cred_stack:
        mcp3 = McpSession(bad_cred_stack, sock, {
            "HOME": str(root),
            "BOTD_MEM_SOCKET_CREDENTIALS": str(creds_path),
        })
        is_err, err_body = mcp3.call_tool("memory_read", {"id": mid2})
        assert is_err and err_body["error"]["code"] == "unavailable", err_body

    # 4. Verify truncated HTTP replies and non-200 resources/read fail closed.
    import socket as pysock
    import threading

    def run_mock_socket(sock_path, wire_bytes):
        srv = pysock.socket(pysock.AF_UNIX, pysock.SOCK_STREAM)
        srv.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        srv.listen(1)

        def serve():
            try:
                conn, _ = srv.accept()
                conn.recv(4096)
                conn.sendall(wire_bytes)
                conn.close()
            finally:
                srv.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        return t

    trunc_sock = root / "trunc.sock"
    t1 = run_mock_socket(
        trunc_sock,
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 20\r\n\r\n{\"truncated\"",
    )
    with ExitStack() as mock_stack:
        m_trunc = McpSession(mock_stack, trunc_sock, {"HOME": str(root), "MEMD_TEST_TOKEN": TOKEN})
        is_err, err_body = m_trunc.call_tool("memory_capabilities")
        assert is_err and err_body["error"]["code"] == "unavailable", (is_err, err_body)
    t1.join(timeout=2)

    err500_sock = root / "err500.sock"
    body500 = b'{"error":{"code":"internal","message":"boom"}}'
    t2 = run_mock_socket(
        err500_sock,
        b"HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\nContent-Length: "
        + str(len(body500)).encode() + b"\r\n\r\n" + body500,
    )
    with ExitStack() as mock_stack:
        m_err = McpSession(mock_stack, err500_sock, {"HOME": str(root), "MEMD_TEST_TOKEN": TOKEN})
        resp = m_err.request("resources/read", {"uri": "memd://capabilities"})
        assert "error" in resp and resp["error"]["code"] == -32000, resp
    t2.join(timeout=2)

    print("open MCP initialize, tools, resources, CRUD, priming, revocation, strict JSON-RPC, batching, and framing passed")
