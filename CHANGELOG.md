# Changelog

## 1.0.0 — 2026-11-29

首个版本。

- `/dsh <任务>` 在 QQ 里遥控本机 DeepSeek Harness 的 headless CLI
- 每条 QQ 会话映射一条 DSH 会话，支持续聊；`/dsh --full` 使用独立的全盘会话
- 默认 `workspace-write` + 无人审批，`--full` 单次 `danger-full-access` 并写审计
- 进度节流、长文分条 / 落盘发文件、`/dsh stop` 杀进程树、超时与插件重载清理
- 白名单、群白名单、冷却、每小时上限
- 自动探测 node 与 DSH CLI；支持复用已保存的 DeepSeek 凭据
