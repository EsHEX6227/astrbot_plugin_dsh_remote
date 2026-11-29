# DSH 远程控制（astrbot_plugin_dsh_remote）

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.23-6A5ACD)
![DSH](https://img.shields.io/badge/DeepSeek%20Harness-0.2.x-4B6BFB)

在 QQ 里用 `/dsh` 遥控本机的 **DeepSeek Harness** 干活：收任务 → 起一个
`dsh --profile headless` 子进程 → 把进度和结果发回同一个 QQ 会话。

> Drive your local DeepSeek Harness from QQ. Reply commands via an AstrBot plugin,
> execute them with the official `dsh` headless CLI, stream progress back.

- **真·本机执行**：直接调用官方 CLI，和你在终端里跑 `dsh` 是同一条链路，不是另造一个 Agent。
- **默认收着**：只能写工作区（`workspace-write`），要动工作区外的东西得显式 `/dsh --full`，并记审计。
- **能续聊**：每条 QQ 会话（私聊/群各自）映射一条 DSH 会话，追问不用重复上下文。
- **不刷屏**：进度按间隔节流；长结果分条，再长就落盘发文件。
- **停得掉**：`/dsh stop` 杀进程树，超时自动终止，插件重载时 `terminate()` 清理。

## 工作原理

```
QQ 消息 /dsh <任务>
  → AstrBot 插件（鉴权、限流、会话映射）
  → node <dsh>/lib/bin.js --profile headless --patch overlay.yml --json [--session-id X] -
       cwd = 工作区，任务走 stdin
  → NDJSON 事件（session / status / tool_call / text / final / error）
  → 节流进度 + 结果分条 / 长文落盘 → QQ
```

插件会生成一个补丁层 `overlay.yml`，负责三件事：

1. 审批策略 `never`（headless 里没人能点“允许”）；
2. `permission.defaultPreset`：普通任务 `workspace-never`，`--full` 时 `danger-full-access`；
3. 按 `auth_mode` 决定是否恢复 DSH 的凭据库（默认复用已保存的 `DEEPSEEK_API_KEY`）。

## 要求

- AstrBot `>= 4.23, < 5`
- 本机已安装 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) 的 CLI：`dsh --version` 能跑
- Node.js 22+
- 插件本身零第三方依赖

## 安装

**方式一：插件市场**（推荐）
AstrBot 后台 → 插件 → 安装，搜索 `astrbot_plugin_dsh_remote`。

**方式二：手动**
把整个仓库放到 `AstrBot/data/plugins/astrbot_plugin_dsh_remote/`，重启 AstrBot 或在插件页重载。

首次使用前，在插件配置里填 `allowed_user_ids`（你的 QQ 号），然后在 QQ 里：

```
/dsh workspace C:\Users\you\project      # 或 /home/you/project
/dsh 看一下这个项目在做什么
```

## 命令

| 命令 | 行为 |
|---|---|
| `/dsh <任务>` | 在当前映射会话执行；没有就新建 |
| `/dsh --full <任务>` | 本次以 `danger-full-access` 跑，写审计 |
| `/dsh new [任务]` | 丢掉当前会话，开新的 |
| `/dsh status` | 工作区、会话、是否在跑 |
| `/dsh tasks` | 最近几个任务（耗时、步数、成败） |
| `/dsh stop` | 终止正在跑的任务（杀进程树） |
| `/dsh workspace [路径]` | 查看/切换工作区（切换会清空会话映射） |
| `/dsh log` | 最近一次长输出的文件路径 |
| `/dsh help` | 说明 |

## 两种控制方式

`control_mode` 决定“谁来判断这句话要不要干活、以及怎么转述给 DSH”。

### persona（默认，推荐）：郁洁代述

消息先进郁洁的人格会话，她先理解、判断难度，再把任务**重写**成工单，通过工具交给 DSH：

| 工具 | 用途 |
|---|---|
| `dsh_delegate(task_brief, full)` | 提交工单（目标、背景、动作、路径、约束、验收） |
| `dsh_send_file(path)` | 发文件 |
| `dsh_find_file(query)` | 找文件 |
| `dsh_status()` / `dsh_stop()` | 查看 / 终止 |

- 闲聊、情绪、评价：她不动工具，照常聊。
- 发文件 / 找文件：她直接调对应工具，不占用 DSH。
- 其余任务：她重写工单后再 `dsh_delegate`，只回执任务号，结果异步发回。
- 工具规则由插件在每次请求末尾临时注入，不改你的人格提示词，也不破坏前缀缓存。

适合给 Agent 操控单独开一个会话 + 一个专用工作区，让她的上下文只装这件事。

### rule：插件规则分流

插件不经过大模型，用关键词/路径/常识直接分流：

不必每次都打 `/dsh`。在私聊里直接说人话，插件会先做一次**不用模型的难度判断**：

| 你发的 | 处理 |
|---|---|
| 「把 report.pdf 发我」「发我桌面那个截图」 | 本地找文件并直接发，不占用 DSH |
| 「找一下 config.yaml」「有没有 xxx 文件」 | 本地按文件名搜索，列出路径与大小 |
| 「帮我改一下登录接口」「把这个目录清理一下」 | 交给 DSH，带会话续聊 |
| 「在吗」「晚安」 | 不拦，正常交给郁洁的人格回复 |

- `nlp_mode`：`auto`（默认，只把明显是干活的话交给 DSH）/ `all`（除基础文件操作外全交 DSH）/ `off`（只认 `/dsh`）。
- `nlp_scope`：默认只在私聊生效；群里仍用 `/dsh`（或先唤醒机器人）。
- 找文件范围由 `file_search_roots` 控制，默认工作区 + 桌面/下载/文档，带时间预算。

