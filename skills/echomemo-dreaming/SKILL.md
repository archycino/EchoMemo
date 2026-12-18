---
name: echomemo-dreaming
description: 用户明确请你整理或系统回顾 EchoMemo 记忆时使用。询问某件往事或讨论机制时无需启动。
---

# EchoMemo 记忆整理

每次开始先调用 `memory_manage(action="dream_digest")`，续接上轮时可带 `recent_rounds=1`。读取当前角色的 `skill.text`，按本次请求和这份指南执行。实际修改时用 `change` 标明同一轮和各个事项。只登记本轮确实核实的本库篇目。调用 `dream_finish` 时，`guide_version` 沿用本轮 `skill.version`，`processed` 填篇目编号到最终 `content_hash` 的映射。没有可登记的篇目就跳过。

用户只要求查看、讨论或演练时不修改记忆、不登记完成进度。若响应没有完整指南，请检查服务版本或连接，先不要改动记忆。不要沿用上次缓存的指南。
