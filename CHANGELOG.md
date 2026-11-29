# Changelog

## 1.2.1 — 2026-11-30

- 新增 `/dsh sessions`：查看已映射的 DSH 会话（普通 / 全盘、短码、工作区）。
- 工具说明注入放宽到私聊：即使发送者校验没通过，也会让郁洁知道 DSH 工具存在。
- 新增请求级诊断：若某次 LLM 请求里没有 `dsh_delegate`，会在日志里打 warning，便于排查插件过滤。

## 1.2.0 — 2026-11-29

- **人格代述模式（默认）**：不再由插件规则直接转发原话。郁洁先接住这句话，判断难度，
  再把要做的事重写成工单（目标/背景/动作/路径/约束/验收），通过工具 `dsh_delegate` 交给 DSH；
  她只回执任务号，结果异步发回。发文件/找文件用 `dsh_send_file` / `dsh_find_file`，闲聊不动工具。
- 新增 LLM 工具：`dsh_delegate`、`dsh_send_file`、`dsh_find_file`、`dsh_status`、`dsh_stop`。
- 通过 `on_llm_request` 临时注入工具使用规则，不写死人格提示词、不破坏前缀缓存。
- 新增 `control_mode`：`persona`（默认，人格代述）/ `rule`（旧的规则分流）。
- 推荐给「操控 Agent」单独一个会话和一个专用工作区。

## 1.1.0 — 2026-11-29

- **自然语言**：不必先打 `/dsh`。私聊里直接说要求，插件先做不用模型的难度判断：
  发文件 / 找文件这类基础操作本地处理，其余交给 DSH；闲聊不拦，继续走人格。
- **本地文件能力**：按路径直接发文件；按名字搜索（工作区 + 桌面/下载/文档，带时间预算），
  多个候选时列路径让用户选。
- **任务反馈**：
  - 回执带任务号 `#HHMMSS` 与会话短码；
  - 长任务按 `heartbeat_sec` 报心跳，`/dsh status` 显示步数与最近动作；
  - 结束卡片带耗时、步数、改动文件；
  - 新增 `/dsh tasks` 回看最近 10 个任务。
- 新增配置：`nlp_mode`、`nlp_scope`、`file_search_roots`、`heartbeat_sec`。

## 1.0.0 — 2026-11-29

首个版本。

- `/dsh <任务>` 在 QQ 里遥控本机 DeepSeek Harness 的 headless CLI
- 每条 QQ 会话映射一条 DSH 会话，支持续聊；`/dsh --full` 使用独立的全盘会话
- 默认 `workspace-write` + 无人审批，`--full` 单次 `danger-full-access` 并写审计
- 进度节流、长文分条 / 落盘发文件、`/dsh stop` 杀进程树、超时与插件重载清理
- 白名单、群白名单、冷却、每小时上限
- 自动探测 node 与 DSH CLI；支持复用已保存的 DeepSeek 凭据
