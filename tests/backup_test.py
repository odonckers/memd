"""Verify offline backup/restore locking, symlink/hardlink refusal, and round-trip modes."""
from contextlib import ExitStack
import json
import os
import resource
import signal
import subprocess
import sys

from replay import exchange, make_root, policy, start

SERVER = sys.argv[1]
AGENT = "scout"
TOKEN = "ab" * 32


def run_cmd(home, action, target=None, extra_env=None):
    env = {"HOME": str(home)}
    if extra_env:
        env.update(extra_env)
    cmd = [SERVER, action] if target is None else [SERVER, action, str(target)]
    return subprocess.run(
        cmd,
        env=env,
        umask=0o077,
        capture_output=True,
        text=True,
        timeout=5,
    )


def start_with_env(stack, root, extra_env):
    import socket as pysock
    import time
    sock = root / "botd-mem/memory.sock"
    env = dict(HOME=str(root), XDG_RUNTIME_DIR=str(root),
               BOTD_MEM_ACCESS_FILE=str(root / "access.json"),
               MEMD_TEST_HOME=str(root))
    env.update(extra_env)
    proc = stack.enter_context(subprocess.Popen([SERVER, "serve"], env=env, umask=0o077))
    stack.callback(proc.kill)
    for _ in range(250):
        assert proc.poll() is None, "server exited"
        try:
            with pysock.socket(pysock.AF_UNIX) as probe:
                probe.connect(str(sock))
            assert sock.stat().st_mode & 0o777 == 0o600
            return sock
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(.02)
    raise TimeoutError(sock)


def limit_restore():
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (2048, 2048))


