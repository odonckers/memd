"""Verify rebuildable local index cache, fail-safe rebuilds, memd reindex CLI, and >=500-memory latency."""
from contextlib import ExitStack
import json
import os
import shutil
import stat
import subprocess
import sys
import time

from replay import exchange, make_root, policy, start

SERVER = sys.argv[1]


def make_env(home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_DATA_HOME"] = str(home / ".local/share")
    env["XDG_STATE_HOME"] = str(home / ".local/state")
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_RUNTIME_DIR"] = str(home)
    return env


with ExitStack() as outer:
    root = make_root(outer)
    token = "ef" * 32
    grants = ["remember", "read", "edit", "pin", "forget", "list", "prime_with_person"]
    policy(root, "scout", grants, token)
    mind = root / ".local/share/botd-mem/minds/scout"
    cache_file = root / ".cache/botd-mem/index/scout.idx"

    # Seed 550 memories directly as canonical 0600 Markdown files
    cur = root
    for part in (".local", "share", "botd-mem", "minds", "scout"):
        cur = cur / part
        cur.mkdir(exist_ok=True, mode=0o700)
        cur.chmod(0o700)
    ids = []
    for i in range(1, 551):
        uid = f"{i:08x}-7c2b-7f3d-9e41-2a5b6c7d8e9f"
        ids.append(uid)
        kind = ("fact", "episode", "intent", "skill", "trait", "narrative", "belief")[i % 7]
        tag = "goldenneedle" if i == 275 else f"topic{i % 25}"
        text = f"Memory entry {i} about {tag} and orchard harvesting workflows."
        f = mind / f"{uid}.md"
        f.write_text(
            f'+++\nid = "{uid}"\nkind = "{kind}"\n'
            f'recorded_at = 2026-01-01T{(i // 60) % 24:02d}:{i % 60:02d}:00.000Z\n'
            f'written_by = "agent"\nsource_type = "inferred"\npinned = false\n'
            f'subject_ids = []\n+++\n{text}\n'
        )
        f.chmod(0o600)

    with ExitStack() as stack:
        sock = start(stack, SERVER, root)

        def call(method, path, status=200, body=None):
            code, data = exchange(None, sock, "scout", token, method, path,
                                  json.dumps(body) if body is not None else "")
            assert code == status, (method, path, code, data)
            return data

        # 1. Cold read builds cache with mode 0600
        assert not cache_file.exists()
        t0 = time.perf_counter()
        cold = call("GET", "/v1/memories?q=goldenneedle&limit=10")
        cold_ms = (time.perf_counter() - t0) * 1000.0
        assert len(cold["memories"]) == 1 and cold["memories"][0]["id"] == ids[274]
        assert cache_file.exists()
        assert stat.S_IMODE(cache_file.lstat().st_mode) == 0o600

        # 2. Warm reads hit cache (measure median of 5)
        warm_samples = []
        for _ in range(5):
            t1 = time.perf_counter()
            warm = call("GET", "/v1/memories?q=goldenneedle&limit=10")
            warm_samples.append((time.perf_counter() - t1) * 1000.0)
            assert len(warm["memories"]) == 1 and warm["memories"][0]["id"] == ids[274]
        warm_ms = sorted(warm_samples)[len(warm_samples) // 2]

        # 3. Out-of-band Markdown edit (including same-size with restored mtime) triggers automatic rebuild
        target = mind / f"{ids[274]}.md"
        st_before = target.stat()
        # Same byte length: "goldenneedle" (12) -> "silverneedle" (12) with restored mtime
        target.write_text(target.read_text().replace("goldenneedle", "silverneedle"))
        target.chmod(0o600)
        os.utime(target, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
        same_size = call("GET", "/v1/memories?q=silverneedle&limit=10")
        assert len(same_size["memories"]) == 1 and same_size["memories"][0]["id"] == ids[274]

        target.write_text(target.read_text().replace("silverneedle", "silvercompass"))
        target.chmod(0o600)
        rebuilt = call("GET", "/v1/memories?q=silvercompass&limit=10")
        assert len(rebuilt["memories"]) == 1 and rebuilt["memories"][0]["id"] == ids[274]
        gone = call("GET", "/v1/memories?q=goldenneedle&limit=10")
        assert gone["memories"] == []

        # 4. Out-of-band delete triggers automatic rebuild
        target.unlink()
        after_del = call("GET", "/v1/memories?q=silvercompass&limit=10")
        assert after_del["memories"] == []

        # 5. Corrupt cache file (both invalid JSON and single-byte record tampering) fails safe and rebuilds
        tampered = json.loads(cache_file.read_text())
        orig_content = tampered["records"][0]["content"]
        tampered["records"][0]["content"] = "TAMPERED " + orig_content[9:]
        cache_file.write_text(json.dumps(tampered))
        cache_file.chmod(0o600)
        untampered_page = call("GET", "/v1/memories?limit=1")
        assert untampered_page["memories"][0]["content"] == orig_content
        primed_check = call("POST", "/v1/prime", 200, {"event": {"text": "orchard harvesting"}})
        assert all(not it["content"].startswith("TAMPERED ") for it in primed_check["cued"]["items"])

        cache_file.write_text("{not valid json!!!")
        cache_file.chmod(0o600)
        after_corrupt = call("GET", "/v1/memories?q=topic5&limit=5")
        assert len(after_corrupt["memories"]) == 5
        assert json.loads(cache_file.read_text())["magic"] == "MEMDIDX1"

        # 6. Symlinked cache file never modifies target and read succeeds
        decoy = root / "decoy.txt"
        decoy.write_text("do-not-touch")
        cache_file.unlink()
        cache_file.symlink_to(decoy)
        after_sym = call("GET", "/v1/memories?q=topic5&limit=5")
        assert len(after_sym["memories"]) == 5
        assert decoy.read_text() == "do-not-touch"
        assert not cache_file.is_symlink()
        assert stat.S_IMODE(cache_file.lstat().st_mode) == 0o600

        # 7. Wrong-mode (0644) cache file fails safe and rebuilds as 0600
        cache_file.chmod(0o644)
        after_mode = call("GET", "/v1/memories?q=topic5&limit=5")
        assert len(after_mode["memories"]) == 5
        assert stat.S_IMODE(cache_file.lstat().st_mode) == 0o600

        # 8. Warm cache never bypasses 0600 file-mode enforcement on source Markdown files
        other_md = mind / f"{ids[0]}.md"
        other_md.chmod(0o644)
        call("GET", "/v1/memories?q=topic1&limit=5", status=500)
        other_md.chmod(0o600)
        recovered = call("GET", "/v1/memories?q=topic1&limit=5", status=200)
        assert len(recovered["memories"]) == 5

    # 8. Offline `memd reindex` rebuilds and verifies cache
    cache_file.unlink()
    res = subprocess.run([SERVER, "reindex", "--agent", "scout"], env=make_env(root),
                         capture_output=True, text=True, check=True)
    assert "reindexed scout: 549 records" in res.stdout, res.stdout
    assert cache_file.exists() and stat.S_IMODE(cache_file.lstat().st_mode) == 0o600

    cache_file.unlink()
    res_all = subprocess.run([SERVER, "reindex"], env=make_env(root),
                             capture_output=True, text=True, check=True)
    assert "done: 1 minds, 549 records" in res_all.stdout, res_all.stdout

    # 9. Offline `memd reindex` succeeds when ~/.cache is absent or XDG_CACHE_HOME is a new directory,
    #    and refuses a symlinked XDG_CACHE_HOME.
    shutil.rmtree(root / ".cache")
    res_no_cache = subprocess.run([SERVER, "reindex", "--agent", "scout"], env=make_env(root),
                                  capture_output=True, text=True, check=True)
    assert "reindexed scout: 549 records" in res_no_cache.stdout, res_no_cache.stdout
    assert cache_file.exists() and stat.S_IMODE(cache_file.lstat().st_mode) == 0o600
    assert stat.S_IMODE((root / ".cache").lstat().st_mode) == 0o700

    alt_env = make_env(root)
    alt_cache_home = root / "nested" / "new-cache"
    alt_env["XDG_CACHE_HOME"] = str(alt_cache_home)
    res_alt = subprocess.run([SERVER, "reindex", "--agent", "scout"], env=alt_env,
                             capture_output=True, text=True, check=True)
    assert "reindexed scout: 549 records" in res_alt.stdout, res_alt.stdout
    alt_idx = alt_cache_home / "botd-mem/index/scout.idx"
    assert alt_idx.exists() and stat.S_IMODE(alt_idx.lstat().st_mode) == 0o600

    sym_cache_target = root / "sym-target"
    sym_cache_target.mkdir(mode=0o700)
    sym_cache_home = root / "sym-cache-home"
    sym_cache_home.symlink_to(sym_cache_target)
    sym_env = make_env(root)
    sym_env["XDG_CACHE_HOME"] = str(sym_cache_home)
    res_sym = subprocess.run([SERVER, "reindex", "--agent", "scout"], env=sym_env,
                             capture_output=True, text=True)
    assert res_sym.returncode != 0, res_sym

    print(f"index cache verified (550 records): cold={cold_ms:.1f}ms warm_median={warm_ms:.1f}ms")
