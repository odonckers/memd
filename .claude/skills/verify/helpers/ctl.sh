#!/usr/bin/env bash
# Verification driver helper for memd (launch, doctor, info, drive, mcp, policy, paths, evidence, cleanup).
set -euo pipefail

script_dir=$(cd "$(dirname "$0")" && pwd)
repo_root=$(cd "$script_dir/../../../.." && pwd)
artifacts_root="$repo_root/.verify-artifacts"

if ! command -v blood >/dev/null 2>&1 && [[ -x "$HOME/.local/bin/blood" ]]; then
  export PATH="$HOME/.local/bin:$PATH"
fi

tmp_base="/tmp"
if [[ $(uname -s) == "Darwin" && -d /private/tmp ]]; then
  tmp_base="/private/tmp"
fi
runs_dir="$tmp_base/memd-verify-runs"

usage() {
  cat <<'EOF' >&2
Usage: ctl.sh <command> [options]

Commands:
  launch [--run-id <id>] [--no-seed]
  doctor [--run-id <id>] [--allow-empty]
  info [--run-id <id>]
  drive [--run-id <id>] [--agent <name>] [--token <hex>] [--omit-token] <METHOD> <PATH> [JSON_BODY]
  mcp [--run-id <id>] [--agent <name>] [--use-test-token] [JSON_RPC_LINE ...]
  policy [--run-id <id>] [--agent <name>] <comma-separated-calls|none>
  paths [--run-id <id>] [KEY=VAL ...]
  evidence [--run-id <id>] <label>
  cleanup [--run-id <id>]
EOF
  exit 2
}

