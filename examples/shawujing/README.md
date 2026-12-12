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

这是随项目发布、用于日常开发测试的标准角色。公开原稿保存在本目录。测试时导入独立的演示库，在演示库里修改或写入记忆。若本机已有 `demo/shawujing/config.toml`，直接打开已有角色。以下为从源码仓库首次导入的命令；Windows 发行包按包根目录的 `DEPLOY.md` 操作。

```powershell
uv run echomemo init --from-markdown examples/shawujing/Memory --home ../EchoMemoLocal --env demo --profile shawujing --name "沙悟净（示例）"
```

如需启用随附的外部参考资料、核心排序与动态展开示范，可将 `examples/shawujing/Vault/` 复制到新角色目录下，并把下面的设置合入其 `config.toml`。已存在的表只补相应字段。

```toml
[memory]
timezone = "Asia/Shanghai"
vault_dir = "Vault"
core_order_ids = ["tpc_self", "tpc_character", "tpc_rules", "prf_safety_redlines"]
top_k_active_topics = 5
recent_window_days = 30
max_recent_items = 8

[folders."04_Luggage"]
id_prefix = "lug_"
half_life_days = 120.0
recency_amplitude = 0.20
monthly_archive = false
protect_shrink = true
```