with ExitStack() as outer:
    for name in ("clocks.staging", "working-self.staging"):
        home = make_root(outer)
        src = home / ".local/state/botd-mem" / name
        note = src / "minds/scout/note.md"
        note.parent.mkdir(mode=0o700, parents=True)
        for directory in (src, src / "minds"):
            directory.chmod(0o700)
        content = b"x" * 5000
        note.write_bytes(content)
        note.chmod(0o600)
        result = subprocess.run([SERVER, "restore", str(src)], env={"HOME": str(home)},
                                preexec_fn=limit_restore, capture_output=True, timeout=5)
        assert result.returncode == 1 and note.read_bytes() == content
        assert run_cmd(home, "restore", src).returncode == 0
    source = make_root(outer)
    target = make_root(outer)
    policy(source, AGENT, ["remember", "forget", "prime_with_person", "read"], TOKEN)

    # Populate minds/, forgotten/, and primings.jsonl via a real running daemon.
    with ExitStack() as stack:
        sock = start(stack, SERVER, source)
        code, active = exchange(None, sock, AGENT, TOKEN, "POST", "/v1/memories",
                                json.dumps({"kind": "fact", "content": "active orchard note"}))
        assert code == 201
        code, archived = exchange(None, sock, AGENT, TOKEN, "POST", "/v1/memories",
                                  json.dumps({"kind": "fact", "content": "archived orchard note"}))
        assert code == 201
        code, _ = exchange(None, sock, AGENT, TOKEN, "DELETE", f"/v1/memories/{archived['id']}", "")
        assert code == 204
        code, _ = exchange(None, sock, AGENT, TOKEN, "POST", "/v1/prime",
                           json.dumps({"event": {"text": "orchard"}}))
        assert code == 200

        # Backup MUST refuse while daemon holds the exclusive minds flock.
        live_backup = source / "live-backup"
        blocked = run_cmd(source, "backup", live_backup)
        assert blocked.returncode != 0, blocked
        assert not live_backup.exists()

    # Daemon is stopped. Backup succeeds into a fresh destination.
    backup = source / "backup"
    ok = run_cmd(source, "backup", backup)
    assert ok.returncode == 0 and f"backed up to {backup}" in ok.stdout, (ok.returncode, ok.stdout, ok.stderr)

    # Existing destination must be rejected.
    dup = run_cmd(source, "backup", backup)
    assert dup.returncode != 0, dup

    # Restore into an empty home succeeds and preserves minds/, forgotten/, primings.jsonl with 0700/0600.
    res = run_cmd(target, "restore", backup)
    assert res.returncode == 0 and f"restored from {backup}" in res.stdout, (res.returncode, res.stdout, res.stderr)

    src_active = source / ".local/share/botd-mem/minds" / AGENT / f"{active['id']}.md"
    dst_active = target / ".local/share/botd-mem/minds" / AGENT / f"{active['id']}.md"
    src_archived = source / ".local/share/botd-mem/minds" / AGENT / "forgotten" / f"{archived['id']}.md"
    dst_archived = target / ".local/share/botd-mem/minds" / AGENT / "forgotten" / f"{archived['id']}.md"
    src_log = source / ".local/state/botd-mem/primings.jsonl"
    dst_log = target / ".local/state/botd-mem/primings.jsonl"

    assert dst_active.read_bytes() == src_active.read_bytes()
    assert dst_archived.read_bytes() == src_archived.read_bytes()
    assert dst_log.read_bytes() == src_log.read_bytes()

    for f in (dst_active, dst_archived, dst_log,
              backup / "minds" / AGENT / f"{active['id']}.md",
              backup / "minds" / AGENT / "forgotten" / f"{archived['id']}.md",
              backup / "primings.jsonl"):
        assert f.stat().st_mode & 0o777 == 0o600, (f, oct(f.stat().st_mode))

    for d in (target / ".local/share/botd-mem/minds",
              target / ".local/share/botd-mem/minds" / AGENT,
              target / ".local/share/botd-mem/minds" / AGENT / "forgotten",
              backup,
              backup / "minds",
              backup / "minds" / AGENT):
        assert d.stat().st_mode & 0o777 == 0o700, (d, oct(d.stat().st_mode))

    # Restoring into a non-empty store must fail.
    non_empty = run_cmd(target, "restore", backup)
    assert non_empty.returncode != 0, non_empty

    # Symlink inside minds/ must be rejected by backup.
    bad_home = make_root(outer)
    bad_mind = bad_home / ".local/share/botd-mem/minds/scout"
    bad_mind.mkdir(parents=True, mode=0o700)
    for p in (bad_home / ".local", bad_home / ".local/share",
              bad_home / ".local/share/botd-mem", bad_home / ".local/share/botd-mem/minds", bad_mind):
        p.chmod(0o700)
    secret = bad_home / "secret.md"
    secret.write_text("secret")
    secret.chmod(0o600)
    (bad_mind / "link.md").symlink_to(secret)
    sym_backup = bad_home / "sym-backup"
    assert run_cmd(bad_home, "backup", sym_backup).returncode != 0
    assert not (sym_backup / "minds/scout/link.md").exists()

    # Symlink or hardlink at primings.jsonl must be rejected by backup.
    (bad_mind / "link.md").unlink()
    state_dir = bad_home / ".local/state/botd-mem"
    state_dir.mkdir(parents=True, mode=0o700)
    for p in (bad_home / ".local/state", state_dir):
        p.chmod(0o700)
    log_link = state_dir / "primings.jsonl"
    log_link.symlink_to(secret)
    sym_log_backup = bad_home / "sym-log-backup"
    assert run_cmd(bad_home, "backup", sym_log_backup).returncode != 0
    assert not (sym_log_backup / "primings.jsonl").exists()
    log_link.unlink()
    os.link(secret, log_link)
    hard_log_backup = bad_home / "hard-log-backup"
    assert run_cmd(bad_home, "backup", hard_log_backup).returncode != 0
    assert not (hard_log_backup / "primings.jsonl").exists()

    # Restore must refuse when destination primings.jsonl is already a symlink, before writing minds.
    dest_sym = make_root(outer)
    dest_state = dest_sym / ".local/state/botd-mem"
    dest_state.mkdir(parents=True, mode=0o700)
    for p in (dest_sym / ".local", dest_sym / ".local/state", dest_state):
        p.chmod(0o700)
    keep = dest_sym / "keep"
    keep.write_text("keep")
    (dest_state / "primings.jsonl").symlink_to(keep)
    assert run_cmd(dest_sym, "restore", backup).returncode != 0
    assert keep.read_text() == "keep"
    assert not (dest_sym / ".local/share/botd-mem/minds" / AGENT / f"{active['id']}.md").exists()

    # Backup overlapping destination inside minds/ (or equal to minds/) must be refused without polluting minds/.
    src_minds = source / ".local/share/botd-mem/minds"
    minds_before = sorted(str(p.relative_to(src_minds)) for p in src_minds.rglob("*"))
    nested_dest = src_minds / "nested-backup"
    assert run_cmd(source, "backup", nested_dest).returncode != 0
    assert not nested_dest.exists()
    assert not (src_minds / "nested-backup.staging").exists()
    assert run_cmd(source, "backup", src_minds).returncode != 0
    assert sorted(str(p.relative_to(src_minds)) for p in src_minds.rglob("*")) == minds_before

    # Failed backup must not leave partial destination or staging directory behind.
    assert not sym_backup.exists() and not (bad_home / "sym-backup.staging").exists()
    assert not sym_log_backup.exists() and not (bad_home / "sym-log-backup.staging").exists()
    assert not hard_log_backup.exists() and not (bad_home / "hard-log-backup.staging").exists()

    # Failed restore with invalid/symlink source primings.jsonl leaves destination minds/ empty,
    # and retry succeeds cleanly after fixing the source log.
    retry_home = make_root(outer)
    retry_backup = make_root(outer) / "retry-src"
    ok_retry_src = run_cmd(source, "backup", retry_backup)
    assert ok_retry_src.returncode == 0, ok_retry_src
    saved_log = retry_backup / "primings.jsonl"
    saved_bytes = saved_log.read_bytes()
    saved_log.unlink()
    outside = make_root(outer) / "outside.jsonl"
    outside.write_bytes(saved_bytes)
    outside.chmod(0o600)
    saved_log.symlink_to(outside)
    assert run_cmd(retry_home, "restore", retry_backup).returncode != 0
    retry_minds = retry_home / ".local/share/botd-mem/minds"
    assert not retry_minds.exists() or not list(retry_minds.rglob("*"))
    saved_log.unlink()
    saved_log.write_bytes(saved_bytes)
    saved_log.chmod(0o600)
    ok_retry = run_cmd(retry_home, "restore", retry_backup)
    assert ok_retry.returncode == 0, (ok_retry.returncode, ok_retry.stdout, ok_retry.stderr)
    assert (retry_minds / AGENT / f"{active['id']}.md").read_bytes() == src_active.read_bytes()
    assert (retry_home / ".local/state/botd-mem/primings.jsonl").read_bytes() == src_log.read_bytes()

    # Restore must refuse when destination minds/ root already contains a file.
    stray_home = make_root(outer)
    stray_minds = stray_home / ".local/share/botd-mem/minds"
    stray_minds.mkdir(parents=True, mode=0o700)
    for p in (stray_home / ".local", stray_home / ".local/share",
              stray_home / ".local/share/botd-mem", stray_minds):
        p.chmod(0o700)
    stray_file = stray_minds / "stray.md"
    stray_file.write_text("stray")
    stray_file.chmod(0o600)
    assert run_cmd(stray_home, "restore", backup).returncode != 0
    assert stray_file.read_text() == "stray"
    assert not (stray_minds / AGENT).exists()

    # XDG_DATA_HOME and XDG_STATE_HOME consistency across paths, serve, backup, and restore.
    xdg_src = make_root(outer)
    xdg_dst = make_root(outer)
    src_xdg_env = {
        "XDG_DATA_HOME": str(xdg_src / "custom-data"),
        "XDG_STATE_HOME": str(xdg_src / "custom-state"),
    }
    dst_xdg_env = {
        "XDG_DATA_HOME": str(xdg_dst / "restored-data"),
        "XDG_STATE_HOME": str(xdg_dst / "restored-state"),
    }
    paths_out = run_cmd(xdg_src, "paths", extra_env={**src_xdg_env, "XDG_RUNTIME_DIR": str(xdg_src)})
    assert paths_out.returncode == 0, paths_out
    resolved = dict(line.split("\t", 1) for line in paths_out.stdout.splitlines())
    assert resolved["minds"] == str(xdg_src / "custom-data/botd-mem/minds"), resolved
    assert resolved["log"] == str(xdg_src / "custom-state/botd-mem/primings.jsonl"), resolved

    policy(xdg_src, AGENT, ["remember", "prime_with_person", "read"], TOKEN)
    with ExitStack() as xdg_stack:
        xdg_sock = start_with_env(xdg_stack, xdg_src, src_xdg_env)
        code, xdg_fact = exchange(None, xdg_sock, AGENT, TOKEN, "POST", "/v1/memories",
                                  json.dumps({"kind": "fact", "content": "xdg override fact"}))
        assert code == 201
        code, _ = exchange(None, xdg_sock, AGENT, TOKEN, "POST", "/v1/prime",
                           json.dumps({"event": {"text": "xdg override"}}))
        assert code == 200
        # Live backup with same XDG env must be refused by serve's exclusive flock on custom minds/.
        xdg_live_bak = xdg_src / "live-xdg-bak"
        assert run_cmd(xdg_src, "backup", xdg_live_bak, extra_env=src_xdg_env).returncode != 0
        assert not xdg_live_bak.exists()

    xdg_src_fact = xdg_src / "custom-data/botd-mem/minds" / AGENT / f"{xdg_fact['id']}.md"
    xdg_src_log = xdg_src / "custom-state/botd-mem/primings.jsonl"
    assert xdg_src_fact.is_file() and xdg_src_log.is_file()
    assert not (xdg_src / ".local/share/botd-mem/minds").exists()

    xdg_bak = xdg_src / "xdg-backup"
    ok_xdg_bak = run_cmd(xdg_src, "backup", xdg_bak, extra_env=src_xdg_env)
    assert ok_xdg_bak.returncode == 0, (ok_xdg_bak.returncode, ok_xdg_bak.stdout, ok_xdg_bak.stderr)

    ok_xdg_res = run_cmd(xdg_dst, "restore", xdg_bak, extra_env=dst_xdg_env)
    assert ok_xdg_res.returncode == 0, (ok_xdg_res.returncode, ok_xdg_res.stdout, ok_xdg_res.stderr)
    xdg_dst_fact = xdg_dst / "restored-data/botd-mem/minds" / AGENT / f"{xdg_fact['id']}.md"
    xdg_dst_log = xdg_dst / "restored-state/botd-mem/primings.jsonl"
    xdg_src_clock = xdg_src / "custom-state/botd-mem/clocks" / f"{AGENT}.json"
    xdg_dst_clock = xdg_dst / "restored-state/botd-mem/clocks" / f"{AGENT}.json"
    assert xdg_dst_fact.read_bytes() == xdg_src_fact.read_bytes()
    assert xdg_dst_log.read_bytes() == xdg_src_log.read_bytes()
    assert xdg_dst_clock.read_bytes() == xdg_src_clock.read_bytes()
    assert xdg_dst_fact.stat().st_mode & 0o777 == 0o600
    assert xdg_dst_log.stat().st_mode & 0o777 == 0o600
    assert xdg_dst_clock.stat().st_mode & 0o777 == 0o600
    assert xdg_dst_clock.parent.stat().st_mode & 0o777 == 0o700

    # Active-day clock round-trips exact active_day across backup/restore (preserving elapsed DSR decay),
    # rejects symlinks inside clocks/, and stays backwards-compatible with legacy backups lacking clocks/.
    clk_src = make_root(outer)
    clk_dst = make_root(outer)
    all_calls = ["remember", "read", "edit", "list", "prime_with_person"]
    policy(clk_src, AGENT, all_calls, TOKEN)
    policy(clk_dst, AGENT, all_calls, TOKEN)
    with ExitStack() as clk_stack:
        clk_sock = start(clk_stack, SERVER, clk_src)
        code, d30 = exchange(None, clk_sock, AGENT, TOKEN, "POST", "/v1/clock/advance", json.dumps({"days": 30}))
        assert code == 200 and d30 == {"active_day": 30}
        code, clk_mem = exchange(
            None,
            clk_sock,
            AGENT,
            TOKEN,
            "POST",
            "/v1/memories",
            json.dumps({"kind": "fact", "content": "clock round-trip fact"}),
        )
        assert code == 201
        clk_mid = clk_mem["id"]
        code, d70 = exchange(None, clk_sock, AGENT, TOKEN, "POST", "/v1/clock/advance", json.dumps({"days": 40}))
        assert code == 200 and d70 == {"active_day": 70}

    clk_bak = clk_src / "clock-backup"
    assert run_cmd(clk_src, "backup", clk_bak).returncode == 0
    assert (clk_bak / "clocks").stat().st_mode & 0o777 == 0o700
    assert (clk_bak / "clocks" / f"{AGENT}.json").stat().st_mode & 0o777 == 0o600
    assert run_cmd(clk_dst, "restore", clk_bak).returncode == 0

    with ExitStack() as cmp_stack:
        orig_sock = start(cmp_stack, SERVER, clk_src)
        rest_sock = start(cmp_stack, SERVER, clk_dst)
        st1, rest_clk = exchange(None, rest_sock, AGENT, TOKEN, "GET", "/v1/clock", "")
        assert st1 == 200 and rest_clk == {"active_day": 70}
        st2, rest_rec = exchange(None, rest_sock, AGENT, TOKEN, "GET", f"/v1/memories/{clk_mid}?include_weights=true", "")
        assert st2 == 200 and rest_rec["last_reviewed_day"] == 30
        st3, rest_used = exchange(None, rest_sock, AGENT, TOKEN, "POST", f"/v1/memories/{clk_mid}/use", json.dumps({"outcome": "used"}))
        st4, orig_used = exchange(None, orig_sock, AGENT, TOKEN, "POST", f"/v1/memories/{clk_mid}/use", json.dumps({"outcome": "used"}))
        assert st3 == 200 and st4 == 200 and rest_used["stability"] == orig_used["stability"]

    # Symlink inside source clocks/ rejected by restore without writing minds/; legacy backup without clocks/ succeeds.
    legacy_dst = make_root(outer)
    policy(legacy_dst, AGENT, all_calls, TOKEN)
    saved_clk_bytes = (clk_bak / "clocks" / f"{AGENT}.json").read_bytes()
    (clk_bak / "clocks" / f"{AGENT}.json").unlink()
    (clk_bak / "clocks" / f"{AGENT}.json").symlink_to(keep)
    assert run_cmd(legacy_dst, "restore", clk_bak).returncode != 0
    assert not (legacy_dst / ".local/share/botd-mem/minds" / AGENT).exists()
    (clk_bak / "clocks" / f"{AGENT}.json").unlink()
    (clk_bak / "clocks").rmdir()
    assert run_cmd(legacy_dst, "restore", clk_bak).returncode == 0
    with ExitStack() as leg_stack:
        leg_sock = start(leg_stack, SERVER, legacy_dst)
        st_leg, leg_clk = exchange(None, leg_sock, AGENT, TOKEN, "GET", "/v1/clock", "")
        assert st_leg == 200 and leg_clk == {"active_day": 0}
        assert len(saved_clk_bytes) > 0

    print("backup flock rejection, overlap/staging safety, symlink/hardlink refusal, clocks round-trip, restore preflight, and XDG consistency passed")