validate_run_id() {
  local id="$1"
  if [[ -z "$id" || ! "$id" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "ctl.sh: invalid run-id '$id' (expected [A-Za-z0-9._-]+)" >&2
    exit 2
  fi
}

ensure_runs_dir() {
  mkdir -p "$runs_dir"
  chmod 700 "$runs_dir"
}

resolve_run_id() {
  local explicit="${1:-}"
  if [[ -n "$explicit" ]]; then
    validate_run_id "$explicit"
    printf '%s\n' "$explicit"
    return
  fi
  if [[ -f "$runs_dir/current-run" ]]; then
    local cur
    cur=$(cat "$runs_dir/current-run")
    validate_run_id "$cur"
    printf '%s\n' "$cur"
    return
  fi
  echo "ctl.sh: no active run found; run 'ctl.sh launch --run-id <id>' or pass --run-id" >&2
  exit 1
}

read_env_field() {
  local env_file="$1"
  local key="$2"
  python3 - "$env_file" "$key" <<'PY'
import sys
path, key = sys.argv[1], sys.argv[2]
with open(path, "r", encoding="utf-8") as f:
    for line in f:
        line = line.rstrip("\n")
        if "=" in line:
            k, v = line.split("=", 1)
            if k == key:
                print(v)
                sys.exit(0)
sys.exit(f"missing field {key} in {path}")
PY
}

state_file_for_run() {
  local run_id="$1"
  local env_file="$runs_dir/$run_id.env"
  if [[ ! -f "$env_file" ]]; then
    echo "ctl.sh: no active tracking metadata for run '$run_id' ($env_file)" >&2
    exit 1
  fi
  local scratch
  scratch=$(read_env_field "$env_file" SCRATCH_DIR)
  local state_file="$scratch/state.json"
  if [[ ! -f "$state_file" ]]; then
    echo "ctl.sh: missing scratch state file $state_file" >&2
    exit 1
  fi
  printf '%s\n' "$state_file"
}

read_state() {
  local run_id="$1"
  local field="$2"
  local state_file
  state_file=$(state_file_for_run "$run_id")
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$state_file" "$field"
}

verify_pid_matches_binary() {
  local pid="$1"
  local binary="$2"
  if [[ -z "$pid" || ! "$pid" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  kill -0 "$pid" 2>/dev/null || return 1
  local args
  args=$(ps -p "$pid" -o args= 2>/dev/null || true)
  [[ -n "$args" && "$args" == *"$binary"* ]]
}

record_action() {
  local run_id="$1"
  local action="$2"
  local cmd_str="$3"
  local exit_code="$4"
  local out_file="$5"
  local err_file="$6"
  local token="${7:-}"
  local run_dir="$artifacts_root/$run_id"
  mkdir -p "$run_dir"
  python3 - "$run_dir/actions.jsonl" "$action" "$cmd_str" "$exit_code" "$out_file" "$err_file" "$token" <<'PY'
import datetime, json, pathlib, sys
log_path, action, cmd_str, code_s, out_p, err_p, token = sys.argv[1:]
def scrub(text):
    if token:
        text = text.replace(token, "<redacted>")
    return text
stdout = scrub(pathlib.Path(out_p).read_text(encoding="utf-8", errors="replace")) if out_p and pathlib.Path(out_p).is_file() else ""
stderr = scrub(pathlib.Path(err_p).read_text(encoding="utf-8", errors="replace")) if err_p and pathlib.Path(err_p).is_file() else ""
entry = {
    "ts": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
    "action": action,
    "command": scrub(cmd_str),
    "exit_code": int(code_s),
    "stdout": stdout,
    "stderr": stderr,
}
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
PY
}

cmd_launch() {
  local run_id=""
  local seed=1
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      --no-seed) seed=0; shift ;;
      *) usage ;;
    esac
  done
  if [[ -z "$run_id" ]]; then
    run_id="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  fi
  validate_run_id "$run_id"
  ensure_runs_dir

  local env_file="$runs_dir/$run_id.env"
  if [[ -f "$env_file" ]]; then
    local existing_pid existing_bin
    existing_pid=$(read_env_field "$env_file" PID 2>/dev/null || true)
    existing_bin=$(read_env_field "$env_file" BINARY 2>/dev/null || true)
    if verify_pid_matches_binary "$existing_pid" "$existing_bin"; then
      echo "ctl.sh: run-id '$run_id' is already active (pid=$existing_pid); clean it up or choose a new --run-id" >&2
      exit 1
    fi
    echo "ctl.sh: run-id '$run_id' already has tracking file $env_file; run 'ctl.sh cleanup --run-id $run_id' first" >&2
    exit 1
  fi

  local run_dir="$artifacts_root/$run_id"
  mkdir -p "$run_dir"
  local scratch
  scratch=$(mktemp -d "$tmp_base/memd-v.XXXXXX")
  chmod 700 "$scratch"

  local pid=""
  local bin="$scratch/memd"
  local launch_ok=0

  cleanup_failed_launch() {
    if [[ "$launch_ok" -eq 1 ]]; then
      return
    fi
    if [[ -n "$pid" ]] && verify_pid_matches_binary "$pid" "$bin"; then
      kill -TERM "$pid" 2>/dev/null || true
      for _ in $(seq 1 30); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.05
      done
      if kill -0 "$pid" 2>/dev/null; then
        kill -KILL "$pid" 2>/dev/null || true
      fi
    fi
    if [[ -n "$scratch" && -d "$scratch" ]]; then
      rm -rf -- "$scratch"
    fi
    rm -f -- "$env_file"
  }
  trap cleanup_failed_launch EXIT

  (cd "$repo_root" && blood build memd.main -o "$bin") >/dev/null

  local agent="scout"
  local token
  token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  local sock="$scratch/botd-mem/memory.sock"
  local policy_file="$scratch/access.json"
  local creds_file="$scratch/credentials.json"
  local state_file="$scratch/state.json"
  local log_file="$run_dir/daemon.stderr.log"

  python3 - "$policy_file" "$creds_file" "$sock" "$agent" "$token" <<'PY'
import hashlib, json, os, sys, time
policy_path, creds_path, sock, agent, token = sys.argv[1:]
calls = ["remember", "read", "edit", "pin", "forget", "list", "prime_with_person", "export", "import"]
digest = hashlib.sha256(token.encode()).hexdigest()
expires = int(time.time() * 1000) + 3600_000
with open(policy_path, "w") as f:
    json.dump({"version": 1, "grants": [{"agent": agent, "calls": calls, "token_sha256": digest, "expires": expires}]}, f)
os.chmod(policy_path, 0o600)
with open(creds_path, "w") as f:
    json.dump({"version": 1, "socket": sock, "tokens": [{"agent": agent, "token": token}]}, f)
os.chmod(creds_path, 0o600)
PY

  (
    umask 077
    exec env -i \
      HOME="$scratch" \
      MEMD_TEST_HOME="$scratch" \
      XDG_RUNTIME_DIR="$scratch" \
      BOTD_MEM_ACCESS_FILE="$policy_file" \
      "$bin" serve
  ) >/dev/null 2>"$log_file" &
  pid=$!

  python3 - "$pid" "$sock" <<'PY'
import http.client, json, os, socket, sys, time
pid = int(sys.argv[1])
sock_path = sys.argv[2]
for _ in range(250):
    try:
        os.kill(pid, 0)
    except OSError:
        sys.exit("daemon exited before socket became ready")
    try:
        conn = http.client.HTTPConnection("localhost", timeout=2)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(2)
        conn.sock.connect(sock_path)
        conn.request("GET", "/v1/capabilities", headers={"Connection": "close"})
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        if resp.status == 200 and body.get("server", {}).get("name") == "memd":
            sys.exit(0)
    except OSError:
        time.sleep(0.02)
sys.exit("timed out waiting for memd socket")
PY

  python3 - "$state_file" "$run_id" "$pid" "$scratch" "$bin" "$sock" "$policy_file" "$creds_file" "$agent" "$token" "$log_file" "$seed" <<'PY'
import json, os, sys
out, run_id, pid, scratch, bin_path, sock, policy_file, creds_file, agent, token, log_file, seed = sys.argv[1:]
with open(out, "w") as f:
    json.dump({
        "run_id": run_id,
        "pid": int(pid),
        "scratch": scratch,
        "bin": bin_path,
        "socket": sock,
        "policy": policy_file,
        "credentials": creds_file,
        "agent": agent,
        "token": token,
        "log": log_file,
        "seeded": seed == "1",
    }, f, indent=2)
os.chmod(out, 0o600)
PY

  # Write redacted tracking metadata ONLY (zero tokens) under $runs_dir.
  (
    umask 077
    cat > "$env_file" <<EOF
RUN_ID=$run_id
SCRATCH_DIR=$scratch
PID=$pid
BINARY=$bin
SOCKET=$sock
SEEDED=$seed
STATUS=active
EOF
  )
  chmod 600 "$env_file"

  if [[ "$seed" -eq 1 ]]; then
    local seed_out
    for content in "Orchard gate opens at dawn." "Store every timestamp in UTC RFC3339."; do
      seed_out=$(cmd_drive --run-id "$run_id" POST /v1/memories "{\"kind\":\"fact\",\"content\":\"$content\"}")
      python3 - "$seed_out" <<'PY'
import json, sys
resp = json.loads(sys.argv[1])
if resp.get("status") != 201 or not isinstance(resp.get("body", {}).get("id"), str):
    sys.exit(f"seed write failed: {resp}")
PY
    done
  fi

  (
    umask 077
    printf '%s\n' "$run_id" > "$runs_dir/current-run"
  )
  chmod 600 "$runs_dir/current-run"

  launch_ok=1
  trap - EXIT
  printf 'run_id=%s\npid=%s\nscratch=%s\nsocket=%s\nartifacts=%s\n' "$run_id" "$pid" "$scratch" "$sock" "$run_dir"
}

cmd_info() {
  local run_id=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      *) usage ;;
    esac
  done
  run_id=$(resolve_run_id "$run_id")
  local env_file="$runs_dir/$run_id.env"
  if [[ ! -f "$env_file" ]]; then
    echo "ctl.sh: no active run '$run_id'" >&2
    exit 1
  fi
  cat "$env_file"
  printf 'ARTIFACTS_DIR=%s\n' "$artifacts_root/$run_id"
}

cmd_doctor() {
  local run_id=""
  local allow_empty=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      --allow-empty) allow_empty=1; shift ;;
      *) usage ;;
    esac
  done
  run_id=$(resolve_run_id "$run_id")
  local env_file="$runs_dir/$run_id.env"
  if [[ ! -f "$env_file" ]]; then
    echo "ctl.sh: no active run '$run_id'" >&2
    exit 1
  fi
  local pid bin state_file
  pid=$(read_env_field "$env_file" PID)
  bin=$(read_env_field "$env_file" BINARY)
  if ! verify_pid_matches_binary "$pid" "$bin"; then
    echo "ctl.sh: doctor failed: pid $pid is not running $bin" >&2
    exit 1
  fi
  state_file=$(state_file_for_run "$run_id")
  python3 - "$state_file" "$allow_empty" <<'PY'
