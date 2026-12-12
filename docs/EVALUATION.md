# 专项回归与对照

[项目首页](../README.md) · [记忆工具](MCP.md)

从仓根运行，使用 `uv sync --locked --python 3.12` 准备的虚拟环境。下文 `python` 表示该环境的解释器。评测资料和输出目录放在仓外。先区分工具提供了什么、宿主送到了什么、助手实际做了什么。

## 安装与角色隔离

在临时数据根运行 `python -m pytest tests/test_portable.py tests/test_launcher.py tests/test_panel_actions.py`。核对首次绑定装好独立示例，旧双角色后台能用无参数入口打开，首次部署登记不同层级、环境的库和指定的外部旧库。重启时读取已有清单。用两套固定 MCP 参数并行写入同名原文，再分别查读和检查落盘位置。错误的库 ID 必须被拒绝。

在 `web/` 运行 `npm run build` 和 `npx playwright test profiles.spec.mjs`。只传主配置启动，在同一页面切到沙悟净，核对 64 篇记忆。从示例页新建角色，确认落在 `profiles/`。另一窗口手动接入已有库后，原窗口应看到它并保留当前选择。

## 文本搬移和读写

写入中断专项运行 `python -m pytest tests/test_interrupted_writes.py tests/test_writer_recovery.py tests/test_history.py tests/test_trash.py`。先核对普通追加和重开，再让编辑器在移开原文前、原位置空出后分别保存。既查磁盘上的每个版本，也查最后的索引、历史、事务号和重试收据。测试批量中断时，分别验证自动续写和手动停止，确认前一篇不会被重复修改，后一篇不会在停止后补写。

文本可携带性是独立验收项。运行 `python -m pytest tests/test_import_text.py tests/test_rebuild_text.py tests/test_text_window.py`。断开源目录，仅凭 Markdown 在新位置还原原文字节、编号、挂载顺序和有向边，再查读。检查缺失、损坏和未知数据库以及切换失败。入口在 `import_text.py`、`rebuild_text.py` 和 `text_window.py`，解析和索引仍走主流程。

日常测试沿用沙悟净，候选包在独立的沙悟净副本上验收。解压源码包后，用已安装候选 wheel 的 Python 运行 `python -m pytest tests/test_import_text.py -k shawujing`，核对 64 篇、主题挂载、行囊更新链和外部参考。

折岸是固定问题和大目录的专项回归数据。用同一环境在解压目录运行 `python -m pytest tests/test_fold_fixture.py` 和 `python scripts/check_lookup.py`。这样能发现仓库有、源码包遗漏的折岸样例。样例只随源码包交付。

查阅回归运行 `python -X utf8 scripts/check_lookup.py --lookup-only`。临时折岸 C 库通过真实 stdio 检查主题、成员、按词查找、按编号打开、参数纠错和 360 篇分页，逐个比对源文件编号。省略该选项还会在临时库写一篇并重连复问，分页共 361 篇。