## 任务反馈

一次任务在 QQ 里大致长这样：

```
🛰 收到，交给 DSH 了
🧭 工作区：C:\work\app
🧵 会话：3da472f6
#231700

🔧 读文件：src/login.ts
🔧 改文件：src/login.ts
⏳ 还在跑（2 分 10 秒 · 6 步 · 最近：跑命令）

✅ 完成（3 分 42 秒 · 9 步 · 改动 2 个文件）
📝 改动：login.ts、auth.test.ts
（正文…）
```

- 回执带任务号（`#231700`）与会话短码，方便对账。
- 进度按 `progress_interval_sec` 节流；长时间没动作时按 `heartbeat_sec` 报一次心跳。
- 结束时给出耗时、步数、改动文件；`/dsh tasks` 可回看最近 10 个任务。
- 长答案分条发送，超阈值落盘为 `.md` 并作为文件发出。

## 配置

常用项（完整见 `_conf_schema.json`）：

| 键 | 默认 | 说明 |
|---|---|---|
| `allowed_user_ids` | `[]` | **必填**，允许下指令的 QQ 号 |
| `workspace` | `""` | DSH 工作区；留空则用 `/dsh workspace` 设置 |
| `control_mode` | `persona` | `persona` 人格代述 / `rule` 插件规则分流 |
| `nlp_mode` | `auto` | 仅 `rule` 模式：`off` / `auto` / `all` |
| `nlp_scope` | `private` | `private` 只私聊；`all` 群里也生效 |
| `file_search_roots` | `[]` | 找文件范围；`{workspace}` 代表工作区 |
| `heartbeat_sec` | `90` | 长任务心跳间隔 |
| `group_whitelist` | `[]` | 留空 = 白名单用户在任意群可用 |
| `node_path` / `dsh_bin` | `""` | 留空自动探测 |
| `dsh_home` | `""` | 留空用 `~/.dsh` |
| `auth_mode` | `saved` | `saved` 复用 DSH 已存 key；`api_key` 用配置里的 key |
| `allow_full_access` | `true` | 是否允许 `/dsh --full` |
| `task_timeout_sec` | `1800` | 单任务超时 |
| `max_concurrent` | `2` | 全局并发 |
| `cooldown_sec` / `hourly_limit` | `3` / `20` | 防刷与防跑飞 |
| `progress_interval_sec` / `progress_max` | `8` / `8` | 进度节流 |
| `max_chars_per_message` / `send_file_over_chars` | `1000` / `3000` | 分条与发文件阈值 |

## 权限与安全

- **默认**：`workspace-write` + 审批 `never`。DSH 能读写工作区、跑命令、联网；**写**工作区外会被沙箱拒绝。
- **`/dsh --full <任务>`**：本次切 `danger-full-access`，整机可写；每次写 `audit.jsonl`（时间、QQ、工作区、会话、任务前 200 字）。
- **只认白名单**：非 `allowed_user_ids` 里的 QQ 一律不执行；名单为空时谁都不执行。
- **注意**：DSH 的沙箱只约束文件写入，不限制读取、进程和网络。`--full` 主要解锁的是“写”。
- **API key** 只通过环境变量传给子进程，不写状态文件、不进日志。
- 建议把机器人账号与日常 QQ 分开，并给 `hourly_limit` 留个保守值。

## 会话与数据

- 状态：`AstrBot/data/plugin_data/astrbot_plugin_dsh_remote/state.json`（工作区 + QQ→DSH 会话映射）。
- 长输出：同目录 `out/*.md`；全盘放行审计：`audit.jsonl`。
- DSH 在会话创建时就固定了沙箱策略，不能中途升级，所以 `/dsh --full` 使用**单独一条会话**（`#full` 槽位），和普通任务互不影响；`/dsh new` 两个槽位一起清空。
- DSH 会话落在 `dsh_home/sessions/--<工作区路径>--/<sessionId>/`。QQ 任务会出现在 DSH 的会话历史里，但不是你正在用的那条 GUI 会话——headless 认领不了 web 预设的会话。

## 排障

| 现象 | 处理 |
|---|---|
| 只回“还没配置 allowed_user_ids” | 去插件配置填你的 QQ 号 |
| 「还没设工作区」 | `/dsh workspace <已存在的目录>` |
| 「找不到 node / DSH CLI」 | 填 `node_path` / `dsh_bin`，或确认 `npm i -g @deepseek-ai/dsh` |
| 结果被沙箱拒绝 | 正常；工作区外写入需要 `/dsh --full` |
| 「DSH 没拿到 DeepSeek 凭据」 | 改 `auth_mode=api_key` 并填 key，或确认 DSH 里已保存 |
| 会话丢了 | `/dsh new`；插件检测到旧会话目录不存在会自动重开 |
| 一直排队 | 有别的任务在跑，`/dsh status` 看，`/dsh stop` 停 |

## 开发

```bash
python tests/selfcheck.py     # 离线自检：命令解析、分条、状态、补丁、路径
python tests/local_run.py     # 本机端到端（需要 dsh、node 与 AstrBot 环境）
```

`tests/local_run.py` 会在临时目录里真跑几条 DSH 任务，用假事件驱动命令层，
覆盖鉴权、沙箱拒绝、`--full` 成功、会话续用与 `/dsh stop`。

## License

[MIT](LICENSE) © 2026 EsHEX6227