import http.client, json, os, socket, stat, sys
state = json.load(open(sys.argv[1]))
allow_empty = sys.argv[2] == "1"
pid = state["pid"]
os.kill(pid, 0)
for key, want_mode in (("socket", 0o600), ("policy", 0o600), ("credentials", 0o600)):
    st = os.lstat(state[key])
    mode = stat.S_IMODE(st.st_mode)
    assert mode == want_mode, f"{key} mode is {oct(mode)}, want {oct(want_mode)}"
assert stat.S_ISSOCK(os.lstat(state["socket"]).st_mode), "socket is not AF_UNIX"

def req(path, auth=False):
    conn = http.client.HTTPConnection("localhost", timeout=3)
    conn.sock = socket.socket(socket.AF_UNIX)
    conn.sock.settimeout(3)
    conn.sock.connect(state["socket"])
    headers = {"Connection": "close"}
    if auth:
        headers["Memory-Agent"] = state["agent"]
        headers["Authorization"] = "Bearer " + state["token"]
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, json.loads(raw) if raw else None

st1, caps = req("/v1/capabilities")
assert st1 == 200 and caps["server"]["name"] == "memd", (st1, caps)
st2, mems = req("/v1/memories", auth=True)
assert st2 == 200 and isinstance(mems.get("memories"), list), (st2, mems)
count = len(mems["memories"])
if state.get("seeded") and not allow_empty:
    assert count >= 2, f"expected >= 2 seeded memories, got {count}"
