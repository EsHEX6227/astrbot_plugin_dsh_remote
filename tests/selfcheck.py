"""Offline self-check for the DSH remote plugin.

Run:  python tests/selfcheck.py
Exits 0 when every assertion passes. Needs no AstrBot, no DSH, no network.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_DIR))

import dsh_commands  # noqa: E402
import dsh_env  # noqa: E402
import dsh_runner  # noqa: E402
import dsh_state  # noqa: E402
import nlp_route  # noqa: E402
import qq_format  # noqa: E402


def test_parse_command() -> None:
    assert dsh_commands.parse_command("").name == "help"
    assert dsh_commands.parse_command("help").name == "help"
    assert dsh_commands.parse_command("状态").name == "status"
    assert dsh_commands.parse_command("stop").name == "stop"
    assert dsh_commands.parse_command("log").name == "log"

    ws = dsh_commands.parse_command("workspace /tmp/project")
    assert ws.name == "workspace" and ws.arg == "/tmp/project"

    new = dsh_commands.parse_command("new 写个测试")
    assert new.name == "new" and new.task == "写个测试"

    full = dsh_commands.parse_command("--full 清理临时目录")
    assert full.name == "run" and full.full and full.task == "清理临时目录"

    alias = dsh_commands.parse_command("全权 装个软件")
    assert alias.full and alias.task == "装个软件"

    plain = dsh_commands.parse_command("帮我看看 status 接口为什么 500")
    assert plain.name == "run" and plain.task.startswith("帮我看看")

    # A task that merely starts with a command word stays a task.
    assert dsh_commands.parse_command("status 页很慢").name == "run"


def test_qq_format() -> None:
    raw = "# 标题\n\n- **重点**：`代码`\n| a | b |\n| - | - |\n> 引用\n```python\nprint(1)\n```"
    out = qq_format.prepare_for_qq(raw)
    assert "#" not in out and "**" not in out and "`" not in out
    assert "print(1)" in out
    assert "|" not in out

    chunks = qq_format.split_message("a" * 250 + "\n" + "hello", 100)
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(chunks).replace("\n", "") == "a" * 250 + "hello"

    numbered = qq_format.number_chunks(["x", "y"])
    assert numbered[0].startswith("(1/2)") and numbered[1].startswith("(2/2)")

    assert "跑命令" in qq_format.describe_tool("pwsh", {"command": "ls -la"})
    assert "读文件" in qq_format.describe_tool("read", {"file_path": "/tmp/a.txt"})
    assert qq_format.format_duration(3661) == "1 小时 1 分"
    assert qq_format.short_session("session-abcdef012345") == "abcdef01"


def test_nlp_route() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp)
        (workspace / "a.txt").write_text("hello", encoding="utf-8")
        (workspace / "notes.md").write_text("n", encoding="utf-8")
        nested = workspace / "sub"
        nested.mkdir()
        (nested / "photo.png").write_bytes(b"\x89PNG")

        send = nlp_route.route(
            "把 a.txt 发我", mode="auto", workspace=workspace, search_roots=[workspace]
        )
        assert send.kind == "send" and send.target.endswith("a.txt")

        by_name = nlp_route.route(
            "发我 notes.md", mode="auto", workspace=workspace, search_roots=[workspace]
        )
        assert by_name.kind == "send" and by_name.target.endswith("notes.md")

        find = nlp_route.route(
            "找一下 photo 文件", mode="auto", workspace=workspace, search_roots=[workspace]
        )
        assert find.kind in ("send", "find")

        task = nlp_route.route(
            "帮我重构一下登录模块", mode="auto", workspace=workspace, search_roots=[workspace]
        )
        assert task.kind == "task"

        chat = nlp_route.route("在吗", mode="auto", workspace=workspace)
        assert chat.kind == "chat"

        assert nlp_route.route("晚安", mode="all", workspace=workspace).kind == "chat"
        assert nlp_route.route("随便写点什么", mode="all", workspace=workspace).kind == "task"
        assert nlp_route.route("帮我看看", mode="off", workspace=workspace).kind == "chat"

        hits = nlp_route.search_files("photo", [workspace])
        assert len(hits) == 1 and hits[0].name == "photo.png"
        assert nlp_route.format_size(2048) == "2.0 KB"


def test_state_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        store = dsh_state.StateStore(path)
        assert store.workspace == ""
        store.set_workspace(str(Path(tmp) / "work"))
        assert store.workspace.endswith("work")

        store.set_session("qq:group:1", "session-xyz", store.workspace)
        assert store.session_for("qq:group:1")["sessionId"] == "session-xyz"
        assert store.session_count() == 1

        reloaded = dsh_state.StateStore(path)
        assert reloaded.session_for("qq:group:1")["sessionId"] == "session-xyz"

        reloaded.set_workspace(str(Path(tmp) / "other"))
        assert reloaded.session_count() == 0
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["workspace"].endswith("other")


def test_env_resolution() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        assert dsh_env.resolve_node(str(Path(tmp) / "nope-node")) is None
        assert dsh_env.resolve_dsh_bin(str(Path(tmp) / "nope-bin.js")) is None

    node = dsh_env.resolve_node()
    if node:
        assert Path(node).exists()

    bin_js = dsh_env.resolve_dsh_bin("", node)
    if bin_js:
        assert bin_js.endswith("bin.js") and Path(bin_js).exists()


def test_runner() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        overlay = dsh_runner.write_overlay(
            Path(tmp) / "overlay.yml", full=False, use_saved_credentials=True
        )
        text = overlay.read_text(encoding="utf-8")
        assert "defaultPreset: workspace-never" in text
        assert "policy: never" in text
        assert "id: credentials" in text

        full = dsh_runner.write_overlay(
            Path(tmp) / "overlay-full.yml", full=True, use_saved_credentials=False
        )
        full_text = full.read_text(encoding="utf-8")
        assert "defaultPreset: danger-full-access" in full_text
        assert "id: credentials" not in full_text

        assert dsh_runner.workspace_dir_name(r"C:\Users\me\project") == "--C-Users-me-project--"
        assert dsh_runner.workspace_dir_name("/home/me/project") == "--home-me-project--"

        session_dir = dsh_runner.session_dir("/tmp/.dsh", "/tmp/work", "session-1")
        assert session_dir.name == "session-1"
        assert dsh_runner.session_dir_exists("/tmp/no-such-home", "/tmp/work", "session-1") is False

        proc = dsh_runner.DshProcess(
            node="node",
            bin_js="bin.js",
            overlay=overlay,
            cwd=Path(tmp),
            env={},
            session_id="session-1",
            timeout_sec=5,
        )
        argv = proc.argv()
        assert argv[:5] == ["node", "bin.js", "--profile", "headless", "--patch"]
        assert argv[-3:] == ["--session-id", "session-1", "-"]
        assert argv.index("--json") > argv.index("--patch")


def main() -> int:
    test_parse_command()
    test_qq_format()
    test_nlp_route()
    test_state_roundtrip()
    test_env_resolution()
    test_runner()
    print("selfcheck OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
