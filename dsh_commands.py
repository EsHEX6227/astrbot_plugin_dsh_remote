"""Parsing of the `/dsh ...` argument tail.

AstrBot-free so tests can cover it without the plugin runtime.
"""

from __future__ import annotations

from dataclasses import dataclass

_HELP_WORDS = {"help", "帮助", "?", "？"}
_STATUS_WORDS = {"status", "状态", "进度"}
_TASKS_WORDS = {"tasks", "任务", "任务列表", "历史"}
_SESSIONS_WORDS = {"sessions", "会话", "会话列表"}
_STOP_WORDS = {"stop", "停止", "停", "取消"}
_LOG_WORDS = {"log", "日志", "输出"}
_WORKSPACE_WORDS = {"workspace", "工作区", "cwd", "目录"}
_NEW_WORDS = {"new", "新会话", "重开", "新"}
_FULL_WORDS = {"--full", "full", "全权", "放行"}


@dataclass(frozen=True)
class Command:
    name: str  # help | status | stop | log | workspace | new | run
    task: str = ""
    full: bool = False
    arg: str = ""


def parse_command(rest: str) -> Command:
    """Interpret everything after `/dsh`.

    Exact single words are commands; anything richer is treated as a task so a
    prompt that merely starts with a command word is not swallowed.
    """
    text = (rest or "").strip()
    if not text:
        return Command("help")

    head, _, tail = text.partition(" ")
    head_l = head.strip().lower()
    tail = tail.strip()

    if text.lower() in _HELP_WORDS:
        return Command("help")
    if text.lower() in _STATUS_WORDS:
        return Command("status")
    if text.lower() in _TASKS_WORDS:
        return Command("tasks")
    if text.lower() in _SESSIONS_WORDS:
        return Command("sessions")
    if text.lower() in _STOP_WORDS:
        return Command("stop")
    if text.lower() in _LOG_WORDS:
        return Command("log")
    if head_l in _WORKSPACE_WORDS:
        return Command("workspace", arg=tail)
    if head_l in _NEW_WORDS:
        return Command("new", task=tail)
    if head_l in _FULL_WORDS:
        return Command("run", task=tail, full=True) if tail else Command("help")

    return Command("run", task=text)