主动记录按[折岸复问方法](../examples/fold/主动回忆.md#没有说记住时会不会写)验收。分别看宿主加载的规则、助手有无调用、文件实际变化和新会话采用的依据。完整与精简规则共用 `installer.py` 的记录指引。MCP 初始化说明也提示主动记录和禁写。助手决定何时写，服务不读取整段对话代做判断。

记录与管理回归运行 `python -m pytest tests/test_trash.py tests/test_mcp_service.py tests/test_manage.py tests/test_writer_recovery.py tests/test_panel_actions.py tests/test_sharing.py`。先核落盘和重开后的查询，再用真实宿主换会话复问。分别留存未调用、被拒后重试、实际采用和遗漏。核共享时要从接收方再查一次。工作台和普通写入共用 `share_changes.py` 的受众计算。

当前后台路径为 v10。涉及提交语义或权限的变更要检查新客户端连旧后台时能否在执行前停止。升级同时重启后台与 MCP，重装实际使用的完整或精简宿主规则。MCP 创建主题传 `folder="00_Topics"`。内部文件类型和工作台表单仍有 `layer`。

### 查阅指引与回归

- 运行 `python -m pytest tests/test_installer_cli.py`。两种安装方式共用 `installer.py` 的唤醒、回忆、记录和共享规则。检查旧块替换、切换 `--boot-only`、重复安装和卸载，逐字节核对块外内容。另在新聊天和上下文压缩后核对规则是否各送达一份、助手是否在回复前直接唤醒。记下首次未收到工具和重试的区别。
- 工具参数由契约和 MCP 说明维护。按大意查本库直接传 `method="vector"`，由当次调用报告结果。用 `tests/test_vector_settings.py::test_live_role_switches_without_reconnect` 在同一连接模拟开关变化、超时和恢复，分清调用失败与查询成功但没有命中。修改 Boot 正文时检查 `briefing.py` 的渲染版本、离线缓存和工作台预览。保留用户开场白和 Core 原文。
- 运行 `python -X utf8 scripts/fold_role_check.py <新的输出目录>`，分开看安装规则和三期 Boot。旧示例 Core 也曾包含工具导航，复现实验时记录模板、Core 和宿主实际收到的内容。
- 自主评测从用户原话开始。分开记录是否唤醒、首次列出工具、收到候选编号、打开正确原文和答对。只看总分会把漏启动、没发现工具、读错和判断错混在一起。问到查全时还要核对各来源的续页和宿主截短。
- 位置对照用同题同轮。全样本保留未调用，另报双方都启动的子集。总 Token 含缓存，未缓存输入单列。题目改写和重复运行不能当作新经历。

验收使用临时目录，保留必要的结果记录，及时清理废弃的演练库、客户端副本和测试环境。

## 检索基准

在 PowerShell 中先设置 `$local = '../EchoMemoLocal'`。

```powershell
$case = Join-Path $local dev/benchmark-input
uv run python scripts/make_benchmark_fixture.py $case
uv run python scripts/verify_m1.py $case
uv run python scripts/verify_m2.py $case --samples 3
uv run python scripts/eval_recall_benchmark.py freeze $case "$case/questions.json" "$case/freeze.json"
uv run python scripts/eval_recall_benchmark.py run $case "$case/freeze.json" "$case/report.json" "$case/host-packet.json"
```

真实评测的 `host-packet.json` 含证据正文，所有产物都应留在仓外。提交或打包前，确认文件清单里没有真实评测数据。虚构评测验证方法，结果不能代表个人记忆的召回质量。

## 线索学习实验

使用[工作台的线索学习设置](WORKBENCH.md#线索学习)准备角色。

`web/ReadingPaths.tsx` 调用工作台的 `reading-paths` 和 `reading-paths/save`。角色和配置指纹沿用面板校验，设置另用 revision 防止旧窗口覆盖。MCP 在线和离线路径共用 `src/echomemo/reading_store.py`，算法在 `src/echomemo/reading_paths.py`。关闭时不学习。角色复制不带这份实验数据库，整目录备份会包含它。

`.venv/Scripts/python scripts/eval_reading_paths.py result.json` 在临时折岸 C 副本比较八组策略。安装 Codex CLI 后可运行 `.venv/Scripts/python scripts/probe_reading_paths.py --minimum 2 --out probe.json` 验证固定动作和恢复。两条命令请指定新输出文件。专用探针使用自己的临时接口，实际面板到 MCP 的联测见 `tests/test_mcp_service.py::test_panel_controls_real_mcp_reading_paths`，算法测试见 `tests/test_reading_paths.py`，浏览器操作见 `web/panel.spec.mjs`。运行这些验证不会开启正式角色的开关。

验证线索学习时，给每个问题复制同一份训练结束后的角色库，保留库身份和学习状态。普通角色复制会跳过学习库。每题单独运行，避免答案影响下一题。核对 `memory_read` 返回的 `previously_read_after` 和 `reading_hint` 是否一起出现，再查宿主实际收到什么、随后打开哪篇、回答依据在哪。唤醒和目录也可能先给过标题。仅看到建议不能算采用，采用后也要和关闭组比较。普通查阅回归、固定动作和自主追读分开记录。

启用期间，带 `_meta.threadId` 的调用若标明非 `active` 的 `_meta.echomemoPurpose`，或调用了 `dream_*` 管理动作，该聊天此后停止学习和推荐。此前已经学到的内容保留。做普通验收或整理时，建议事先关闭。专项开关对照需要用隔离副本，否则标成验收会连建议一起停掉。

## 可选向量检索的隔离对照

`scripts/eval_semantic.py` 在临时目录生成八篇虚构短文，比较字面和向量匹配。两者从 `indexer.search_fields` 取标题、关键词、摘要、动态快照、章节标题和 Markdown 正文，在 `Scorer.recall` 共用后续流程。默认只展示发送范围。确认目的地后加 `--send-fiction` 才会请求。需要密钥时用 `--key` 交互输入。不要把密钥放在地址或命令行中。

```powershell
python scripts/eval_semantic.py https://example.invalid/v1/embeddings MODEL
python -m pytest tests/test_semantic_trial.py tests/test_shared_query.py
```

替换为自备兼容端点和模型。回环地址允许 HTTP。可用 `--prefix` 设置模型需要的查询指令。结果列出前五、首篇和直接更新的实际回读、请求次数、时间及服务提供的用量。无用量时记为未知。固定动作只检验材料能否找到。模型由外部服务提供，项目不安装模型。

角色监听启动和本地索引修订变化时，`vector_settings.Updates` 在后台合并更新。各进程通过同一个更新锁串行建库，查询不取该锁。首次建库、手动重建、后台补齐都允许期间继续编辑，保留完成的快照。后台可等待较长的建库，停止监听时退出排队。固定语料试验的整轮一致性检查留在 Trial。已发布索引按文件版本复用。通常只比对本地修订号，落后时才按 SQLite 中的路径和内容哈希排除过期向量，并返回 `vector_notice`。验收应在阻塞文档编码期间实际查另一个问题，另验撤权、失败、停机改文和手动重建。

正式入口见 `service.py`、`vector_settings.py` 和 `vectors.py`。试验脚本复用向量索引。其 Trial 适配器保留早期失败后改查字面的行为，固定动作和副本内分页只用于历史对照。正式入口在向量失败时返回错误，不自动改查。产品配置与失败处理见 `tests/test_vector_settings.py`，工作台见 `web/RecallSettings.tsx` 和 `web/RecallLab.tsx`。

核对向量授权时，用临时角色和模拟接口分别检查保存前失败、保存后索引超时、换模型和关闭时旧缓存被占用。对照磁盘上的授权、工作台状态及模拟接口实际收到的批次。用 `tests/test_atomic.py` 检查刷新到磁盘失败时保留旧文件，用 `web/vector-settings.spec.mjs` 检查丢失回执后只重读配置。

## 发布文件核对

Windows ZIP 与源码包共用 [MANIFEST.in](../MANIFEST.in) 中的沙悟净清单。增删公开文件时同步维护清单，每行一个文件，日记日期后的空格用 `?` 表示。折岸评测材料另列，只进源码包。引擎收录 `src/echomemo/` 顶层 Python 模块。工作台资源范围在 [pyproject.toml](../pyproject.toml) 中，新增资源类型或调整构建文件名时一并核对。

先在 `web/` 运行 `npm run build`。用 `tests/test_windows_bundle.py` 检查误放的角色、记忆、缓存、日志和数据库文件，保留 Python 的 `LICENSE.sqlite.txt`。从同一工作树构建到仓外新目录，核对源码包、wheel 和 Windows ZIP 的清单与原件。Windows 脚本在生成校验文件前复查 ZIP 条目。文件名检查无法判断公开文件的正文是否适合分享，发布前仍需审阅实际改动。
