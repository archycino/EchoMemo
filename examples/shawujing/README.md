# 沙悟净（示例）— EchoMemo 完整记忆范本

本目录提供一份以《西游记》沙悟净为视角的公开示例记忆库，共 **64 篇记忆**（16 个主题 + 48 篇明细）与 **3 份外部参考资料（`Vault/`）**，用于完整展示 EchoMemo 的核心设计与日常用法（不含跨角色共享）。

## 展示覆盖范围

- **两种层级与五类目录**：`00_Topics/` 主题层，以及 `01_Profiles/`（人物与自我细则）、`02_Notes/`（经验与法门）、`03_Journal/`（按月分卷日记）、`04_Luggage/`（自定义目录：行囊与庶务管理）。
- **全部 8 种内置主题模块**：`persona`、`rule`、`profile`、`schedule`（含未来计划日期）、`project`、`domain`、`timeline`、`general`，每个主题均包含对应动态标题以自动提取当前态势（`snapshot`）。
- **四种生命周期（`status`）**：`active`、`paused`、`completed`、`archived`，在主题与明细两层均有自然用例。
- **三类常驻档位（`pinned`）**：`core`（3 篇核心主题 + 1 篇明细铁律）、`pinned`（4 篇人物与进程主题 + 3 篇常驻细则）、`false`（动态热度展开主题、折叠名录主题、近期窗口明细与按需检索明细）。
- **五档重要度（1–5）** 与 **一对一 / 一对多主题挂载**。
- **全部 6 种有向关系边**：`updates`（含 三版行囊之间的两次更新与多条局部更新）、`extends`、`derives`、`caused_by`、`succeeds_topic`（主题退役承接）、以及正文 `[[node_id|标题]]` 内部双链。
- **扩展能力**：日期区间（`YYYY-MM-DD..YYYY-MM-DD`）、词条绑定（`glossary_terms`）、外部笔记引用（`note_refs` 与正文 `Obsidian：[[...]]`）。

## 导入方式

Windows 安装包首次绑定个人角色时，会在同一数据根的 `demo/shawujing/` 下安装独立示例。直接从工作台顶栏切换即可，聊天的 MCP 连接保持原样。日常使用保留这份运行库中的改动。安装说明见 [DEPLOY.md](../../DEPLOY.md)。

以下命令用于从源码首次建立演示库。若已有 `demo/shawujing/config.toml`，直接打开原库。随包原稿只作导入来源。

```powershell
uv run echomemo init --from-markdown examples/shawujing/Memory --home ../EchoMemoLocal --env demo --profile shawujing --name "沙悟净（示例）"
```

从源码手动导入后，把 `examples/shawujing/Vault/` 复制到新角色目录，把 [settings.toml](settings.toml) 的字段合入该角色的 `config.toml`，即可启用外部参考资料、核心排序、动态展开和行囊目录设置。已有表只补缺少的字段。
