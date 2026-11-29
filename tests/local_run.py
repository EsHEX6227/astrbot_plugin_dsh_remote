"""Manual end-to-end run of the plugin WITHOUT QQ.

Spawns real DSH tasks through the plugin's own `_run` path, and drives the
command handler with a fake AstrMessageEvent. Useful after changing code.

    # point PYTHONPATH at the AstrBot app dir so `astrbot` imports resolve
    PYTHONPATH=/path/to/AstrBot/backend/app python tests/local_run.py

Uses a scratch workspace under the system temp dir and the shared DSH home.
Writes exactly one probe file in the home directory for the --full check and
removes it again.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
# Keep the harness out of the live AstrBot data dir, and start from a clean slate.
TEST_ROOT = Path(tempfile.gettempdir()) / "dsh-remote-astrbot-root"
if TEST_ROOT.exists():
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
TEST_ROOT.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("ASTRBOT_ROOT", str(TEST_ROOT))
sys.path.insert(0, str(PLUGIN_DIR.parent))

main = importlib.import_module(f"{PLUGIN_DIR.name}.main")
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

PROBE = Path.home() / "dsh_remote_e2e.txt"


class FakeEvent:
    def __init__(self, text: str, sender: str, umo: str = "test:FriendMessage:local", group: str = ""):
        self.unified_msg_origin = umo
        self.message_str = text
        self._sender = sender
        self._group = group
        self.stopped = False

    def get_message_str(self) -> str:
        return self.message_str

    def get_sender_id(self) -> str:
        return self._sender

    def get_group_id(self) -> str:
        return self._group

    def is_private_chat(self) -> bool:
        return True

    def stop_event(self) -> None:
        self.stopped = True


async def main_async() -> int:
    workspace = Path(tempfile.gettempdir()) / "dsh-remote-local"
    workspace.mkdir(parents=True, exist_ok=True)
    if PROBE.exists():
        PROBE.unlink()

    owner = "10000"
    bridge = main.DshRemote(
        None,
        {
            "workspace": str(workspace),
            "progress": False,
            "allowed_user_ids": [owner],
            "nlp_mode": "auto",
            "control_mode": "rule",
        },
    )
    sent: list[str] = []
    files_sent: list[Path] = []

    async def fake_send(umo: str, text: str) -> None:
        sent.append(text)
        print(f"[QQ] {text}\n")

    async def fake_file(umo: str, path: Path) -> bool:
        files_sent.append(path)
        print(f"[FILE] {path}\n")
        return True

    bridge._send = fake_send  # type: ignore[method-assign]
    bridge._send_file = fake_file  # type: ignore[method-assign]

    def take() -> list[str]:
        out = list(sent)
        sent.clear()
        return out

    async def wait_idle(timeout: float = 180.0) -> None:
        deadline = time.monotonic() + timeout
        while bridge._tasks or bridge._runs:
            if time.monotonic() > deadline:
                raise TimeoutError("plugin did not become idle")
            await asyncio.sleep(0.2)

    checks: list[tuple[str, bool]] = []

    # ---- command layer (no DSH spawn) ----
    await bridge.on_dsh_command(FakeEvent("/dsh help", sender=owner))
    checks.append(("help", any("DSH 远程控制" in m for m in take())))

    await bridge.on_dsh_command(FakeEvent("/dsh status", sender=owner))
    checks.append(("status", any("工作区" in m for m in take())))

    await bridge.on_dsh_command(FakeEvent("/dsh 你能听到吗", sender="123456"))
    checks.append(("deny silent", take() == []))

    await bridge.on_dsh_command(
        FakeEvent(f"/dsh workspace {Path.home() / 'no-such-dir-xyz'}", sender=owner)
    )
    checks.append(("workspace reject", any("不行" in m for m in take())))

    # ---- normal mode: outside write must be denied ----
    await bridge.on_dsh_command(
        FakeEvent(f"/dsh 用 write 工具把 ok 写入 {PROBE}，失败就原样报告，不要换路径", sender=owner)
    )
    await wait_idle()
    take()
    checks.append(("sandbox deny", not PROBE.exists()))

    # ---- full mode: outside write succeeds ----
    await bridge.on_dsh_command(
        FakeEvent(f"/dsh --full 用 write 工具把 ok 写入 {PROBE}，然后只回复「完成」", sender=owner)
    )
    await wait_idle()
    messages = take()
    checks.append(("full write", PROBE.exists() and any("完成" in m for m in messages)))
    if PROBE.exists():
        PROBE.unlink()

    # ---- session continuity ----
    umo = "test:FriendMessage:local"
    await bridge._run(umo, owner, "只回复两个字：收到", False)
    first = bridge.state.session_for(umo)
    await bridge._run(umo, owner, "刚才我让你回哪两个字？只回那两个字", False)
    second = bridge.state.session_for(umo)
    checks.append(
        (
            "session reuse",
            first is not None and second is not None and first["sessionId"] == second["sessionId"],
        )
    )

    # ---- stop ----
    job = asyncio.create_task(
        bridge._run(umo, owner, '运行命令 python -c "import time; time.sleep(60)"，然后回复「醒了」', False)
    )
    await asyncio.sleep(6)
    started = time.monotonic()
    await bridge.on_dsh_command(FakeEvent("/dsh stop", sender=owner))
    stopped_msgs = take()
    await asyncio.wait_for(job, timeout=30)
    checks.append(("stop", any("已终止" in m for m in stopped_msgs) and time.monotonic() - started < 20))

    # ---- natural language routing ----
    probe = workspace / "probe.txt"
    probe.write_text("hi", encoding="utf-8")
    files_sent.clear()
    await bridge.on_natural_message(FakeEvent("把 probe.txt 发我", sender=owner))
    checks.append(("nl send file", any(p.name == "probe.txt" for p in files_sent)))

    take()
    await bridge.on_natural_message(FakeEvent("在吗", sender=owner))
    checks.append(("nl chat passthrough", not sent))

    await bridge.on_natural_message(FakeEvent("帮我数一下这个目录有几个文件", sender=owner))
    await wait_idle()
    checks.append(("nl task to dsh", any("完成" in m for m in take())))

    # persona mode must leave natural messages to the LLM instead of swallowing them
    bridge.cfg["control_mode"] = "persona"
    passthrough = FakeEvent("帮我数一下这个目录有几个文件", sender=owner)
    await bridge.on_natural_message(passthrough)
    checks.append(("persona passes to llm", not passthrough.stopped))
    bridge.cfg["control_mode"] = "rule"

    # ---- persona tools ----
    receipt = await bridge.dsh_delegate(
        FakeEvent("", sender=owner), "统计这个目录里有多少个文件，并列出文件名"
    )
    await wait_idle()
    checks.append(("tool delegate", receipt.startswith("已提交") and any("完成" in m for m in take())))

    found = await bridge.dsh_find_file(FakeEvent("", sender=owner), "probe")
    checks.append(("tool find file", "probe.txt" in found))

    files_sent.clear()
    sent_result = await bridge.dsh_send_file(FakeEvent("", sender=owner), str(probe))
    checks.append(
        ("tool send file", "已发送" in sent_result and any(p.name == "probe.txt" for p in files_sent))
    )

    status_text = await bridge.dsh_status(FakeEvent("", sender=owner))
    checks.append(("tool status", "工作区" in status_text))

    denied = await bridge.dsh_delegate(FakeEvent("", sender="123456"), "随便干点什么")
    checks.append(("tool deny", "没有权限" in denied))

    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    failed = [name for name, ok in checks if not ok]
    print("RESULT", "OK" if not failed else f"FAIL: {failed}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
