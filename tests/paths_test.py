"""Check path discovery without opening a socket or touching a store."""
from contextlib import ExitStack
import subprocess
import sys

from replay import make_root

SERVER = sys.argv[1]


def result(env, *args):
    proc = subprocess.run([SERVER, "paths", *args], env=env, timeout=5, capture_output=True)
    return proc.returncode, proc.stdout, proc.stderr


def format_paths(config, minds, log, index, socket):
    lines = [
        f"config\t{config}",
        f"minds\t{minds}",
        f"log\t{log}",
        f"index\t{index}",
        f"socket\t{socket}",
    ]
    return ("\n".join(lines) + "\n").encode()


with ExitStack() as stack:
    root = make_root(stack)
    home = str(root / "home with spaces")
    xdg = ["XDG_" + name for name in ("CONFIG_HOME", "DATA_HOME", "CACHE_HOME", "STATE_HOME", "RUNTIME_DIR")]
    overrides = {key: str(root / key) + "/" for key in xdg}

    default_out = format_paths(
        f"{home}/.config/botd-mem/config.toml",
        f"{home}/.local/share/botd-mem/minds",
        f"{home}/.local/state/botd-mem/primings.jsonl",
        f"{home}/.cache/botd-mem/index.db",
        f"{home}/.local/state/botd-mem/run/memory.sock",
    )

    code, out, err = result({})
    assert (code, out) == (1, b""), (code, out, err)
    assert err == b"memd: HOME is not set\n", err

    cases = [
        ({"HOME": home}, default_out),
        ({"HOME": home + "/"}, default_out),
        (
            {"HOME": home, **overrides},
            format_paths(
                f"{root}/XDG_CONFIG_HOME/botd-mem/config.toml",
                f"{root}/XDG_DATA_HOME/botd-mem/minds",
                f"{root}/XDG_STATE_HOME/botd-mem/primings.jsonl",
                f"{root}/XDG_CACHE_HOME/botd-mem/index.db",
                f"{root}/XDG_RUNTIME_DIR/botd-mem/memory.sock",
            ),
        ),
        ({"HOME": home, **dict.fromkeys(xdg, "relative")}, default_out),
        ({"HOME": home, **dict.fromkeys(xdg, "")}, default_out),
        (
            {"HOME": home, "XDG_STATE_HOME": str(root / "état")},
            format_paths(
                f"{home}/.config/botd-mem/config.toml",
                f"{home}/.local/share/botd-mem/minds",
                f"{root}/état/botd-mem/primings.jsonl",
                f"{home}/.cache/botd-mem/index.db",
                f"{root}/état/botd-mem/run/memory.sock",
            ),
        ),
        (
            {"HOME": home, "XDG_RUNTIME_DIR": home, "MEMD_TEST_HOME": home},
            format_paths(
                f"{home}/.config/botd-mem/config.toml",
                f"{home}/.local/share/botd-mem/minds",
                f"{home}/.local/state/botd-mem/primings.jsonl",
                f"{home}/.cache/botd-mem/index.db",
                f"{home}/botd-mem/memory.sock",
            ),
        ),
    ]

    for env, expected in cases:
        code, out, err = result(env)
        assert (code, out, err) == (0, expected, b""), (env, code, out, err, expected)

    for name in ["XDG_RUNTIME_DIR", "HOME", *xdg[:-1]]:
        env = {"HOME": home, name: bytes(root) + b"/invalid-\xff"}
        code, out, err = result(env)
        assert (code, out) == (1, b""), (name, code, out)
        assert err == f"memd: {name} must be valid UTF-8\n".encode(), (name, err)

    assert result({"HOME": home}, "extra")[:2] == (2, b"")
    assert not list(root.iterdir())
    print("paths, XDG overrides, fallback, invalid UTF-8, missing HOME and no side effects passed")
