#!/usr/bin/env python3
"""Multi-container Docker NAS integration suite for `memd serve --listen` + `memlib` + `memd mcp --endpoint`.

Spins up two isolated Linux containers on a dedicated Docker bridge network:
  1. `memd-nas`: runs `memd serve --listen 0.0.0.0:8787` backed by a persistent Docker volume.
  2. `memlib-client`: runs compiled Blood `memlib` (`example.main`) and `memd mcp --endpoint tcp://<nas-ip>:8787`.

Exercises all 6 scenarios from odonckers/memd#27:
  1. Anonymous `/v1/capabilities` discovery across containers.
  2. Scoped typed memory CRUD (`fact`, `episode`, `intent`, `skill`, `trait`, `narrative`, `belief`), listing, and priming.
  3. Auth enforcement: missing token `403`, wrong token `403`, live token revocation `403`, cross-mind `403`/`404`.
  4. Container restart durability: stop, remove, and recreate `memd-nas` on the persistent volume; verify memories and `primings.jsonl` survive intact.
  5. Fail-closed behavior on unreachable/closed port and truncated HTTP request/response frames.
  6. Clean teardown of containers, bridge network, temporary volume, and ephemeral image tags in `finally`.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import UUID

REPO_ROOT = Path(__file__).resolve().parent.parent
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


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def make_policy_json(grants_spec: list[tuple[str, list[str], str]]) -> str:
    expires = int(time.time() * 1000) + 300_000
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
    return json.dumps({"version": 1, "grants": grants})


def redact_tokens(text: str) -> str:
    for secret in (SCOUT_TOKEN, PIP_TOKEN, WRONG_TOKEN):
        text = text.replace(secret, "<redacted>")
    return text


def run_cmd(cmd: list[str], *, input_text: str | None = None, check: bool = True, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if check and res.returncode != 0:
        raise RuntimeError(
            redact_tokens(
                f"command failed (rc={res.returncode}): {' '.join(cmd)}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
            )
        )
    return res


def exec_client(
    container: str,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    check: bool = True,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    cmd = ["docker", "exec", "-i"]
    env_file: str | None = None
    try:
        if env:
            fd, env_file = tempfile.mkstemp(prefix="memd-docker-env-")
            try:
                os.chmod(env_file, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    for k, v in env.items():
                        fh.write(f"{k}={v}\n")
            except BaseException:
                os.close(fd)
                raise
            cmd.extend(["--env-file", env_file])
        cmd.append(container)
        cmd.extend(args)
        return run_cmd(cmd, input_text=input_text, check=check, timeout=timeout)
    finally:
        if env_file and os.path.exists(env_file):
            os.unlink(env_file)


def write_nas_policy(nas_container: str, policy_json: str) -> None:
    exec_client(
        nas_container,
        [
            "/bin/sh",
            "-c",
            "umask 077 && cat > /var/lib/memd/access.json.tmp && chmod 600 /var/lib/memd/access.json.tmp && mv /var/lib/memd/access.json.tmp /var/lib/memd/access.json",
        ],
        input_text=policy_json,
    )


def container_ip(container: str, network: str) -> str:
    res = run_cmd(
        [
            "docker",
            "inspect",
            "-f",
            f'{{{{with index .NetworkSettings.Networks "{network}"}}}}{{{{.IPAddress}}}}{{{{end}}}}',
            container,
        ]
    )
    ip = res.stdout.strip()
    assert ip, f"empty IP for {container} on {network}"
    return ip


def wait_for_nas(client_container: str, nas_container: str, nas_ip: str, port: int = 8787) -> None:
    probe_py = (
        "import http.client, json, sys\n"
        "c = http.client.HTTPConnection(sys.argv[1], int(sys.argv[2]), timeout=2)\n"
        "c.request('GET', '/v1/capabilities', headers={'Connection': 'close'})\n"
        "r = c.getresponse()\n"
        "b = json.loads(r.read())\n"
        "assert r.status == 200 and b['server']['name'] == 'memd'\n"
    )
    for _ in range(150):
        state = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", nas_container], check=False)
        if state.stdout.strip() != "true":
            logs = run_cmd(["docker", "logs", nas_container], check=False)
            raise RuntimeError(f"memd-nas exited unexpectedly:\n{logs.stdout}\n{logs.stderr}")
        probe = exec_client(
            client_container,
            ["python3", "-c", probe_py, nas_ip, str(port)],
            check=False,
            timeout=10,
        )
        if probe.returncode == 0:
            logs = run_cmd(["docker", "logs", nas_container])
            combined = f"{logs.stdout}\n{logs.stderr}"
            assert f"listening on tcp://0.0.0.0:{port}" in combined, combined
            return
        time.sleep(0.1)
    logs = run_cmd(["docker", "logs", nas_container], check=False)
    raise TimeoutError(f"timed out waiting for memd-nas at {nas_ip}:{port}:\n{logs.stdout}\n{logs.stderr}")


def mcp_batch(
    client_container: str,
    endpoint: str,
    messages: list[dict],
    *,
    agent: str | None = SCOUT,
    env: dict[str, str] | None = None,
) -> list[dict]:
    args = ["/usr/local/bin/memd", "mcp", "--endpoint", endpoint]
    if agent is not None:
        args.extend(["--agent", agent])
    payload = "\n".join(json.dumps(m) for m in messages) + "\n"
    res = exec_client(client_container, args, env=env, input_text=payload)
    return [json.loads(line) for line in res.stdout.splitlines() if line.strip()]


def parse_exchange_output(raw: str) -> tuple[int, dict | None]:
    status_line, _, rest = raw.partition("\n")
    status = int(status_line.strip())
    body = json.loads(rest) if rest.strip() else None
    return status, body


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--memlib-dir",
        default=str(REPO_ROOT.parent / "memlib"),
        help="Path to local memlib checkout (default: ../memlib)",
    )
    parser.add_argument(
        "--keep-images",
        action="store_true",
        help="Keep built Docker image tags after teardown",
    )
    args = parser.parse_args()

    if shutil.which("docker") is None:
        sys.exit("docker CLI not found on PATH")

    memlib_dir = Path(args.memlib_dir).resolve()
    if not (memlib_dir / "workspace.blood").is_file():
        sys.exit(f"memlib workspace not found at {memlib_dir}")

    tag = f"memd-nas-{secrets.token_hex(4)}"
    memd_image = f"{tag}-memd:test"
    client_image = f"{tag}-client:test"
    network = f"{tag}-net"
    volume = f"{tag}-vol"
    nas_name = f"{tag}-nas"
    client_name = f"{tag}-client"

    try:
        print(f"==> [1/7] Building memd NAS image ({memd_image})")
        run_cmd(
            [
                "docker",
                "build",
                "-f",
                str(REPO_ROOT / "docker/Dockerfile"),
                "--target",
                "memd",
                "-t",
                memd_image,
                str(REPO_ROOT),
            ],
            timeout=600,
        )

        print(f"==> [2/7] Building memlib-client image ({client_image}) from {memlib_dir}")
        run_cmd(
            [
                "docker",
                "build",
                "-f",
                str(REPO_ROOT / "docker/Dockerfile"),
                "--target",
                "memlib-client",
                "--build-context",
                f"memlib={memlib_dir}",
                "-t",
                client_image,
                str(REPO_ROOT),
            ],
            timeout=600,
        )

        print(f"==> [3/7] Creating isolated Docker bridge network ({network}) and persistent volume ({volume})")
        run_cmd(["docker", "network", "create", "--driver", "bridge", network])
        run_cmd(["docker", "volume", "create", volume])

        initial_policy = make_policy_json(
            [
                (SCOUT, ALL_CALLS, SCOUT_TOKEN),
                (PIP, ALL_CALLS, PIP_TOKEN),
            ]
        )
        run_cmd(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "-v",
                f"{volume}:/var/lib/memd",
                "--entrypoint",
                "/bin/sh",
                memd_image,
                "-c",
                "umask 077 && chmod 0700 /var/lib/memd && cat > /var/lib/memd/access.json && chmod 0600 /var/lib/memd/access.json",
            ],
            input_text=initial_policy,
        )

        run_cmd(
            [
                "docker",
                "run",
                "-d",
                "--name",
                nas_name,
                "--network",
                network,
                "-v",
                f"{volume}:/var/lib/memd",
                memd_image,
                "serve",
                "--listen",
                "0.0.0.0:8787",
            ]
        )
        run_cmd(
            [
                "docker",
                "run",
                "-d",
                "--name",
                client_name,
                "--network",
                network,
                "--entrypoint",
                "/bin/sh",
                client_image,
                "-c",
                "sleep 600",
            ]
        )

        nas_ip = container_ip(nas_name, network)
        endpoint = f"tcp://{nas_ip}:8787"
        wait_for_nas(client_name, nas_name, nas_ip, 8787)
        print(f"    memd-nas ready at {endpoint}")

        # Scenario 1: Anonymous /v1/capabilities discovery across containers (memlib + memd mcp)
        print("==> [4/7] Verifying Scenario 1 (anonymous capabilities) and Scenario 2 (typed CRUD/list/prime)")
        cap_out = exec_client(
            client_name,
            ["/usr/local/bin/memlib-example", endpoint, SCOUT, "capabilities"],
        ).stdout
        caps = json.loads(cap_out)
        assert caps["protocol"] == "0.1" and caps["server"]["name"] == "memd", caps

        anon_replies = mcp_batch(
            client_name,
            endpoint,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "memd://capabilities"}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memory_capabilities"}},
            ],
            agent=None,
        )
        assert len(anon_replies) == 3
        assert json.loads(anon_replies[1]["result"]["contents"][0]["text"])["server"]["name"] == "memd"
        assert anon_replies[2]["result"]["isError"] is False

        # Scenario 2: Scoped typed memory CRUD across kinds, listing, and priming via memlib + memd mcp
        scout_env = {"MEMLIB_TEST_TOKEN": SCOUT_TOKEN}
        ids_by_kind: dict[str, str] = {}
        for kind in KINDS:
            rem_out = exec_client(
                client_name,
                [
                    "/usr/local/bin/memlib-example",
                    endpoint,
                    SCOUT,
                    "remember-kind",
                    kind,
                    f"Docker NAS {kind} memory for orchard",
                ],
                env=scout_env,
            ).stdout
            uid = json.loads(rem_out)["id"]
            assert UUID(uid).version == 7, (kind, uid)
            ids_by_kind[kind] = uid

            read_out = exec_client(
                client_name,
                ["/usr/local/bin/memlib-example", endpoint, SCOUT, "read", uid],
                env=scout_env,
            ).stdout
            rec = json.loads(read_out)
            assert rec["id"] == uid and rec["kind"] == kind, rec

            listed_out = exec_client(
                client_name,
                ["/usr/local/bin/memlib-example", endpoint, SCOUT, "list-kind", kind],
                env=scout_env,
            ).stdout
            listed = json.loads(listed_out)
            assert [m["id"] for m in listed["memories"]] == [uid], (kind, listed)

        # Edit, pin, and prime via memlib
        fact_id = ids_by_kind["fact"]
        edited = json.loads(
            exec_client(
                client_name,
                [
                    "/usr/local/bin/memlib-example",
                    endpoint,
                    SCOUT,
                    "edit",
                    fact_id,
                    "Docker NAS fact memory edited in UTC",
                ],
                env=scout_env,
            ).stdout
        )
        assert edited["content"] == "Docker NAS fact memory edited in UTC"

        pinned = json.loads(
            exec_client(
                client_name,
                ["/usr/local/bin/memlib-example", endpoint, SCOUT, "pin", fact_id],
                env=scout_env,
            ).stdout
        )
        assert pinned["pinned"] is True

        primed = json.loads(
            exec_client(
                client_name,
                ["/usr/local/bin/memlib-example", endpoint, SCOUT, "prime", "orchard memory"],
                env=scout_env,
            ).stdout
        )
        assert [m["id"] for m in primed["standing"]["items"]] == [fact_id], primed
        assert len(primed["cued"]["items"]) >= 1, primed

        # Also exercise rotating 0600 credentials file bound to `"endpoint": "tcp://<nas-ip>:8787"`
        creds_json = json.dumps(
            {
                "version": 1,
                "endpoint": endpoint,
                "tokens": [{"agent": SCOUT, "token": SCOUT_TOKEN}],
            }
        )
        exec_client(
            client_name,
            [
                "/bin/sh",
                "-c",
                "umask 077 && cat > /home/memclient/creds.json && chmod 0600 /home/memclient/creds.json",
            ],
            input_text=creds_json,
        )

        cred_read = json.loads(
            exec_client(
                client_name,
                ["/usr/local/bin/memlib-example", endpoint, SCOUT, "read", fact_id],
                env={"BOTD_MEM_SOCKET_CREDENTIALS": "/home/memclient/creds.json"},
            ).stdout
        )
        assert cred_read["id"] == fact_id

        # Exercise `memd mcp --endpoint` from Container 2 using 0600 credentials file + forget disposable record
        mcp_replies = mcp_batch(
            client_name,
            endpoint,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_remember",
                        "arguments": {"kind": "episode", "content": "Disposable MCP container note"},
                    },
                },
            ],
            env={"BOTD_MEM_SOCKET_CREDENTIALS": "/home/memclient/creds.json"},
        )
        assert mcp_replies[0]["result"]["isError"] is False
        disp_id = json.loads(mcp_replies[0]["result"]["content"][0]["text"])["id"]

        mcp_del = mcp_batch(
            client_name,
            endpoint,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "memory_forget", "arguments": {"id": disp_id}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {"name": "memory_prime", "arguments": {"text": "orchard"}},
                },
            ],
            env={"MEMD_MCP_TOKEN": SCOUT_TOKEN},
        )
        assert mcp_del[0]["result"]["isError"] is False
        assert json.loads(mcp_del[0]["result"]["content"][0]["text"]) == {"forgotten": True}
        assert mcp_del[1]["result"]["isError"] is False

        # Scenario 3: Auth enforcement (missing token 403, wrong token 403, live revocation 403, cross-mind 403/404)
        print("==> [5/7] Verifying Scenario 3 (missing/wrong/revoked token 403 and cross-mind 403/404)")
        missing_http_py = (
            "import http.client, json, sys\n"
            "c = http.client.HTTPConnection(sys.argv[1], 8787, timeout=3)\n"
            "c.request('GET', '/v1/memories', headers={'Memory-Agent': 'scout', 'Connection': 'close'})\n"
            "r = c.getresponse()\n"
            "b = json.loads(r.read())\n"
            "assert r.status == 403 and b['error']['code'] == 'forbidden', (r.status, b)\n"
        )
        exec_client(client_name, ["python3", "-c", missing_http_py, nas_ip])

        no_tok_sdk = exec_client(
            client_name,
            ["/usr/local/bin/memlib-example", endpoint, SCOUT, "read", fact_id],
            check=False,
        )
        assert no_tok_sdk.returncode != 0, no_tok_sdk

        st_wrong, body_wrong = parse_exchange_output(
            exec_client(
                client_name,
                ["/usr/local/bin/memlib-example", endpoint, SCOUT, "exchange", "GET", "/v1/memories", ""],
                env={"MEMLIB_TEST_TOKEN": WRONG_TOKEN},
            ).stdout
        )
        assert st_wrong == 403 and body_wrong and body_wrong["error"]["code"] == "forbidden", (st_wrong, body_wrong)

        for bad_mind in ("pip", "person"):
            st_cm, body_cm = parse_exchange_output(
                exec_client(
                    client_name,
                    [
                        "/usr/local/bin/memlib-example",
                        endpoint,
                        SCOUT,
                        "exchange",
                        "GET",
                        f"/v1/memories?mind={bad_mind}",
                        "",
                    ],
                    env=scout_env,
                ).stdout
            )
            assert st_cm == 403 and body_cm and body_cm["error"]["code"] == "forbidden", (bad_mind, st_cm, body_cm)

        st_pip_404, body_pip_404 = parse_exchange_output(
            exec_client(
                client_name,
                [
                    "/usr/local/bin/memlib-example",
                    endpoint,
                    PIP,
                    "exchange",
                    "GET",
                    f"/v1/memories/{fact_id}",
                    "",
                ],
                env={"MEMLIB_TEST_TOKEN": PIP_TOKEN},
            ).stdout
        )
        assert st_pip_404 == 404 and body_pip_404 and body_pip_404["error"]["code"] == "not_found", (
            st_pip_404,
            body_pip_404,
        )

        # Live token revocation in `memd-nas` access.json
        write_nas_policy(nas_name, make_policy_json([(PIP, ALL_CALLS, PIP_TOKEN)]))
        st_rev, body_rev = parse_exchange_output(
            exec_client(
                client_name,
                [
                    "/usr/local/bin/memlib-example",
                    endpoint,
                    SCOUT,
                    "exchange",
                    "DELETE",
                    f"/v1/memories/{fact_id}",
                    "",
                ],
                env=scout_env,
            ).stdout
        )
        assert st_rev == 403 and body_rev and body_rev["error"]["code"] == "forbidden", (st_rev, body_rev)

        rev_mcp = mcp_batch(
            client_name,
            endpoint,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 20,
                    "method": "tools/call",
                    "params": {"name": "memory_read", "arguments": {"id": fact_id}},
                }
            ],
            env={"MEMD_MCP_TOKEN": SCOUT_TOKEN},
        )
        assert rev_mcp[0]["result"]["isError"] is True
        assert json.loads(rev_mcp[0]["result"]["content"][0]["text"])["error"]["code"] == "forbidden"

        # Restore grant
        write_nas_policy(nas_name, initial_policy)

        primings_before = exec_client(
            nas_name,
            ["/bin/sh", "-c", "cat /var/lib/memd/.local/state/botd-mem/primings.jsonl"],
        ).stdout.splitlines()
        assert len(primings_before) >= 2, primings_before

        # Scenario 4: Container restart durability against persistent volume
        print("==> [6/7] Verifying Scenario 4 (container restart durability on persistent volume)")
        run_cmd(["docker", "stop", nas_name])
        run_cmd(["docker", "rm", nas_name])

        run_cmd(
            [
                "docker",
                "run",
                "-d",
                "--name",
                nas_name,
                "--network",
                network,
                "-v",
                f"{volume}:/var/lib/memd",
                memd_image,
                "serve",
                "--listen",
                "0.0.0.0:8787",
            ]
        )
        nas_ip_after = container_ip(nas_name, network)
        endpoint_after = f"tcp://{nas_ip_after}:8787"
        wait_for_nas(client_name, nas_name, nas_ip_after, 8787)

        for kind, uid in ids_by_kind.items():
            rec_after = json.loads(
                exec_client(
                    client_name,
                    ["/usr/local/bin/memlib-example", endpoint_after, SCOUT, "read", uid],
                    env=scout_env,
                ).stdout
            )
            assert rec_after["id"] == uid and rec_after["kind"] == kind, rec_after
            if kind == "fact":
                assert rec_after["content"] == "Docker NAS fact memory edited in UTC"
                assert rec_after["pinned"] is True

        mcp_after = mcp_batch(
            client_name,
            endpoint_after,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 30,
                    "method": "tools/call",
                    "params": {"name": "memory_recall", "arguments": {"limit": 50}},
                }
            ],
            env={"MEMD_MCP_TOKEN": SCOUT_TOKEN},
        )
        assert mcp_after[0]["result"]["isError"] is False
        recalled_ids = {m["id"] for m in json.loads(mcp_after[0]["result"]["content"][0]["text"])["memories"]}
        assert recalled_ids == set(ids_by_kind.values()), (recalled_ids, ids_by_kind)

        primings_after = exec_client(
            nas_name,
            ["/bin/sh", "-c", "cat /var/lib/memd/.local/state/botd-mem/primings.jsonl"],
        ).stdout.splitlines()
        assert primings_after == primings_before, (len(primings_after), len(primings_before))

        # Scenario 5: Fail-closed on unreachable/closed port & truncated frames
        print("==> [7/7] Verifying Scenario 5 (fail-closed on closed port and truncated frames)")
        closed_ep = f"tcp://{nas_ip_after}:8788"
        closed_sdk = exec_client(
            client_name,
            ["/usr/local/bin/memlib-example", closed_ep, SCOUT, "capabilities"],
            check=False,
        )
        assert closed_sdk.returncode != 0, closed_sdk

        closed_mcp = mcp_batch(
            client_name,
            closed_ep,
            [
                {"jsonrpc": "2.0", "id": 40, "method": "resources/read", "params": {"uri": "memd://capabilities"}},
                {
                    "jsonrpc": "2.0",
                    "id": 41,
                    "method": "tools/call",
                    "params": {"name": "memory_read", "arguments": {"id": fact_id}},
                },
            ],
            env={"MEMD_MCP_TOKEN": SCOUT_TOKEN},
        )
        assert closed_mcp[0]["error"]["code"] == -32000, closed_mcp[0]
        assert closed_mcp[1]["result"]["isError"] is True

        # Truncated HTTP request sent to memd-nas -> 400 bad_request, store untouched
        trunc_req_py = (
            "import os, socket, sys\n"
            "host = sys.argv[1]\n"
            "tok = os.environ['MEMLIB_TEST_TOKEN']\n"
            "body = b'{\"kind\":\"fact\",\"content\":\"truncated docker write\"}'\n"
            "s = socket.create_connection((host, 8787), timeout=5)\n"
            "s.sendall(\n"
            "    b'POST /v1/memories HTTP/1.1\\r\\n'\n"
            "    + f'Host: {host}:8787\\r\\nMemory-Agent: scout\\r\\nAuthorization: Bearer {tok}\\r\\n'.encode()\n"
            "    + b'Content-Type: application/json\\r\\n'\n"
            "    + f'Content-Length: {len(body)}\\r\\n\\r\\n'.encode()\n"
            "    + body[:18]\n"
            ")\n"
            "s.shutdown(socket.SHUT_WR)\n"
            "resp = s.recv(4096)\n"
            "s.close()\n"
            "assert resp.startswith(b'HTTP/1.1 400 '), resp\n"
        )
        exec_client(client_name, ["python3", "-c", trunc_req_py, nas_ip_after], env=scout_env)

        # Truncated HTTP response sent to both memlib-example and memd mcp -> both fail closed
        trunc_resp_py = (
            "import json, socket, subprocess, threading\n"
            "def serve_once(port):\n"
            "    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
            "    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
            "    srv.bind(('127.0.0.1', port))\n"
            "    srv.listen(1)\n"
            "    def run():\n"
            "        conn, _ = srv.accept()\n"
            "        conn.recv(4096)\n"
            "        conn.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: 50\\r\\n\\r\\n{\"protocol\":\"0.1\"')\n"
            "        conn.close()\n"
            "        srv.close()\n"
            "    t = threading.Thread(target=run, daemon=True)\n"
            "    t.start()\n"
            "    return t\n"
            "t1 = serve_once(18787)\n"
            "r1 = subprocess.run(['/usr/local/bin/memlib-example', 'tcp://127.0.0.1:18787', 'scout', 'capabilities'], capture_output=True)\n"
            "t1.join(timeout=2)\n"
            "assert r1.returncode != 0, r1\n"
            "t2 = serve_once(18788)\n"
            "r2 = subprocess.run(\n"
            "    ['/usr/local/bin/memd', 'mcp', '--endpoint', 'tcp://127.0.0.1:18788'],\n"
            "    input='{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"memory_capabilities\"}}\\n',\n"
            "    text=True,\n"
            "    capture_output=True,\n"
            ")\n"
            "t2.join(timeout=2)\n"
            "msg = json.loads(r2.stdout.strip())\n"
            "assert msg['result']['isError'] is True, msg\n"
        )
        exec_client(client_name, ["python3", "-c", trunc_resp_py])

        print("all 6 multi-container NAS TCP scenarios passed")
    finally:
        print("==> Cleaning up Docker containers, bridge network, and temporary volume")
        for cname in (client_name, nas_name):
            run_cmd(["docker", "rm", "-f", cname], check=False)
        run_cmd(["docker", "network", "rm", network], check=False)
        run_cmd(["docker", "volume", "rm", "-f", volume], check=False)
        if not args.keep_images:
            for img in (client_image, memd_image):
                run_cmd(["docker", "rmi", "-f", img], check=False)

        rem_c = run_cmd(["docker", "ps", "-a", "--filter", f"name={tag}", "--format", "{{.Names}}"], check=False)
        rem_n = run_cmd(["docker", "network", "ls", "--filter", f"name={tag}", "--format", "{{.Name}}"], check=False)
        rem_v = run_cmd(["docker", "volume", "ls", "--filter", f"name={tag}", "--format", "{{.Name}}"], check=False)
        assert not rem_c.stdout.strip(), f"leaked containers: {rem_c.stdout}"
        assert not rem_n.stdout.strip(), f"leaked networks: {rem_n.stdout}"
        assert not rem_v.stdout.strip(), f"leaked volumes: {rem_v.stdout}"
        if not args.keep_images:
            for img in (client_image, memd_image):
                rem_i = run_cmd(["docker", "images", "-q", img], check=False)
                assert not rem_i.stdout.strip(), f"leaked image: {img}"


if __name__ == "__main__":
    main()
