"""Verify private primings.jsonl decision logging, link/mode refusal, and torn-line recovery."""
from contextlib import ExitStack
from datetime import datetime
import json
import os
import sys
import time

from replay import exchange, make_root, policy, start

SERVER = sys.argv[1]

with ExitStack() as outer:
    home = make_root(outer)
    token = "ab" * 32
    grants = ["remember", "prime_with_person", "pin"]
    policy(home, "scout", grants, token)
    log = home / ".local/state/botd-mem/primings.jsonl"
    route = "/v1/memories"

    with ExitStack() as stack:
        sock = start(stack, SERVER, home)

        def call(path, status=200, method="POST", **fields):
            code, data = exchange(None, sock, "scout", token, method, path,
                                  json.dumps(fields) if fields else "")
            assert code == status, (code, data)
            return data

        def fact(text):
            return call(route, 201, kind="fact", content=text)["id"]

        pinned = fact("private standing fact")
        call(route + "/" + pinned + "/pin", method="PUT")
        older = fact("orchard gate alpha")
        time.sleep(.01)
        newer = fact("orchard gate bravo")
        event = {"text": "orchard private-event"}
        first = call("/v1/prime", event=event)
        assert [i["id"] for i in first["cued"]["items"]] == [newer, older]
        cached = call("/v1/prime", event=event, standing_hash=first["standing"]["hash"])
        assert cached["standing"]["unchanged"]
        assert log.is_file(), "missing decision log"
        assert log.stat().st_mode == 0o100600
        text = log.read_text()
        assert "private" not in text and "orchard" not in text and token not in text
        rows = [json.loads(line) for line in text.splitlines()]
        expected = [dict(layer=layer, id=i["id"], ref=i["ref"])
                    for layer in ("standing", "cued") for i in first[layer]["items"]]
        for row, prime in zip(rows, [first, cached], strict=True):
            assert datetime.fromisoformat(row.pop("at")).utcoffset().total_seconds() == 0
            assert row == dict(decision_id=prime["decision_id"], agent="scout",
                               context_hash=prime["context_hash"], items=expected)
        policy(home, "scout", [], token)
        call("/v1/prime", 403, event=event)
        assert log.read_text() == text
        policy(home, "scout", grants, token)

        saved = log.with_suffix(".saved")
        log.rename(saved)
        log.symlink_to(saved)
        call("/v1/prime", 500, event=event)
        assert saved.read_text() == text
        log.unlink()
        os.link(saved, log)
        call("/v1/prime", 500, event=event)
        assert saved.read_text() == text
        log.unlink()
        os.mkfifo(log, mode=0o600)
        call("/v1/prime", 500, event=event)
        log.unlink()
        saved.rename(log)
        log.chmod(0o644)
        call("/v1/prime", 500, event=event)
        assert log.read_text() == text
        log.chmod(0o600)

    with log.open("ab") as stream:
        stream.write(b'{"decision_id":"')
    damaged = log.read_bytes()

    with ExitStack() as stack:
        sock = start(stack, SERVER, home)
        code, cached = exchange(None, sock, "scout", token, "POST", "/v1/prime",
                                json.dumps(dict(event=event, standing_hash=first["standing"]["hash"])))
        assert code == 200, cached

    recovered = log.read_bytes()
    assert recovered.startswith(damaged + b"\n"), "torn row absorbed the next decision"
    line = recovered[len(damaged) + 1:]
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    decision = json.loads(line)
    assert decision["decision_id"] == cached["decision_id"] and decision["items"] == expected
    print("private decision log, cached standing, link/mode refusal and torn-line recovery passed")
