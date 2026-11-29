"""DSH 远程控制 · AstrBot 插件

QQ 里发 `/dsh <任务>`，插件用 `dsh --profile headless --json` 在本机跑一次
DeepSeek Harness，把进度和结果发回同一个 QQ 会话。

- 默认只能写工作区（`workspace-write`），`/dsh --full` 单次放行全盘；
- 每条 QQ 会话映射一条 DSH 会话，可连续追问；
- 长任务可 `/dsh stop`，超时自动杀进程树，插件重载时 `terminate()` 清理。

只依赖 Python 标准库与本机已安装的 DSH CLI，不需要额外 pip 依赖。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import deque
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import File as FileComponent
from astrbot.api.star import Context, Star, register
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from . import dsh_commands, dsh_env, dsh_runner, dsh_state, nlp_route, qq_format

PLUGIN_ID = "astrbot_plugin_dsh_remote"

TRIGGER_REGEX = r"(?i)^[\/／]?\s*dsh(?:\s+([\s\S]*))?$"
TRIGGER_REGEX_PATTERN = re.compile(TRIGGER_REGEX)

DEFAULT_PROMPT = (
    "[Remote task from a QQ chat]\n"
    "Execute it directly. Your final answer is forwarded to QQ verbatim, so use plain "
    "Chinese text: no Markdown tables, headings or code fences, conclusion first, "
    "under 600 characters.\n"
    "If a write outside the workspace is denied by the sandbox, do not request "
    "escalation; just say it needs `/dsh --full`.\n"
    "Task: {task}"
)

HELP_TEXT = """🛰 DSH 远程控制
/dsh <任务>        在当前会话执行（默认只能写工作区）
/dsh --full <任务> 本次放行全盘权限（会记审计）
/dsh new [任务]    丢掉当前会话，开新的
/dsh status        看会话、工作区、是否在跑
/dsh tasks         最近几个任务
/dsh sessions      已映射的 DSH 会话
/dsh stop          终止正在跑的任务
/dsh workspace     看工作区；带路径则切换
/dsh log           最近一次长输出的文件路径
/dsh help          这份说明

