"""Natural-language routing for the DSH remote plugin.

The bot should not need a prefix for real work. This module decides, without
calling any model, between four outcomes:

- ``send``: a basic "send me that file" request — handled locally;
- ``find``: a basic "where is that file" request — handled locally;
- ``task``: anything that needs real work — handed to DSH;
- ``chat``: neither, leave it to the persona pipeline.

AstrBot-free so tests can drive it directly.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

SEND_WORDS = re.compile(r"(发|传|发给|发我|send|share|give)", re.IGNORECASE)
FIND_WORDS = re.compile(r"(找|查找|搜|有没有|在哪|find|locate|search)", re.IGNORECASE)
FILE_HINT = re.compile(r"(文件|图片|截图|附件|file|photo|image)", re.IGNORECASE)
PATHISH = re.compile(r"[A-Za-z]:[\\/]|(?:^|[\s(（])[\\/]|\\\\|\.[A-Za-z0-9]{1,8}\b")
QUOTED = re.compile(r"[\"“”'‘’]([^\"“”'‘’]{2,})[\"“”'‘’]")
TASK_HINTS = (
    "帮我",
    "帮忙",
    "把",
    "将",
    "改",
    "写",
    "修",
    "跑",
    "执行",
    "装",
    "部署",
    "分析",
    "优化",
    "整理",
    "生成",
    "创建",
    "新建",
    "删除",
    "删掉",
    "移动",
    "重命名",
    "复制",
    "下载",
    "上传",
    "测试",
    "编译",
    "运行",
    "启动",
    "重启",
    "打开",
    "提交",
    "推送",
    "回滚",
    "检查",
    "评估",
    "画",
    "做",
    "搞",
    "弄",
    "实现",
    "重构",
    "接入",
    "配置",
    "安装",
    "迁移",
    "替换",
    "清理",
    "统计",
    "总结",
    "翻译成代码",
    "写个",
    "做个",
)
CHAT_MARKERS = (
    "你好",
    "在吗",
    "早安",
    "晚安",
    "谢谢",
    "哈哈",
    "想你",
    "喜欢你",
    "爱你",
    "抱抱",
    "亲亲",
    "么么",
    "难过",
    "开心",
    "累",
    "困",
    "生日快乐",
)
SKIP_DIRS = {
    "node_modules",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "AppData",
    "Windows",
    "Program Files",
    "Program Files (x86)",
    "$Recycle.Bin",
    "System Volume Information",
}


@dataclass(frozen=True)
class Route:
    kind: str  # send | find | task | chat
    target: str = ""
    reason: str = ""


def _extract_candidate(text: str) -> str:
    quoted = QUOTED.search(text)
    if quoted:
        return quoted.group(1).strip()
    match = re.search(r"[^\s，。！？、,。!?；;：:]+?\.[A-Za-z0-9]{1,8}", text)
    if match:
        return match.group(0).strip("，。！？、,。!?；;：:（）()")
    for token in re.split(r"\s+", text):
        cleaned = token.strip("，。！？、,。!?；;：:（）()“”\"'")
        if not cleaned:
            continue
        if PATHISH.search(cleaned) or "/" in cleaned or "\\" in cleaned:
            return cleaned
    return ""


def _expand(path_text: str, workspace: Path | None) -> Path | None:
    raw = path_text.strip().strip('"').strip("'")
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute() and workspace is not None:
        candidate = workspace / candidate
    try:
        return candidate.resolve()
    except OSError:
        return Path(os.path.abspath(str(candidate)))


def search_files(
    query: str,
    roots: list[Path],
    *,
    limit: int = 8,
    time_budget: float = 3.0,
    max_depth: int = 6,
) -> list[Path]:
    """Case-insensitive filename search with a hard time budget."""
    needle = query.strip().lower()
    if not needle:
        return []
    deadline = time.monotonic() + max(0.5, time_budget)
    hits: list[Path] = []
    for root in roots:
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() > deadline or len(hits) >= limit:
                return hits
            current = Path(dirpath)
            if len(current.parts) - base_depth >= max_depth:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for name in filenames:
                if needle in name.lower():
                    hits.append(current / name)
                    if len(hits) >= limit:
                        return hits
    return hits


def _find_query(text: str) -> str:
    query = re.sub(
        r"^(帮我|请|麻烦)?\s*(找一下|找找|查找|找|查一下|查查|搜一下|搜索|搜|有没有|在哪)",
        "",
        text,
    ).strip()
    query = re.sub(r"(这个|那个|一下|吧|呢|吗|？|\?|。)$", "", query).strip()
    return query


def _looks_like_task(text: str) -> bool:
    lowered = text.lower()
    if PATHISH.search(text) or "http://" in lowered or "https://" in lowered:
        return True
    if "```" in text:
        return True
    return any(hint in text for hint in TASK_HINTS)


def _looks_like_chat(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) <= 6 and not _looks_like_task(stripped):
        return True
    return any(marker in stripped for marker in CHAT_MARKERS) and not any(
        hint in stripped for hint in TASK_HINTS
    )


def route(
    text: str,
    *,
    mode: str = "auto",
    workspace: Path | None = None,
    search_roots: list[Path] | None = None,
) -> Route:
    """Classify one natural-language message.

    ``mode`` is ``off``, ``auto`` (only task-looking messages go to DSH) or
    ``all`` (anything that is not a basic file task goes to DSH).
    """
    body = (text or "").strip()
    if not body or mode == "off":
        return Route("chat")

    wants_send = bool(SEND_WORDS.search(body))
    wants_find = bool(FIND_WORDS.search(body))
    has_file_hint = bool(FILE_HINT.search(body))

    if (wants_send or wants_find) and has_file_hint:
        candidate = _extract_candidate(body)
        if candidate:
            resolved = _expand(candidate, workspace)
            if resolved is not None and resolved.is_file():
                return Route("send", str(resolved), "本地：文件已定位")
            hits = search_files(candidate, search_roots or ([workspace] if workspace else []))
            if wants_find or not hits:
                return Route("find", candidate, "本地：按名字查文件")
            if len(hits) == 1:
                return Route("send", str(hits[0]), "本地：按名字找到唯一文件")
            return Route("find", candidate, "本地：多个同名候选")

    if wants_send and not has_file_hint:
        candidate = _extract_candidate(body)
        if candidate:
            resolved = _expand(candidate, workspace)
            if resolved is not None and resolved.is_file():
                return Route("send", str(resolved), "本地：文件已定位")

    if wants_find and has_file_hint:
        candidate = _extract_candidate(body) or _find_query(body)
        if candidate:
            return Route("find", candidate, "本地：按名字查文件")

    if mode == "all":
        if _looks_like_chat(body):
            return Route("chat")
        return Route("task", body, "交给 DSH")

    if _looks_like_task(body):
        return Route("task", body, "交给 DSH")

    return Route("chat")


def format_size(num: int) -> str:
    value = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