print(json.dumps({
    "status": "healthy",
    "run_id": state["run_id"],
    "pid": pid,
    "socket": state["socket"],
    "server": caps["server"],
    "seeded": bool(state.get("seeded")),
    "memory_count": count,
}))
PY
}

cmd_drive() {
  local run_id=""
  local agent=""
  local token=""
  local omit_token=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      --agent) agent="$2"; shift 2 ;;
      --token) token="$2"; shift 2 ;;
      --omit-token) omit_token=1; shift ;;
      --) shift; break ;;
      -*) usage ;;
      *) break ;;
    esac
  done
  if [[ $# -lt 2 || $# -gt 3 ]]; then
    usage
  fi
  local method="$1"
  local path="$2"
  local body="${3:-}"
  run_id=$(resolve_run_id "$run_id")
  local state_file active_token
  state_file=$(state_file_for_run "$run_id")
  active_token=$(read_state "$run_id" token)
  local scratch
  scratch=$(read_state "$run_id" scratch)
  local out_tmp="$scratch/.last-drive.out"
  local err_tmp="$scratch/.last-drive.err"
  local rc=0

  python3 - "$state_file" "$method" "$path" "$body" "$agent" "$token" "$omit_token" >"$out_tmp" 2>"$err_tmp" <<'PY' || rc=$?
import http.client, json, socket, sys
state_file, method, path, body, agent_arg, token_arg, omit_flag = sys.argv[1:]
state = json.load(open(state_file))
agent = agent_arg or state["agent"]
token = "" if omit_flag == "1" else (token_arg or state["token"])

conn = http.client.HTTPConnection("localhost", timeout=5)
conn.sock = socket.socket(socket.AF_UNIX)
conn.sock.settimeout(5)
conn.sock.connect(state["socket"])
payload = body.encode()
if path == "/v1/capabilities":
    headers = {"Connection": "close"}
else:
    headers = {
        "Memory-Agent": agent,
        "Content-Type": "application/json",
        "Content-Length": str(len(payload)),
        "Connection": "close",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
conn.request(method, path, headers=headers)
if payload:
    conn.send(payload)
resp = conn.getresponse()
raw = resp.read()
conn.close()
out = {"status": resp.status, "body": json.loads(raw) if raw else None}
print(json.dumps(out, ensure_ascii=False))
PY

  local cmd_desc="drive $method $path"
  if [[ -n "$agent" ]]; then cmd_desc="$cmd_desc --agent $agent"; fi
  if [[ "$omit_token" -eq 1 ]]; then cmd_desc="$cmd_desc --omit-token"; fi
  if [[ -n "$token" ]]; then cmd_desc="$cmd_desc --token <redacted>"; fi
  record_action "$run_id" "drive" "$cmd_desc" "$rc" "$out_tmp" "$err_tmp" "$active_token"
  cat "$out_tmp"
  if [[ -s "$err_tmp" ]]; then cat "$err_tmp" >&2; fi
  rm -f -- "$out_tmp" "$err_tmp"
  return "$rc"
}

cmd_mcp() {
  local run_id=""
  local agent=""
  local use_test_token=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      --agent) agent="$2"; shift 2 ;;
      --use-test-token) use_test_token=1; shift ;;
      --) shift; break ;;
      -*) usage ;;
      *) break ;;
    esac
  done
  run_id=$(resolve_run_id "$run_id")
  local bin sock scratch creds token default_agent
  bin=$(read_state "$run_id" bin)
  sock=$(read_state "$run_id" socket)
  scratch=$(read_state "$run_id" scratch)
  creds=$(read_state "$run_id" credentials)
  token=$(read_state "$run_id" token)
  default_agent=$(read_state "$run_id" agent)
  agent="${agent:-$default_agent}"

  local env_args=("HOME=$scratch")
  if [[ "$use_test_token" -eq 1 ]]; then
    env_args+=("MEMD_TEST_TOKEN=$token")
  else
    env_args+=("BOTD_MEM_SOCKET_CREDENTIALS=$creds")
  fi

  local out_tmp="$scratch/.last-mcp.out"
  local err_tmp="$scratch/.last-mcp.err"
  local rc=0
  if [[ $# -gt 0 ]]; then
    printf '%s\n' "$@" | env -i "${env_args[@]}" "$bin" mcp --socket "$sock" --agent "$agent" >"$out_tmp" 2>"$err_tmp" || rc=$?
  else
    env -i "${env_args[@]}" "$bin" mcp --socket "$sock" --agent "$agent" >"$out_tmp" 2>"$err_tmp" || rc=$?
  fi
  record_action "$run_id" "mcp" "mcp --agent $agent ($# lines)" "$rc" "$out_tmp" "$err_tmp" "$token"
  cat "$out_tmp"
  if [[ -s "$err_tmp" ]]; then cat "$err_tmp" >&2; fi
  rm -f -- "$out_tmp" "$err_tmp"
  return "$rc"
}

cmd_policy() {
  local run_id=""
  local agent=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      --agent) agent="$2"; shift 2 ;;
      -*) usage ;;
      *) break ;;
    esac
  done
  if [[ $# -ne 1 ]]; then
    usage
  fi
  local calls_csv="$1"
  run_id=$(resolve_run_id "$run_id")
  local state_file active_token scratch
  state_file=$(state_file_for_run "$run_id")
  active_token=$(read_state "$run_id" token)
  scratch=$(read_state "$run_id" scratch)
  local out_tmp="$scratch/.last-policy.out"
  local err_tmp="$scratch/.last-policy.err"
  local rc=0

  python3 - "$state_file" "$agent" "$calls_csv" >"$out_tmp" 2>"$err_tmp" <<'PY' || rc=$?
import hashlib, json, os, sys, tempfile, time
state_file, agent_arg, calls_csv = sys.argv[1:]
state = json.load(open(state_file))
agent = agent_arg or state["agent"]
policy_path = state["policy"]
if calls_csv == "none" or not calls_csv.strip():
    grants = []
else:
    calls = [c.strip() for c in calls_csv.split(",") if c.strip()]
    grants = [{
        "agent": agent,
        "calls": calls,
        "token_sha256": hashlib.sha256(state["token"].encode()).hexdigest(),
        "expires": int(time.time() * 1000) + 3600_000,
    }]
with tempfile.NamedTemporaryFile("w", dir=os.path.dirname(policy_path), delete=False) as out:
    json.dump({"version": 1, "grants": grants}, out)
os.chmod(out.name, 0o600)
os.replace(out.name, policy_path)
print(json.dumps({"policy": policy_path, "grants": len(grants)}))
PY

  record_action "$run_id" "policy" "policy $calls_csv" "$rc" "$out_tmp" "$err_tmp" "$active_token"
  cat "$out_tmp"
  if [[ -s "$err_tmp" ]]; then cat "$err_tmp" >&2; fi
  rm -f -- "$out_tmp" "$err_tmp"
  return "$rc"
}

cmd_paths() {
  local run_id=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      -*) usage ;;
      *) break ;;
    esac
  done
  run_id=$(resolve_run_id "$run_id")
  local bin scratch active_token
  bin=$(read_state "$run_id" bin)
  scratch=$(read_state "$run_id" scratch)
  active_token=$(read_state "$run_id" token)
  local out_tmp="$scratch/.last-paths.out"
  local err_tmp="$scratch/.last-paths.err"
  local rc=0
  env -i "$@" "$bin" paths >"$out_tmp" 2>"$err_tmp" || rc=$?
  record_action "$run_id" "paths" "paths $*" "$rc" "$out_tmp" "$err_tmp" "$active_token"
  cat "$out_tmp"
  if [[ -s "$err_tmp" ]]; then cat "$err_tmp" >&2; fi
  rm -f -- "$out_tmp" "$err_tmp"
  return "$rc"
}