自然语言：直接说要做的事即可（发文件/找文件这类基础操作会本地处理，其余交给 DSH）。"""


def _forbidden_roots() -> tuple[str, ...]:
    if os.name == "nt":
        return (
            "c:\\windows",
            "c:\\program files",
            "c:\\program files (x86)",
            "c:\\programdata",
            "c:\\system volume information",
        )
    return (
        "/bin",
        "/boot",
        "/dev",
        "/etc",
        "/proc",
        "/sbin",
        "/sys",
        "/usr",
        "/var/lib",
    )


@register(
    "dsh_remote",
    "EsHEX6227",
    "从 QQ 遥控本机 DeepSeek Harness 执行任务：/dsh 任务，默认工作区受限，--full 单次放行",
    "1.2.1",
)
class DshRemote(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.cfg: dict = dict(config or {})
        self.data_dir = Path(get_astrbot_plugin_data_path()) / PLUGIN_ID
        self.out_dir = self.data_dir / "out"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.state = dsh_state.StateStore(self.data_dir / "state.json")

        self._runs: dict[str, dict] = {}
        self._procs: dict[str, dsh_runner.DshProcess] = {}
        self._tasks: set[asyncio.Task] = set()
        self._stopped: set[str] = set()
        self._last_start: dict[str, float] = {}
        self._usage: dict[str, deque] = {}
        self._last_output: dict[str, Path] = {}
        self._recent: deque = deque(maxlen=10)
        self._sem = asyncio.Semaphore(max(1, self._cfg_int("max_concurrent", 2)))
        self._overlays: dict[bool, Path] = {}

        self._ensure_overlays()
        if self._cfg_str("control_mode", "persona").lower() == "rule" and self.context is not None:
            for name in ("dsh_delegate", "dsh_send_file", "dsh_find_file", "dsh_status", "dsh_stop"):
                try:
                    self.context.deactivate_llm_tool(name)
                except Exception:  # noqa: BLE001
                    pass

    # ---------------- config helpers ----------------

    def _cfg(self, key: str, default):
        value = self.cfg.get(key, default)
        if value is None:
            return default
        if isinstance(value, str) and not value.strip():
            return default
        return value

    def _cfg_str(self, key: str, default: str = "") -> str:
        return str(self._cfg(key, default)).strip()

    def _cfg_int(self, key: str, default: int) -> int:
        try:
            return int(self._cfg(key, default))
        except (TypeError, ValueError):
            return default

    def _cfg_bool(self, key: str, default: bool) -> bool:
        value = self._cfg(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        return str(value).strip().lower() in ("1", "true", "yes", "on", "是")

    def _cfg_list(self, key: str, default: list[str]) -> list[str]:
        value = self._cfg(key, default)
        if isinstance(value, str):
            return [part.strip() for part in value.replace("，", ",").split(",") if part.strip()]
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        return list(default)

    def _allowed_ids(self) -> set[str]:
        return set(self._cfg_list("allowed_user_ids", []))

    def _dsh_home(self) -> str:
        return self._cfg_str("dsh_home", str(Path.home() / ".dsh"))

    def _workspace(self) -> Path | None:
        raw = self.state.workspace or self._cfg_str("workspace", "")
        if not raw:
            return None
        path = Path(raw).expanduser()
        try:
            return path if path.is_dir() else None
        except OSError:
            return None

    # ---------------- overlays / env ----------------

    def _use_saved_credentials(self) -> bool:
        return self._cfg_str("auth_mode", "saved").lower() != "api_key"

    def _ensure_overlays(self) -> None:
        for full in (False, True):
            name = "overlay-full.yml" if full else "overlay.yml"
            self._overlays[full] = dsh_runner.write_overlay(
                self.data_dir / name,
                full=full,
                use_saved_credentials=self._use_saved_credentials(),
            )

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k != "DSH_PERMISSION_MODE"}
        env["DSH_HOME"] = str(Path(self._dsh_home()).expanduser())
        if not self._use_saved_credentials():
            api_key = self._cfg_str("api_key", "")
            if api_key:
                env["DEEPSEEK_API_KEY"] = api_key
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return env

    def _command_paths(self) -> tuple[str | None, str | None]:
        node = dsh_env.resolve_node(self._cfg_str("node_path", ""))
        bin_js = dsh_env.resolve_dsh_bin(self._cfg_str("dsh_bin", ""), node)
        return node, bin_js

    def _prompt(self, task: str) -> str:
        template = self._cfg_str("prompt_prefix", "") or DEFAULT_PROMPT
        if "{task}" in template:
            return template.replace("{task}", task)
        return f"{template.rstrip()}\n\n{task}"

    # ---------------- messaging ----------------

    async def _send(self, umo: str, text: str) -> None:
        if not text:
            return
        try:
            await self.context.send_message(umo, MessageChain().message(text))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[dsh_remote] 发送失败: {exc}")

    async def _send_file(self, umo: str, path: Path) -> bool:
        try:
            chain = MessageChain([FileComponent(name=path.name, file=str(path))])
            await self.context.send_message(umo, chain)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[dsh_remote] 文件发送失败: {exc}")
            return False

    # ---------------- entry ----------------

    @filter.regex(TRIGGER_REGEX)
    async def on_dsh_command(self, event: AstrMessageEvent):
        event.stop_event()
        if not self._cfg_bool("enabled", True):
            return

        umo = event.unified_msg_origin
        allowed = self._allowed_ids()
        if not allowed:
            await self._send(
                umo,
                "插件还没配置 allowed_user_ids（允许下指令的 QQ 号）。\n"
                "去 AstrBot 后台「插件 → DSH 远程控制 → 配置」填上你的 QQ 号再试。",
            )
            return

        sender = str(event.get_sender_id() or "")
        if sender not in allowed:
            if self._cfg_bool("deny_notice", False):
                await self._send(umo, "这个功能只给配置里允许的人用。")
            return

        if not self._group_allowed(event):
            return

        match = TRIGGER_REGEX_PATTERN.match((event.get_message_str() or "").strip())
        rest = (match.group(1) or "") if match else ""
        command = dsh_commands.parse_command(rest)

        if command.name == "help":
            await self._send(umo, HELP_TEXT)
        elif command.name == "status":
            await self._send(umo, self._status_text(umo))
        elif command.name == "tasks":
            await self._send(umo, self._tasks_text())
        elif command.name == "sessions":
            await self._send(umo, self._sessions_text())
        elif command.name == "stop":
            await self._stop(umo)
        elif command.name == "log":
            path = self._last_output.get(umo)
            await self._send(umo, f"最近一次完整输出：{path}" if path else "还没有长输出。")
        elif command.name == "workspace":
            await self._workspace_command(umo, command.arg)
        elif command.name == "new":
            self.state.drop_session(umo)
            self.state.drop_session(self._session_key(umo, True))
            if command.task:
                await self._start(umo, sender, command.task, full=False)
            else:
                await self._send(umo, "会话已重置，下一条 `/dsh` 会开新的。")
        elif command.name == "run":
            await self._start(umo, sender, command.task, full=command.full)
        else:
            await self._send(umo, HELP_TEXT)

    # ---------------- natural language ----------------

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_natural_message(self, event: AstrMessageEvent):
        mode = self._cfg_str("nlp_mode", "auto").lower()
        if mode not in ("auto", "all"):
            return
        if self._cfg_str("control_mode", "persona").lower() != "rule":
            return
        text = (event.get_message_str() or "").strip()
        if not text or text.startswith(("/", "／")):
            return
        if TRIGGER_REGEX_PATTERN.match(text):
            return
        umo = event.unified_msg_origin
        allowed = self._allowed_ids()
        sender = str(event.get_sender_id() or "")
        if not allowed or sender not in allowed:
            return
        scope = self._cfg_str("nlp_scope", "private").lower()
        if scope == "private" and not event.is_private_chat():
            return
        if not self._group_allowed(event) or umo in self._runs:
            return

        decision = nlp_route.route(
            text,
            mode=mode,
            workspace=self._workspace(),
            search_roots=self._file_roots(),
        )
        if decision.kind == "chat":
            return
        event.stop_event()
        if decision.kind in ("send", "find"):
            await self._handle_file_task(umo, decision)
            return
        await self._start(umo, sender, decision.target or text, full=False, origin="nl")

    async def _handle_file_task(self, umo: str, decision: nlp_route.Route) -> None:
        if decision.kind == "send":
            path = Path(decision.target)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            if not path.is_file():
                await self._send(umo, f"没找到这个文件：{path}")
                return
            if size > 100 * 1024 * 1024:
                await self._send(umo, f"文件太大（{nlp_route.format_size(size)}），不发了：{path}")
                return
            sent = await self._send_file(umo, path)
            if sent:
                await self._send(umo, f"📎 {path.name}（{nlp_route.format_size(size)}）")
            else:
                await self._send(umo, f"发不出去，文件在这：{path}")
            return

        query = decision.target
        hits = nlp_route.search_files(query, self._file_roots())
        if not hits:
            roots = "、".join(str(p) for p in self._file_roots()[:4]) or "工作区"
            await self._send(umo, f"没找到「{query}」。查过：{roots}")
            return
        if len(hits) == 1:
            await self._handle_file_task(umo, nlp_route.Route("send", str(hits[0])))
            return
        lines = [f"找到 {len(hits)} 个「{query}」："]
        for hit in hits[:6]:
            try:
                size = nlp_route.format_size(hit.stat().st_size)
            except OSError:
                size = "?"
            lines.append(f"· {hit.name}（{size}）\n  {hit}")
        if len(hits) > 6:
            lines.append(f"…还有 {len(hits) - 6} 个")
        lines.append("要发哪个就回完整路径。")
        await self._send(umo, "\n".join(lines))

    def _file_roots(self) -> list[Path]:
        configured = self._cfg_list("file_search_roots", [])
        workspace = self._workspace()
        roots: list[Path] = []
        if workspace:
            roots.append(workspace)
        if not configured:
            for name in ("Desktop", "Downloads", "Documents"):
                candidate = Path.home() / name
                if candidate.is_dir():
                    roots.append(candidate)
        else:
            for item in configured:
                if item == "{workspace}":
                    if workspace:
                        roots.append(workspace)
                    continue
                candidate = Path(item).expanduser()
                if candidate.is_dir():
                    roots.append(candidate)
        unique: list[Path] = []
        for root in roots:
            if root not in unique:
                unique.append(root)
        return unique

    def _tasks_text(self) -> str:
        if not self._recent:
            return "还没有跑过任务。"
        lines = ["🕘 最近任务："]
        for item in reversed(self._recent):
            flag = "✅" if item.get("ok") else "❌"
            lines.append(
                f"{flag} #{item['tid']} {item['task']}"
                f"（{qq_format.format_duration(item['dur'])}，{item['steps']} 步）"
            )
        return "\n".join(lines)

    def _sessions_text(self) -> str:
        entries = list(self.state.iter_sessions())
        if not entries:
            return "还没有映射的 DSH 会话。"
        lines = ["🧵 已映射的 DSH 会话："]
        for key, entry in entries[:10]:
            label = "全盘" if key.endswith("#full") else "普通"
            lines.append(
                f"· {label} {qq_format.short_session(entry.get('sessionId'))}"
                f" → {entry.get('cwd') or '?'}"
            )
        return "\n".join(lines)

    # ---------------- persona tools ----------------

    def _tool_event_ok(self, event) -> bool:
        allowed = self._allowed_ids()
        sender = str(event.get_sender_id() or "")
        if not allowed or sender not in allowed:
            return False
        return self._group_allowed(event)

    @filter.llm_tool(name="dsh_delegate")
    async def dsh_delegate(self, event, task_brief: str, full: bool = False) -> str:
        """把一份已经改写好的任务工单交给本机 DSH 执行（异步，会回执任务号）。

        Args:
            task_brief(string): 重写后的完整工单：目标、背景、具体动作、涉及路径、约束、验收标准。
            full(boolean): 是否本次放行全盘权限（默认 false，只能写工作区）。
        """
        if not self._tool_event_ok(event):
            return "没有权限调用这个工具。"
        brief = (task_brief or "").strip()
        if not brief:
            return "task_brief 为空：先把它写成可独立执行的工单再调用。"
        if full and not self._cfg_bool("allow_full_access", True):
            return "全盘放行被配置关闭，只能在工作区里跑。"
        umo = event.unified_msg_origin
        sender = str(event.get_sender_id() or "")
        problem = self._precheck(umo, sender)
        if problem:
            return problem
        workspace = self._workspace()
        if workspace is None:
            return "还没设置工作区：让主人发 `/dsh workspace <目录>` 后再派任务。"

        self._last_start[sender] = time.time()
        self._usage.setdefault(sender, deque()).append(time.time())
        tid = time.strftime("%H%M%S")
        job = asyncio.create_task(self._run(umo, sender, brief, full, "tool", False, tid))
        self._tasks.add(job)
        job.add_done_callback(self._tasks.discard)
        flag = "（全盘放行）" if full else ""
        return (
            f"已提交 #{tid}{flag}。工作区：{workspace}。"
            "DSH 在后台执行，进度和结果会异步发到这个会话；现在只回执一句，不要编造结果。"
        )

    @filter.llm_tool(name="dsh_send_file")
    async def dsh_send_file(self, event, path: str) -> str:
        """把本机一个文件作为附件发到当前 QQ 会话。

        Args:
            path(string): 文件路径；相对路径按工作区解析。
        """
        if not self._tool_event_ok(event):
            return "没有权限调用这个工具。"
        umo = event.unified_msg_origin
        target = Path(str(path or "").strip()).expanduser()
        if target and not target.is_absolute():
            workspace = self._workspace()
            if workspace is not None:
                target = workspace / target
        try:
            resolved = target.resolve()
        except OSError:
            resolved = target
        if not resolved.is_file():
            return f"文件不存在：{resolved}"
        try:
            size = resolved.stat().st_size
        except OSError:
            size = 0
        if size > 100 * 1024 * 1024:
            return f"文件太大（{nlp_route.format_size(size)}），未发送：{resolved}"
        sent = await self._send_file(umo, resolved)
        if not sent:
            return f"发送失败，文件路径：{resolved}"
        return f"已发送 {resolved.name}（{nlp_route.format_size(size)}）。"

    @filter.llm_tool(name="dsh_find_file")
    async def dsh_find_file(self, event, query: str) -> str:
        """按文件名搜索本机文件，返回候选路径与大小。

        Args:
            query(string): 文件名或文件名片段。
        """
        if not self._tool_event_ok(event):
            return "没有权限调用这个工具。"
        hits = nlp_route.search_files(str(query or ""), self._file_roots())
        if not hits:
            return f"没找到「{query}」。"
        lines = [f"找到 {len(hits)} 个："]
        for hit in hits[:6]:
            try:
                size = nlp_route.format_size(hit.stat().st_size)
            except OSError:
                size = "?"
            lines.append(f"{hit}（{size}）")
        return "\n".join(lines)

    @filter.llm_tool(name="dsh_status")
    async def dsh_status(self, event) -> str:
        """查看当前 DSH 会话、工作区与运行状态。

        Args:
        """
        if not self._tool_event_ok(event):
            return "没有权限调用这个工具。"
        return self._status_text(event.unified_msg_origin)

    @filter.llm_tool(name="dsh_stop")
    async def dsh_stop(self, event) -> str:
        """终止当前正在跑的 DSH 任务。

        Args:
        """
        if not self._tool_event_ok(event):
            return "没有权限调用这个工具。"
        umo = event.unified_msg_origin
        proc = self._procs.get(umo)
        if proc is None:
            return "现在没有在跑的任务。"
        self._stopped.add(umo)
        await proc.kill()
        return "已终止。"

    def _persona_guidance(self) -> str:
        return (
            "[DSH 远程执行]\n"
            "你可以调用工具操控本机 DeepSeek Harness（DSH），真正动手的是它。\n"
            "- 闲聊、情绪、评价：不要调用任何工具，照常聊天。\n"
            "- 发文件用 dsh_send_file；找文件用 dsh_find_file。\n"
            "- 其它要动电脑的事：先把用户的话重写成工单再 dsh_delegate。"
            "工单必须包含目标、背景/现状、具体动作、涉及路径、约束、验收标准；"
            "不要原样转述“帮我看看”，要写成陌生人也能照做的说明。\n"
            "- dsh_delegate 只回执任务号，结果会异步发回；不要假装已经完成，也不要编造结果。\n"
            "- 运行中可用 dsh_status 查看，要停用 dsh_stop。"
        )

    @filter.on_llm_request()
    async def on_llm_request(self, event, req) -> None:
        if self._cfg_str("control_mode", "persona").lower() != "persona":
            return
        allowed = self._tool_event_ok(event)
        if not allowed and not event.is_private_chat():
            return
        try:
            self._inject_tail(req, self._persona_guidance())
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[dsh_remote] 注入工具说明失败: {exc}")

    @staticmethod
    def _inject_tail(req, text: str) -> None:
        parts = getattr(req, "extra_user_content_parts", None)
        if parts is None:
            req.system_prompt = (getattr(req, "system_prompt", "") or "") + "\n" + text
            return
        try:
            from astrbot.core.agent.message import TextPart

            try:
                parts.append(TextPart(text=text).mark_as_temp())
            except AttributeError:
                parts.append(TextPart(text=text))
        except Exception:  # noqa: BLE001
            parts.append({"type": "text", "text": text})

    @filter.on_llm_request(priority=-300000)
    async def _check_tools_visible(self, event, req) -> None:
        """Runs after other plugins rewrite the request; flags missing dsh tools."""
        if self._cfg_str("control_mode", "persona").lower() != "persona":
            return
        tool_set = getattr(req, "func_tool", None)
        tools = getattr(tool_set, "tools", None) or []
        names = {str(getattr(tool, "name", "")) for tool in tools}
        if "dsh_delegate" not in names:
            logger.warning(
                "[dsh_remote] 本次请求没有 dsh_delegate（工具数 %d，sender=%s）",
                len(names),
                event.get_sender_id(),
            )

    # ---------------- guards ----------------

    def _group_allowed(self, event: AstrMessageEvent) -> bool:
        try:
            group_id = str(event.get_group_id() or "")
        except Exception:  # noqa: BLE001
            group_id = ""
        if not group_id:
            return True
        whitelist = self._cfg_list("group_whitelist", [])
        return not whitelist or group_id in whitelist

    def _precheck(self, umo: str, sender: str) -> str | None:
        now = time.time()
        if umo in self._runs:
            return "上一条还在跑；`/dsh stop` 可以先停掉。"
        cooldown = self._cfg_int("cooldown_sec", 3)
        last = self._last_start.get(sender, 0.0)
        if cooldown > 0 and now - last < cooldown:
            return f"冷却中，{int(cooldown - (now - last)) + 1} 秒后再试。"
        usage = self._usage.setdefault(sender, deque())
        while usage and usage[0] < now - 3600:
            usage.popleft()
        hourly = self._cfg_int("hourly_limit", 20)
        if hourly > 0 and len(usage) >= hourly:
            return f"这一小时已经跑了 {len(usage)} 次，到上限了，歇会儿再试。"
        return None

    # ---------------- run ----------------

    async def _start(
        self, umo: str, sender: str, task: str, *, full: bool, origin: str = "cmd"
    ) -> None:
        task = (task or "").strip()
        if not task:
            await self._send(umo, HELP_TEXT)
            return
        if full and not self._cfg_bool("allow_full_access", True):
            await self._send(umo, "全盘放行被配置关掉了，只能在工作区里跑。")
            return
        problem = self._precheck(umo, sender)
        if problem:
            await self._send(umo, problem)
            return
        if self._workspace() is None:
            await self._send(umo, "还没设工作区。先发：`/dsh workspace /某个/已存在的目录`")
            return

        self._last_start[sender] = time.time()
        self._usage.setdefault(sender, deque()).append(time.time())
        job = asyncio.create_task(self._run(umo, sender, task, full, origin))
        self._tasks.add(job)
        job.add_done_callback(self._tasks.discard)

    async def _run(
        self,
        umo: str,
        sender: str,
        task: str,
        full: bool,
        origin: str = "cmd",
        ack: bool = True,
        tid: str | None = None,
    ) -> None:
        started = time.time()
        tid = tid or time.strftime("%H%M%S")
        workspace = self._workspace()
        if workspace is None:
            await self._send(umo, "工作区无效了，重新 `/dsh workspace <目录>` 一下。")
            return
        self._runs[umo] = {
            "started": started,
            "tid": tid,
            "origin": origin,
            "pid": None,
            "session": "",
            "task": qq_format.trim_one_line(task, 60),
            "full": full,
            "workspace": str(workspace),
            "steps": 0,
            "last_tool": "",
            "files": [],
        }
        beat: asyncio.Task | None = None
        try:
            session = self.state.session_for(self._session_key(umo, full))
            short = qq_format.short_session(session.get("sessionId") if session else None)
            if ack and self._cfg_bool("ack", True):
                head = "🧠 不是基础文件操作，交给 DSH" if origin == "nl" else "🛰 收到，交给 DSH 了"
                if full:
                    await self._send(
                        umo,
                        f"⚠️ 本次已放行全盘权限（仅这一次）\n🧭 工作区：{workspace}\n🧵 会话：{short}\n#{tid}",
                    )
                else:
                    await self._send(
                        umo,
                        f"{head}\n🧭 工作区：{workspace}\n🧵 会话：{short}\n#{tid}",
                    )

            if self._sem.locked():
                await self._send(umo, "⏳ 前面还有任务在跑，已排队。")

            beat = asyncio.create_task(self._heartbeat(umo, started))

            async with self._sem:
                result = await self._execute(umo, sender, task, full, workspace)

            if umo in self._stopped:
                return
            await self._deliver(umo, result, full)
        except asyncio.TimeoutError:
            if umo not in self._stopped:
                await self._send(
                    umo,
                    f"⏱ 超过 {self._cfg_int('task_timeout_sec', 1800) // 60} 分钟，已终止。",
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[dsh_remote] 任务异常")
            if umo not in self._stopped:
                await self._send(umo, f"❌ 桥自己出错了：{qq_format.trim_one_line(str(exc), 120)}")
        finally:
            if beat is not None:
                beat.cancel()
            run = self._runs.pop(umo, None) or {}
            self._stopped.discard(umo)
            proc = self._procs.pop(umo, None)
            if proc is not None:
                await proc.dispose()
            if run:
                self._recent.append(
                    {
                        "tid": run.get("tid") or tid,
                        "task": run.get("task") or qq_format.trim_one_line(task, 40),
                        "dur": max(0.0, time.time() - started),
                        "steps": int(run.get("steps") or 0),
                        "ok": bool(run.get("ok")),
                        "files": len(run.get("files") or []),
                    }
                )
            if full:
                self._audit(
                    umo=umo,
                    sender=sender,
                    workspace=str(workspace),
                    session=self._runs_session_hint(self._session_key(umo, full)),
                    task=qq_format.trim_one_line(task, 200),
                )

    async def _heartbeat(self, umo: str, started: float) -> None:
        interval = max(20, self._cfg_int("heartbeat_sec", 90))
        while True:
            await asyncio.sleep(interval)
            run = self._runs.get(umo)
            if not run:
                return
            elapsed = qq_format.format_duration(time.time() - started)
            steps = int(run.get("steps") or 0)
            last = run.get("last_tool") or "思考中"
            await self._send(umo, f"⏳ 还在跑（{elapsed} · {steps} 步 · 最近：{last}）")

    def _runs_session_hint(self, umo: str) -> str:
        entry = self.state.session_for(umo)
        return str(entry.get("sessionId") or "") if entry else ""

    @staticmethod
    def _session_key(umo: str, full: bool) -> str:
        """DSH records a sandbox policy per session, so --full keeps its own slot."""
        return f"{umo}#full" if full else umo

    async def _execute(
        self,
        umo: str,
        sender: str,
        task: str,
        full: bool,
        workspace: Path,
    ) -> dict:
        node, bin_js = self._command_paths()
        if not node:
            return {
                "ok": False,
                "text": "找不到 node。装好 Node.js，或在插件配置里填 node_path。",
            }
        if not bin_js:
            return {
                "ok": False,
                "text": (
                    "找不到 DSH CLI（@deepseek-ai/dsh/lib/bin.js）。\n"
                    "确认已 `npm i -g @deepseek-ai/dsh`，或在插件配置里填 dsh_bin。"
                ),
            }

        ws = str(workspace)
        session_key = self._session_key(umo, full)
        entry = self.state.session_for(session_key)
        session_id: str | None = None
        if entry:
            candidate = str(entry.get("sessionId") or "")
            same_cwd = str(entry.get("cwd") or "") == ws
            if candidate and same_cwd and dsh_runner.session_dir_exists(
                self._dsh_home(), ws, candidate
            ):
                session_id = candidate
            else:
                self.state.drop_session(session_key)

        result: dict = {"ok": False, "text": "", "reason": None, "exit": None, "stderr": ""}
        restarted = False
        for _attempt in range(2):
            proc = dsh_runner.DshProcess(
                node=node,
                bin_js=bin_js,
                overlay=self._overlays[full],
                cwd=workspace,
                env=self._env(),
                session_id=session_id,
                timeout_sec=float(self._cfg_int("task_timeout_sec", 1800)),
            )
            self._procs[umo] = proc
            self._runs[umo]["pid"] = None
            try:
                await proc.start(self._prompt(task))
                self._runs[umo]["pid"] = proc.pid
                final_text, last_text, reason, error_msg = await self._pump(umo, proc, session_key)
                exit_code = await proc.wait()
                stderr = proc.stderr_tail()
                result = {
                    "ok": exit_code == 0 and bool(final_text or last_text),
                    "text": final_text or last_text,
                    "reason": reason,
                    "exit": exit_code,
                    "stderr": stderr,
                    "error": error_msg,
                    "session_id": session_id,
                }
                if (
                    exit_code != 0
                    and not (final_text or last_text)
                    and session_id
                    and "session" in stderr.lower()
                ):
                    # Stale mapping (deleted / incompatible session): retry once fresh.
                    self.state.drop_session(session_key)
                    session_id = None
                    restarted = True
                    continue
                break
            finally:
                self._procs.pop(umo, None)
                await proc.dispose()

        result["restarted"] = restarted
        return result

    async def _pump(self, umo: str, proc: dsh_runner.DshProcess, session_key: str):
        final_text = ""
        last_text = ""
        reason = None
        error_msg = ""
        progress_count = 0
        last_progress = 0.0
        interval = max(1, self._cfg_int("progress_interval_sec", 8))
        max_progress = max(0, self._cfg_int("progress_max", 8))
        want_progress = self._cfg_bool("progress", True)

        async for event in proc.events():
            kind = event.get("type")
            if kind == "session":
                session_id = str(event.get("sessionId") or "")
                cwd = str(event.get("cwd") or "")
                if session_id:
                    self.state.set_session(session_key, session_id, cwd or str(self._workspace() or ""))
                    self._runs[umo]["session"] = session_id
            elif kind == "tool_call":
                tool = str(event.get("tool") or "")
                run = self._runs.get(umo)
                if run is not None:
                    run["steps"] = int(run.get("steps") or 0) + 1
                    run["last_tool"] = qq_format.describe_tool(tool, event.get("input"))
                    if tool in ("write", "edit", "str_replace_editor"):
                        data = event.get("input")
                        target = (
                            data.get("file_path") or data.get("path")
                            if isinstance(data, dict)
                            else None
                        )
                        if isinstance(target, str) and target:
                            files = run.setdefault("files", [])
                            if target not in files:
                                files.append(target)
                if not want_progress or progress_count >= max_progress:
                    continue
                if tool in qq_format.QUIET_TOOLS:
                    continue
                now = time.monotonic()
                if now - last_progress < interval:
                    continue
                line = qq_format.describe_tool(tool, event.get("input"))
                if line:
                    await self._send(umo, line)
                    progress_count += 1
                    last_progress = now
            elif kind == "text":
                last_text += str(event.get("text") or "")
            elif kind == "status":
                if event.get("phase") == "turn_end":
                    reason = event.get("reason")
            elif kind == "final":
                final_text = str(event.get("text") or "")
            elif kind == "error":
                error_msg = str(event.get("message") or event.get("error") or "")

        return final_text, last_text, reason, error_msg

    # ---------------- delivery ----------------

    async def _deliver(self, umo: str, result: dict, full: bool) -> None:
        text = qq_format.prepare_for_qq(str(result.get("text") or ""))
        if not text:
            text = str(result.get("error") or "").strip()
        run = self._runs.get(umo) or {}
        run["ok"] = bool(result.get("ok"))
        duration = time.time() - run.get("started", time.time())
        elapsed = qq_format.format_duration(duration)
        steps = int(run.get("steps") or 0)
        files = [str(item) for item in (run.get("files") or [])]
        meta = []
        if steps:
            meta.append(f"{steps} 步")
        if files:
            meta.append(f"改动 {len(files)} 个文件")
        suffix = (" · " + " · ".join(meta)) if meta else ""

        prefix = "⚠️ 全盘放行 · " if full else ""
        if result.get("ok"):
            header = f"{prefix}✅ 完成（{elapsed}{suffix}）"
            if result.get("restarted"):
                header += "\n（原会话丢失，已开新会话）"
            reason = result.get("reason") or {}
            if isinstance(reason, dict) and reason.get("kind") == "length":
                header += "\n（达到长度上限）"
        else:
            header = f"{prefix}❌ 没跑完（{elapsed}{suffix}）"
            detail = text or qq_format.trim_one_line(str(result.get("stderr") or ""), 300)
            text = detail or "没有拿到输出。"
            if "MISSING_CREDENTIAL" in str(result.get("stderr") or ""):
                text = (
                    "DSH 没拿到 DeepSeek 凭据：把插件配置 auth_mode 改成 api_key 并填 api_key，"
                    "或确认 DSH 里已保存 key。"
                )
        if files:
            shown = "\n".join(f"· {Path(item).name}" for item in files[:3])
            more = f"\n…还有 {len(files) - 3} 个" if len(files) > 3 else ""
            header += f"\n📝 改动：{shown}{more}"

        limit = max(200, self._cfg_int("max_chars_per_message", 1000))
        file_threshold = max(limit, self._cfg_int("send_file_over_chars", 3000))

        await self._send(umo, header)

        if len(text) > file_threshold:
            path = self._save_output(umo, text)
            self._last_output[umo] = path
            await self._send(umo, text[:limit].rstrip() + "\n…（完整内容见文件）")
            sent = await self._send_file(umo, path)
            await self._send(
                umo,
                f"📄 全文已存：{path}" if not sent else f"📄 文件发出去了（{path}）",
            )
            return

        chunks = qq_format.number_chunks(qq_format.split_message(text, limit))
        for chunk in chunks:
            await self._send(umo, chunk)

    def _save_output(self, umo: str, text: str) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        tag = umo.replace(":", "_").replace("\\", "_").replace("/", "_")[-24:]
        path = self.out_dir / f"{stamp}-{tag}.md"
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            logger.warning(f"[dsh_remote] 写输出失败: {exc}")
        return path

    # ---------------- commands ----------------

    def _status_text(self, umo: str) -> str:
        workspace = self.state.workspace or self._cfg_str("workspace", "") or "未设置"
        lines = [f"🧭 工作区：{workspace}"]
        normal = self.state.session_for(umo)
        full = self.state.session_for(self._session_key(umo, True))
        if normal:
            lines.append(
                f"🧵 会话：{qq_format.short_session(normal.get('sessionId'))}"
                f"（{normal.get('cwd') or '?'}）"
            )
        else:
            lines.append("🧵 会话：还没开")
        if full:
            lines.append(f"⚠️ 全盘会话：{qq_format.short_session(full.get('sessionId'))}")
        run = self._runs.get(umo)
        if run:
            elapsed = qq_format.format_duration(time.time() - run["started"])
            bits = [f"⏳ 正在跑：{run['task']}（{elapsed}"]
            if run.get("pid"):
                bits.append(f"，pid {run['pid']}")
            lines.append("".join(bits) + "）")
            steps = int(run.get("steps") or 0)
            last = run.get("last_tool") or ""
            if steps or last:
                lines.append(f"🔧 {steps} 步" + (f"，最近：{last}" if last else ""))
            if run.get("full"):
                lines.append("⚠️ 本次是全盘放行")
        else:
            lines.append("💤 空闲")
        if self._sem.locked():
            lines.append("📚 还有其他任务在跑")
        return "\n".join(lines)

    async def _stop(self, umo: str) -> None:
        proc = self._procs.get(umo)
        if proc is None:
            await self._send(umo, "现在没有在跑的任务。")
            return
        self._stopped.add(umo)
        await proc.kill()
        await self._send(umo, "🛑 已终止。")

    async def _workspace_command(self, umo: str, arg: str) -> None:
        arg = (arg or "").strip().strip('"').strip("'")
        if not arg:
            current = self.state.workspace or self._cfg_str("workspace", "")
            await self._send(
                umo,
                f"当前工作区：{current or '未设置'}\n设置：`/dsh workspace /已存在的/目录`",
            )
            return
        path, problem = self._validate_workspace(arg)
        if path is None:
            await self._send(umo, f"不行：{problem}")
            return
        self.state.set_workspace(str(path))
        await self._send(
            umo,
            f"✅ 工作区改成：{path}\n（之前的会话映射已清空，下一条 `/dsh` 开新会话）",
        )

    @staticmethod
    def _validate_workspace(raw: str) -> tuple[Path | None, str]:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            return None, "要给绝对路径，比如 /home/you/project 或 C:\\Users\\you\\project"
        try:
            resolved = path.resolve(strict=True)
        except FileNotFoundError:
            return None, "这个目录不存在"
        except OSError as exc:
            return None, f"读不了这个路径（{exc}）"
        if not resolved.is_dir():
            return None, "这不是目录"
        if resolved.parent == resolved:
            return None, "不能用根目录"
        low = str(resolved).lower()
        for bad in _forbidden_roots():
            if low == bad or low.startswith(bad + os.sep):
                return None, "系统目录不行，换一个"
        return resolved, ""

    # ---------------- audit / lifecycle ----------------

    def _audit(self, **fields) -> None:
        record = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), **fields}
        try:
            with (self.data_dir / "audit.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning(f"[dsh_remote] 审计写入失败: {exc}")

    async def terminate(self):
        logger.info("[dsh_remote] terminate: 清理在跑的任务")
        for job in list(self._tasks):
            job.cancel()
        for proc in list(self._procs.values()):
            try:
                await proc.kill()
            except Exception:  # noqa: BLE001
                pass
        self._procs.clear()
        self._runs.clear()
