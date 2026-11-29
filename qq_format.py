"""QQ-facing text shaping: markdown cleanup, chunking, tool descriptions.

AstrBot-free on purpose (tests/selfcheck.py imports it directly).
"""

from __future__ import annotations

import re
from typing import Any

_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+.-]*\s*\n?")
_HEADING_RE = re.compile(r"^#{1,6}\s*", re.MULTILINE)
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_QUOTE_RE = re.compile(r"^\s*>\s?", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*[-*+]\s+", re.MULTILINE)
_BLANK_RE = re.compile(r"\n{3,}")

TOOL_LABELS = {
    "pwsh": "跑命令",
    "bash": "跑命令",
    "read": "读文件",
    "write": "写文件",
    "edit": "改文件",
    "str_replace_editor": "改文件",
    "glob": "找文件",
    "grep": "搜内容",
    "web_search": "联网搜",
    "web_fetch": "抓网页",
    "subagent": "派子任务",
    "subagent_fork": "派子任务",
    "subagent_control": "管子任务",
    "workflow": "跑流程",
    "present": "出文件",
    "todo_write": "列计划",
    "update_goal": "定目标",
    "skill": "加载技能",
    "ask_user_question": "问你",
    "motion_preview": "出预览",
}

# Tools whose calls make poor progress chatter.
QUIET_TOOLS = {"todo_write", "update_goal", "ask_user_question"}

_DETAIL_KEYS = (
    "command",
    "file_path",
    "path",
    "pattern",
    "query",
    "url",
    "goal",
    "task",
    "prompt",
    "title",
)


def prepare_for_qq(text: str) -> str:
    """Turn a DSH markdown answer into something that reads well in QQ."""
    if not text:
        return ""
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    out = _FENCE_RE.sub("", out)
    out = _HEADING_RE.sub("", out)
    out = _IMAGE_RE.sub(r"\1 (\2)", out)
    out = _LINK_RE.sub(r"\1 (\2)", out)
    out = _QUOTE_RE.sub("", out)
    out = _BULLET_RE.sub("· ", out)
    out = out.replace("**", "").replace("__", "").replace("`", "")
    out = out.replace("|", " ")
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = _BLANK_RE.sub("\n\n", out)
    return out.strip()


def split_message(text: str, limit: int = 1000) -> list[str]:
    """Split on line boundaries first, hard-cut only when a single line is too long."""
    if not text:
        return []
    limit = max(80, int(limit))
    chunks: list[str] = []
    buf = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) > limit:
            if buf:
                chunks.append(buf)
            buf = line
        else:
            buf += line
    if buf.strip():
        chunks.append(buf)
    return [c.strip("\n") for c in chunks if c.strip()]


def number_chunks(chunks: list[str]) -> list[str]:
    if len(chunks) <= 1:
        return chunks
    total = len(chunks)
    return [f"({i}/{total})\n{c}" for i, c in enumerate(chunks, start=1)]


def describe_tool(tool: str, args: Any) -> str:
    label = TOOL_LABELS.get(tool, tool or "工具")
    detail = ""
    if isinstance(args, dict):
        for key in _DETAIL_KEYS:
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                detail = " ".join(value.strip().split())
                break
    if len(detail) > 70:
        detail = detail[:70] + "…"
    return f"🔧 {label}" + (f"：{detail}" if detail else "")


def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分"


def short_session(session_id: str | None) -> str:
    if not session_id:
        return "新会话"
    s = str(session_id)
    if s.startswith("session-"):
        s = s[len("session-"):]
    return s[:8]


def trim_one_line(text: str, limit: int = 120) -> str:
    flat = " ".join((text or "").split())
    return flat[:limit] + ("…" if len(flat) > limit else "")
