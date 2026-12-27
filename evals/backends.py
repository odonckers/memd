"""The real Unix-socket daemon and a bounded Markdown file."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPConnection
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlencode

LINE_CAP = 200
BYTE_CAP = 25 * 1024
CALLS = ("remember", "list", "read", "edit", "prime_with_person", "export")
RECENT_OUTCOMES = {"confirmed": 3, "succeeded": 2, "used": 1, "failed": -2, "corrected": -2}
STOP_WORDS = set("a an and ask because for from is of or review the to was what when with".split())
SYNONYM_GROUPS = (
    ("vehicle", "automobile", "car"), ("residence", "dwelling", "house"),
    ("prescription", "medication", "medicine"), ("currency", "money", "cash"),
    ("infant", "newborn", "baby"), ("garbage", "rubbish", "trash"), ("theater", "cinema"),
    ("seashore", "coastline", "shore"), ("counsel", "lawyer", "attorney"),
    ("ointment", "salve", "balm"), ("wardrobe", "closet"),
    ("sofa", "couch", "settee"), ("physician", "doctor"), ("attire", "clothing", "garment"),
    ("boulder", "rock", "stone"), ("tavern", "pub", "inn"), ("truck", "lorry"),
    ("elevator", "lift"), ("apartment", "flat"), ("shop", "store"),
)
ALIASES = {word: group[0] for group in SYNONYM_GROUPS for word in group}


@dataclass(frozen=True)
class Evidence:
    key: str
    content: str


class BackendError(Exception):
    pass


@contextmanager
def serving(binary):
    # AF_UNIX paths on macOS must fit in 104 bytes, even with a long TMPDIR.
    with tempfile.TemporaryDirectory(prefix="memd-eval-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        server = Daemon(root)
        server.write_policy({})
        env = {
            "HOME": str(root),
            "MEMD_TEST_HOME": str(root),
            "XDG_RUNTIME_DIR": str(root),
            "BOTD_MEM_ACCESS_FILE": str(root / "access.json"),
        }
        with (root / "daemon.log").open("w+b") as log, subprocess.Popen(
            [binary, "serve"], env=env, umask=0o077, stdout=log, stderr=log
        ) as proc:
            try:
                for _ in range(250):
                    if proc.poll() is not None:
                        log.seek(0)
                        detail = log.read(4096).decode(errors="replace").strip()
                        raise BackendError(f"memd serve exited with status {proc.returncode}: {detail}")
                    try:
                        with socket.socket(socket.AF_UNIX) as probe:
                            probe.connect(str(server.socket_path))
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(0.02)
                else:
                    raise BackendError("memd did not open its Unix socket")
                yield server
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()


class Daemon:
    def __init__(self, root):
        self.root = root
        self.socket_path = root / "botd-mem" / "memory.sock"

    def write_policy(self, grants):
        expiry = int(time.time() * 1000) + 3_600_000
        doc = {"version": 1, "grants": [
            {"agent": agent, "calls": calls, "token_sha256": sha256(token.encode()).hexdigest(), "expires": expiry}
            for agent, (token, calls) in grants.items()
        ]}
        pending = self.root / "access.next"
        pending.touch(mode=0o600, exist_ok=False)
        pending.write_text(json.dumps(doc), encoding="utf-8")
        pending.replace(self.root / "access.json")

    def exchange(self, agent, token, method, path, body=None):
        headers = {"Memory-Agent": agent, "Connection": "close", "Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        payload = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        conn = HTTPConnection("localhost", timeout=5)
        try:
            conn.sock = socket.socket(socket.AF_UNIX)
            conn.sock.settimeout(5)
            conn.sock.connect(str(self.socket_path))
            try:
                conn.request(method, path, payload, headers)
            except BrokenPipeError:
                # The daemon may deny from headers and close before the body write.
                # Read its response on this connection; never retry a mutation.
                pass
            response = conn.getresponse()
            return response.status, response.read()
        except (OSError, ValueError) as error:
            raise BackendError(f"{method} {path.split('?')[0]} transport: {type(error).__name__}") from error
        finally:
            conn.close()

    def call(self, agent, token, method, path, body=None, expect=200):
        status, data = self.exchange(agent, token, method, path, body)
        if status != expect:
            # Do not persist random daemon IDs or environment-specific paths.
            route = re.sub(r"[0-9a-f-]{36}", "<id>", path.split("?")[0])
            raise BackendError(f"{method} {route}: expected HTTP {expect}, got {status}")
        try:
            return json.loads(data)
        except ValueError as error:
            raise BackendError(f"{method} returned invalid JSON") from error


class Memd:
    def __init__(self, daemon, agent, token):
        self.daemon = daemon
        self.agent = agent
        self.token = token
        self.ids = {}
        self.keys = {}

    def call(self, *args, **kwargs):
        return self.daemon.call(self.agent, self.token, *args, **kwargs)

    def remember_id(self, key, identifier):
        self.ids[key] = identifier
        self.keys[identifier] = key

    def replay(self, event):
        action, key, body = event.action, event.key, event.body
        if action == "remember":
            reply = self.call("POST", "/v1/memories", body, expect=201)
            self.remember_id(key, reply["id"])
        elif action == "supersede":
            reply = self.call("POST", f"/v1/memories/{self.ids[key]}/supersede", body, expect=201)
            self.remember_id(f"{key}-replacement", reply["id"])
            self.remember_id(f"{key}-change", reply["change_note_id"])
        elif action == "use":
            self.call("POST", f"/v1/memories/{self.ids[key]}/use", body)
        elif action == "advance":
            self.call("POST", "/v1/clock/advance", body)
        elif action == "goals":
            self.call("POST", "/v1/working-self", body)
        elif action == "dream":
            self.call("POST", "/v1/dream", body)
        else:
            raise ValueError(action)

    def retrieve(self, task, disabled=()):
        if task.mode == "search":
            params = {"q": task.text}
            if disabled:
                params["disable"] = ",".join(disabled)
            reply = self.call("GET", "/v1/memories?" + urlencode(params))
            records = reply["memories"]
        else:
            body = {"event": {"text": task.text, "cues": task.cues}}
            if disabled:
                body["disable_mechanisms"] = list(disabled)
            reply = self.call("POST", "/v1/prime", body)
            records = [item for layer in ("standing", "cued") for item in reply[layer]["items"]]
        return [Evidence(self.keys.get(record["id"], record.get("kind", "derived")), record["content"])
                for record in records]


def terms(text):
    return {ALIASES.get(word, word) for word in re.findall(r"[a-z0-9]+", text.casefold())
            if len(word) >= 3 and word not in STOP_WORDS}


def cue_pairs(cues):
    return {(field, value.casefold()) for field, values in cues.items() for value in values}


def line(row):
    return ("- " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def priority(row):
    kind = row["kind"]
    return (
        kind in {"trait", "narrative", "intent", "working-self"},
        "replaces" in row,
        bool(row.get("outcome_signals")),
        sum(RECENT_OUTCOMES[outcome] for _, outcome in row.get("uses", [])),
    )


class Markdown:
    def __init__(self, path, strategy, curator_command=None):
        self.path = path
        self.strategy = strategy
        self.curator_command = curator_command
        self.count = 0
        self.bytes = 0
        self.day = 0
        self.rewrites = 0
        path.write_bytes(b"")

    def read(self):
        return [json.loads(row[2:]) for row in self.path.read_text(encoding="utf-8").split("\n") if row]

    def write(self, rows):
        encoded = [line(row) for row in rows]
        size = sum(map(len, encoded))
        if len(rows) > LINE_CAP or size > BYTE_CAP:
            self.rewrites += 1
            if self.strategy == "curated":
                retained = self.curate(rows, encoded)
            else:
                order = list(range(len(rows)))
                if self.strategy == "tidy":
                    replaced = {row["replaces"] for row in rows if "replaces" in row}
                    order.sort(key=lambda index: rows[index]["key"] not in replaced)
                retained = set(order)
                for index in order:
                    if len(retained) <= LINE_CAP and size <= BYTE_CAP:
                        break
                    retained.remove(index)
                    size -= len(encoded[index])
            encoded = [encoded[index] for index in sorted(retained)]
            size = sum(map(len, encoded))
        self.path.write_bytes(b"".join(encoded))
        self.count, self.bytes = len(encoded), size

    def curate(self, rows, encoded):
        if self.curator_command:
            order = self.live_order(rows)
        else:
            order = sorted(range(len(rows)), key=lambda index: (priority(rows[index]), index), reverse=True)
        retained = []
        remaining = BYTE_CAP
        for index in order:
            if len(retained) == LINE_CAP:
                break
            if len(encoded[index]) <= remaining:
                retained.append(index)
                remaining -= len(encoded[index])
        return retained

    def live_order(self, rows):
        payload = {"lines": rows, "max_lines": LINE_CAP, "max_utf8_bytes": BYTE_CAP}
        try:
            result = subprocess.run(self.curator_command, input=json.dumps(payload), text=True,
                                    capture_output=True, timeout=60, check=True)
            keys = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise BackendError(f"live curator failed: {type(error).__name__}") from error
        indexes = {row["key"]: index for index, row in enumerate(rows)}
        if (not isinstance(keys, list) or any(not isinstance(key, str) or key not in indexes for key in keys)
                or len(set(keys)) != len(keys)):
            raise BackendError("live curator output must be a JSON array of unique input line keys")
        return [indexes[key] for key in keys]

    def replay(self, event):
        action, key, body = event.action, event.key, event.body
        if action == "advance":
            self.day += body["days"]
        elif action != "dream":
            rows = self.read()
            if action == "goals":
                rows = [row for row in rows if row["kind"] != "working-self"]
                if body["goals"]:
                    rows.append({"key": "working-self", "kind": "working-self", "content": " ".join(body["goals"])})
            elif action == "remember":
                rows.append({"key": key, **body})
            elif action == "supersede":
                old = next((row for row in rows if row["key"] == key), None)
                content = body["content"]
                if old:
                    content += f" Was: {old['content']}"
                content += f" Because: {body['reason']}."
                rows.append({"key": f"{key}-replacement", "kind": "fact", "content": content, "replaces": key})
            elif action == "use":
                for row in rows:
                    if row["key"] == key:
                        row.setdefault("uses", []).append([self.day, body["outcome"]])
                        break
            else:
                raise ValueError(action)
            self.write(rows)

    def retrieve(self, task):
        rows = self.read()
        query = terms(task.text)
        asked_cues = cue_pairs(task.cues)
        cue_frequencies = Counter(cue for row in rows for cue in cue_pairs(row.get("cues", {})))
        goals = set()
        if task.mode == "prime":
            goals = terms(" ".join(row["content"] for row in rows if row["kind"] == "working-self"))
        replaced = {row["replaces"] for row in rows if "replaces" in row}
        ranked = []
        for index, row in enumerate(rows):
            if row["key"] in replaced or row["kind"] == "working-self":
                continue
            content = terms(row["content"])
            overlap = len(query & content)
            cues = cue_pairs(row.get("cues", {}))
            cue_score = sum(math.log1p(len(rows) / cue_frequencies[cue]) for cue in sorted(asked_cues & cues))
            trigger = task.mode == "prime" and any(phrase.casefold() in task.text.casefold()
                                                     for phrase in row.get("trigger", []))
            uses = row.get("uses", [])
            failures = sum(outcome in {"failed", "corrected"} for _, outcome in uses)
            successes = sum(outcome == "succeeded" for _, outcome in uses)
            if row["kind"] == "skill" and failures >= 3 and failures > successes:
                continue
            goal_hits = len(goals & content)
            lexical = overlap / max(1, len(query - {"recap"}))
            if not (trigger or cue_score or goal_hits or lexical >= 1 / 3):
                continue
            feedback = sum(RECENT_OUTCOMES[outcome] / math.sqrt(1 + self.day - day) for day, outcome in uses)
            signals = len(row.get("outcome_signals", []))
            score = 3 * trigger + cue_score + lexical + goal_hits + 0.25 * (feedback + signals)
            ranked.append((score, index, row, cues))
        ranked.sort(key=lambda item: item[:2], reverse=True)
        if ranked and "recap" in query and ranked[0][2]["kind"] == "episode":
            _, _, first, cues = ranked[0]
            related = [row["content"] for row in rows if row["key"] != first["key"]
                       and row["kind"] == "episode" and row.get("audience_id") == first.get("audience_id")
                       and cues.intersection(cue_pairs(row.get("cues", {})))]
            return [Evidence(first["key"], " ".join([first["content"], *related]))]
        return [Evidence(row["key"], row["content"]) for _, _, row, _ in ranked]
