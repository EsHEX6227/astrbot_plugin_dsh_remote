# Changelog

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
