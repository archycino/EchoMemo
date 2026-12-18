# 跟着沙悟净读三版行囊清单

这是一套用《西游记》人物编写的示例记忆。你可以在工作台里沿着关系翻阅，也可以直接点下面的文件。**只读这三篇，就能弄清一条安排怎样保留旧版本。**

Windows 版首次绑定个人角色时会安装独立的示例库。在工作台顶栏选择「沙悟净（示例）」，进入「阅读」，搜索“行囊”。切换只影响当前窗口，聊天仍使用原先的角色。体验完在顶栏切回即可。

## 先找答案，再找原因

1. 打开[现行行囊总目与两头配重表（第三版）](Memory/04_Luggage/现行行囊总目与两头配重表（第三版）.md)，看「贴身与单列」。通关文牒继续贴身保管。为什么说“继续”？
2. 在正文下方「记忆脉络」沿“更新了”打开[平顶山后行囊改制方案（第二版）](Memory/04_Luggage/平顶山后行囊改制方案（第二版）.md)。平顶山遇险后，沙悟净把文牒从筐里取出，改用双层油纸内囊贴身收存。
3. 再往前读[初出流沙河行囊分装法（第一版）](Memory/04_Luggage/初出流沙河行囊分装法（第一版）.md)。当时文牒放在东筐，雨天还险些受潮。旧版能说明当年的处境，今天的做法要回第三版核对。

**怎样读文件开头的字段？** `id` 是这篇记忆的编号。第三版的 `updates` 写着 `lug_inventory_v2`，表示“本篇更新了第二版”。第二版的 `caused_by` 指向遇险经历，可以顺着它查事情为何发生。`topics` 列出本文所属的主题，第三版同时属于两个主题，改动只需保存一份。

还可以到「召回 → 唤醒设置」预览。第三版设为概要常驻，第二版需要时再读。如果要看具体数量，按第三版末尾的提示打开[行囊器物明细底账](Vault/账册/行囊器物明细底账.md)。这是随附的参考资料，和记忆正文分开保存。

## 示例里有哪些材料

`Memory/` 里有 **16 个主题和 48 篇详细记忆**，`Vault/` 另有 **3 份参考资料**。示例库不参与跨角色共享。下面列出适合对照原文件查看的字段。

## 展示覆盖范围

- **两种层级与五类目录**：`00_Topics/` 主题层，以及 `01_Profiles/`（人物与自我细则）、`02_Notes/`（经验与法门）、`03_Journal/`（按月分卷日记）、`04_Luggage/`（自定义目录：行囊与庶务管理）。
- **全部 8 种内置主题模块**：`persona`、`rule`、`profile`、`schedule`（含未来计划日期）、`project`、`domain`、`timeline`、`general`，每个主题均包含对应动态标题以自动提取当前态势（`snapshot`）。
- **四种生命周期（`status`）**：`active`、`paused`、`completed`、`archived`，在主题与明细两层均有自然用例。
- **三类常驻档位（`pinned`）**：`core`（3 篇核心主题 + 1 篇明细铁律）、`pinned`（4 篇人物与进程主题 + 3 篇常驻细则）、`false`（动态热度展开主题、折叠名录主题、近期窗口明细与按需检索明细）。
- **五档重要度（1–5）** 与 **一对一 / 一对多主题挂载**。
- **五种明确标注的关系和一种正文链接**：`updates`（含三版行囊之间的两次更新与多条局部更新）、`extends`、`derives`、`caused_by`、`succeeds_topic`（主题退役承接）、以及正文 `[[node_id|标题]]` 内部双链。
- **扩展能力**：日期区间（`YYYY-MM-DD..YYYY-MM-DD`）、唤醒关键词（`glossary_terms`，取自 `keywords`）、外部笔记引用（`note_refs` 与正文 `Obsidian：[[...]]`）。

## 导入方式

用 Windows 包安装时按[部署指南](../../DEPLOY.md#首次安装)首次绑定即可。按推荐布局，原稿在 `Program/examples/shawujing/`，运行库在 `Data/demo/shawujing/`，以后试用产生的改动留在这里。

以下命令在源码仓 `Program/` 下执行，仅用于首次建立演示库。若已有 `../Data/demo/shawujing/config.toml`，直接使用这份配置。随包原稿只作导入来源。

```powershell
uv run --locked echomemo init --from-markdown examples/shawujing/Memory --home ../Data --env demo --profile shawujing --name "沙悟净（示例）"
```

从源码手动导入后，把 `examples/shawujing/Vault/` 复制到 `../Data/demo/shawujing/Vault/`，再把 [settings.toml](settings.toml) 的字段合入 `../Data/demo/shawujing/config.toml`，即可启用外部参考资料、核心排序、动态展开和行囊目录设置。已有表只补缺少的字段。