cmd_evidence() {
  local run_id=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      -*) usage ;;
      *) break ;;
    esac
  done
  if [[ $# -ne 1 ]]; then
    usage
  fi
  local label="$1"
  validate_run_id "$label"
  run_id=$(resolve_run_id "$run_id")
  local run_dir="$artifacts_root/$run_id"
  local out_dir="$run_dir/evidence-$label"
  mkdir -p "$out_dir"
  local state_file
  state_file=$(state_file_for_run "$run_id")

  python3 - "$state_file" "$out_dir" "$run_dir" <<'PY'
import base64, hashlib, http.client, json, os, pathlib, shutil, socket, stat, sys
from urllib.parse import quote

state = json.load(open(sys.argv[1]))
out_dir = pathlib.Path(sys.argv[2])
run_dir = pathlib.Path(sys.argv[3])
scratch = pathlib.Path(state["scratch"])

def http_get(path, auth=False):
    conn = http.client.HTTPConnection("localhost", timeout=5)
    conn.sock = socket.socket(socket.AF_UNIX)
    conn.sock.settimeout(5)
    conn.sock.connect(state["socket"])
    headers = {"Connection": "close"}
    if auth:
        headers["Memory-Agent"] = state["agent"]
        headers["Authorization"] = "Bearer " + state["token"]
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, json.loads(raw) if raw else None

cap_status, cap_body = http_get("/v1/capabilities", auth=False)
(out_dir / "capabilities.json").write_text(
    json.dumps({"status": cap_status, "body": cap_body}, indent=2, ensure_ascii=False) + "\n",
    encoding="utf-8",
)

# Paginate through ALL pages until next is null.
all_memories = []
cursor = None
pages = 0
last_status = 0
last_body = None
while True:
    url = "/v1/memories?limit=500" if cursor is None else f"/v1/memories?limit=500&cursor={quote(str(cursor))}"
    st, body = http_get(url, auth=True)
    last_status = st
    last_body = body
    pages += 1
    if st != 200 or not isinstance(body, dict) or not isinstance(body.get("memories"), list):
        break
    all_memories.extend(body["memories"])
    cursor = body.get("next")
    if cursor is None:
        break

mem_payload = {
    "status": last_status,
    "pages": pages,
    "body": {"memories": all_memories, "next": None} if last_status == 200 else last_body,
}
(out_dir / "memories.json").write_text(
    json.dumps(mem_payload, indent=2, ensure_ascii=False) + "\n",
    encoding="utf-8",
)

# Capture exact raw bytes, SHA-256 digests, and strict UTF-8 decoding (no lossy replacement).
minds = scratch / ".local/share/botd-mem/minds"
files = []
if minds.is_dir():
    for p in sorted(minds.rglob("*")):
        rel = str(p.relative_to(minds))
        st = p.lstat()
        entry = {
            "path": rel,
            "mode": oct(stat.S_IMODE(st.st_mode)),
            "is_file": stat.S_ISREG(st.st_mode),
            "is_dir": stat.S_ISDIR(st.st_mode),
            "is_symlink": stat.S_ISLNK(st.st_mode),
        }
        if stat.S_ISREG(st.st_mode):
            raw = p.read_bytes()
            entry["size_bytes"] = len(raw)
            entry["sha256"] = hashlib.sha256(raw).hexdigest()
            entry["base64"] = base64.b64encode(raw).decode("ascii")
            try:
                entry["content"] = raw.decode("utf-8")
                entry["valid_utf8"] = True
            except UnicodeDecodeError:
                entry["valid_utf8"] = False
        files.append(entry)
(out_dir / "disk-minds.json").write_text(
    json.dumps(files, indent=2, ensure_ascii=False) + "\n",
    encoding="utf-8",
)

log_src = scratch / ".local/state/botd-mem/primings.jsonl"
if log_src.is_file():
    shutil.copy2(log_src, out_dir / "primings.jsonl")

daemon_log = pathlib.Path(state["log"])
if daemon_log.is_file():
    shutil.copy2(daemon_log, out_dir / "daemon.stderr.log")

actions_log = run_dir / "actions.jsonl"
if actions_log.is_file():
    shutil.copy2(actions_log, out_dir / "actions.jsonl")
PY

  printf '%s\n' "$out_dir"
}

cmd_cleanup() {
  local run_id=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --run-id) run_id="$2"; shift 2 ;;
      *) usage ;;
    esac
  done
  if [[ -z "$run_id" ]]; then
    if [[ -f "$runs_dir/current-run" ]]; then
      run_id=$(cat "$runs_dir/current-run")
    else
      echo "cleaned run_id=none status=already_clean"
      return 0
    fi
  fi
  validate_run_id "$run_id"

  local env_file="$runs_dir/$run_id.env"
  if [[ ! -f "$env_file" ]]; then
    if [[ -f "$runs_dir/current-run" && "$(cat "$runs_dir/current-run")" == "$run_id" ]]; then
      rm -f -- "$runs_dir/current-run"
    fi
    printf 'already_cleaned run_id=%s artifacts_preserved=%s\n' "$run_id" "$artifacts_root/$run_id"
    return 0
  fi

  local pid scratch bin
  pid=$(read_env_field "$env_file" PID)
  scratch=$(read_env_field "$env_file" SCRATCH_DIR)
  bin=$(read_env_field "$env_file" BINARY)

  if verify_pid_matches_binary "$pid" "$bin"; then
    kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 50); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.05
    done
    if verify_pid_matches_binary "$pid" "$bin"; then
      kill -KILL "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.05
      done
    fi
  fi

  # Verify recorded SCRATCH_DIR strictly matches ^(/private)?/tmp/memd-v\.[^/]+$ and is owned by current UID.
  if [[ -n "$scratch" && "$scratch" =~ ^(/private)?/tmp/memd-v\.[^/]+$ && -d "$scratch" ]]; then
    if python3 - "$scratch" <<'PY'
import os, sys
st = os.lstat(sys.argv[1])
sys.exit(0 if st.st_uid == os.getuid() else 1)
PY
    then
      rm -rf -- "$scratch"
    fi
  fi

  rm -f -- "$env_file"
  if [[ -f "$runs_dir/current-run" && "$(cat "$runs_dir/current-run")" == "$run_id" ]]; then
    rm -f -- "$runs_dir/current-run"
  fi

  printf 'cleaned run_id=%s pid=%s scratch=%s artifacts_preserved=%s\n' \
    "$run_id" "$pid" "$scratch" "$artifacts_root/$run_id"
}

[[ $# -ge 1 ]] || usage
sub="$1"
shift
case "$sub" in
  launch) cmd_launch "$@" ;;
  doctor) cmd_doctor "$@" ;;
  info) cmd_info "$@" ;;
  drive) cmd_drive "$@" ;;
  mcp) cmd_mcp "$@" ;;
  policy) cmd_policy "$@" ;;
  paths) cmd_paths "$@" ;;
  evidence) cmd_evidence "$@" ;;
  cleanup) cmd_cleanup "$@" ;;
  *) usage ;;
esac
