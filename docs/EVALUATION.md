# 从源码运行和验证 EchoMemo

这份说明给接手代码、复现问题或核对发布文件的人。只想在 Windows 上使用，请看[部署指南](../DEPLOY.md)。要了解为什么这样设计，先读[三版行囊的例子](../examples/shawujing/README.md)和[开发原则](../AGENTS.md)。

## 从源码运行

Windows 上日常使用可直接走[双击启动和托盘](#从源码双击启动)。下面的前台方式用于观察输出和调试。已有后台时，直接在顶栏切换到示例。需要独占端口调试时，先在托盘退出已有后台。

推荐把源码仓放在 `EchoMemo/Program/`，把日常角色放在同级的 `Data/`。在源码仓根目录 `Program/` 打开 PowerShell，执行下列命令。目录自定时按实际位置修改 `$cfg`。先用 `git rev-parse --show-toplevel`、`git status --short --branch` 确认位置和已有改动。准备好 uv 和 Python 3.12，执行下面的命令。

```powershell
uv sync --locked --python 3.12
$cfg = '../Data/demo/shawujing/config.toml'
Test-Path -LiteralPath $cfg -PathType Leaf
```

- **返回 `True`**，直接用这份现有配置。保留日常试用产生的改动。
- **返回 `False`**，先核对是否还有原库。首次使用且目录未占用时，按[示例导入说明](../examples/shawujing/README.md#导入方式)建库，补齐外部参考资料和角色设置。再确认配置文件存在。

```powershell
uv run --locked echomemo doctor --config $cfg
uv run --locked echomemo serve --config $cfg
```

第一条命令应显示所选角色及其实际路径。确认无误、同一工作台尚未启动时，再执行第二条命令。它会在前台运行。使用默认端口时，请在浏览器中打开 [本机工作台](http://127.0.0.1:9726/panel/)。若配置改过端口，用实际端口。同一工作台只启动一个后台。已有服务时先核对工作台的角色清单，在顶栏切到沙悟净即可。若清单已建立而角色还未登记，用「接入已有库」选择原配置。切换页面不会改变聊天绑定。要停止自己刚启动的前台服务，在原终端按 Ctrl+C。

**第一次核对**，先看顶栏角色，再找“行囊”，打开第三版，沿“更新了”回到第二版和第一版。这个检查覆盖了页面、查找和读原文。要证明助手也用到了这些材料，另按[聊天工具示例](MCP.md#从一次回忆开始)核对实际调用。

### 从源码双击启动

在 Windows x64 上，源码仓和解压安装包都把 `EchoMemo.exe` 放在 `Program/`。源码入口从本仓 `.venv/Scripts/` 调用 Python，工作台、托盘和命令共用同一套源文件。发布入口从 `deployment/current.txt` 选择 `app/<版本>/`。构建开关决定使用哪一种方式。发布脚本保持默认构建方式。

在源码仓根目录打开 PowerShell。首次准备需要 uv、Python 3.12 和 .NET Framework 4.x 的 C# 编译器。若工作台资源尚未生成，先在 `web/` 执行 `npm ci` 和 `npm run build`。

```powershell
uv sync --locked --python 3.12
.\scripts\build_windows_entry.ps1 -FromSource -OutputPath .\EchoMemo.exe
```

脚本会先核对虚拟环境是否从当前仓的 `src/echomemo/portable.py` 加载模块。在同一窗口设置以下路径，再使用[部署指南的 PowerShell 调用方式](../DEPLOY.md#powershell-调用方式)定义 `Invoke-EchoMemo`，保留这里的实际目录。

```powershell
$programDir = (Get-Location).Path
$root = Split-Path -Parent $programDir
$dataRoot = Join-Path $root 'Data'
$exe = Join-Path $programDir 'EchoMemo.exe'
```

首次使用按[首次安装第 3、4 步](../DEPLOY.md#首次安装)选择个人角色，核对已有配置或建库，绑定后[创建两个快捷方式](../DEPLOY.md#创建快捷方式)。两个图标都打开默认角色。切换到示例即可测试界面。需要接入聊天软件时再完成第 5、6 步。

修改 Python 后从托盘选择「退出 EchoMemo」，再双击快捷方式。修改工作台后在 `web/` 重新构建并刷新页面。更改 C# 或入口图标时先退出托盘，再重建 EXE。移仓或更换虚拟环境时重新核对可编辑安装、默认角色路径和两个快捷方式。`EchoMemo.exe` 与 `deployment/default.json` 留在本机，不提交到仓库。

用 `uv run --locked python -m pytest tests/test_windows_source_entry.py tests/test_windows_entry.py tests/test_startup_shortcut.py tests/test_launcher.py tests/test_portable.py` 覆盖两种入口、无窗口启动、托盘与绑定。实机验收时先用一个快捷方式启动，在工作台切到示例，再从另一个入口打开。核对默认角色、进程和端口，确认没有多启后台。

**托盘点击。** 在通知区域和隐藏图标面板分别核对。左键单击并等过系统双击间隔，菜单和任务栏都不应出现新窗口。左键双击只打开一次工作台。右键单击应在点击处旁边打开菜单，不增加独立的任务栏按钮。在缩放比例不同的屏幕上，重点检查首次打开和换屏后的第一次打开，确认菜单留在点击屏幕的工作区内。

## 从一次使用定位代码

聊天软件调用 MCP，工作台向同一个后台发请求。两条路都要确认目标库。Markdown 是原文，SQLite 存索引和运行记录。遇到“没有记住”时，先查助手有没有收到规则、有没有调用，再查写入回执、落盘原文和新聊天读到的内容。

| 要查的现象 | 先读哪个实现 | 怎样复现或验证 |
| --- | --- | --- |
| 工作台和聊天看到不同角色 | [首次登记与清单](../src/echomemo/role_registry.py) · [后台入口](../src/echomemo/launcher.py) | [安装与角色隔离](#安装与角色隔离) |
| 没唤醒，或唤醒后没有查证 | [规则](../src/echomemo/installer.py) · [简报](../src/echomemo/briefing.py) · [工具入口](../src/echomemo/mcp_server.py) | [查阅指引与回归](#查阅指引与回归) |
| 只能查到旧安排 | [索引](../src/echomemo/indexer.py) · [检索排序](../src/echomemo/scorer.py) · [工具服务](../src/echomemo/service.py) | [折岸固定样例](../examples/fold/README.md) · [检索基准](#检索基准) |
| 外部手改后不能保存，或中途断线 | [写入](../src/echomemo/writer.py) · [恢复](../src/echomemo/recovery.py) · [历史](../src/echomemo/history.py) | [文本搬移和读写](#文本搬移和读写) |
| 改动工作台、撤回或共享 | [前端](../web/) · [工作台接口](../src/echomemo/panel.py) | [工作台回归](WORKBENCH.md#开发与回归) |
| 检查可选功能或包内容 | [线索学习](#线索学习实验) · [向量检索](#可选向量检索的隔离对照) | [发布文件核对](#发布文件核对) |

## 选择验证范围

日常看界面沿用沙悟净。测试改写、删除、中断、共享和多角色时使用临时库。结果、日志与原文副本留在仓外。下面 `python` 表示已激活的项目虚拟环境解释器，未激活时在命令前加 `uv run --locked`。

| 目标 | 在哪里运行什么 | 通过意味着什么 |
| --- | --- | --- |
| 快速核对示例 | 仓根 `uv run --locked pytest -q tests/test_import_text.py -k shawujing` | 新库导入 64 篇，16 个主题，能读回三版行囊和外部引用 |
| 检查六个工具和写后重连 | 仓根 `uv run --locked python -X utf8 scripts/check_lookup.py` | 临时库里的固定调用能查到原文，保存后新进程能再读 |
| 引擎回归 | 仓根 `uv run --locked pytest -q` | 对照结果分别记录通过、失败和跳过项 |
| 修改界面后 | 用 Node.js 和 npm，在 `web/` 首次准备依赖用 `npm ci`，随后 `npm run build` 和 `npm test -- --workers=1` | 类型检查和构建生成 `src/echomemo/static/`，Playwright 用临时角色检查页面。默认使用本机 Chrome |
| 验证助手的实际判断 | 在目标聊天软件开新会话，按[首次安装第 6 步](../DEPLOY.md#首次安装)操作 | 逐项记录规则是否送达、实际查读、回答依据和遗漏。固定脚本无法代替这一步 |

至少保留一条普通用例和一条以前失败的用例。例如正常查到第三版，再查一个只有第二版能解释的原因。比较时保留未调用、退步和不确定的结果。查阅、写后复问和整理分别记录。

## 安装与角色隔离

在仓库根目录运行 `python -m pytest tests/test_portable.py tests/test_launcher.py tests/test_panel_actions.py`。这些用例自行建立临时数据目录。核对首次绑定装好独立示例，旧双角色后台能用无参数入口打开，首次部署登记不同层级、环境的库和指定的外部旧库。重启时读取已有清单。用两套固定 MCP 参数并行写入同名原文，再分别查读和检查落盘位置。错误的库 ID 必须被拒绝。

在 `web/` 运行 `npm run build` 和 `npx playwright test profiles.spec.mjs`。只传主配置启动，在同一页面切到沙悟净，核对 64 篇记忆。从示例页新建角色，确认落在 `profiles/`。另一窗口手动接入已有库后，原窗口应看到它并保留当前选择。

## 文本搬移和读写

用临时角色重放一次日常整理。给较早的日记补关键词，确认维护日刷新、事件日和唤醒里的近期顺序不变。检查同日、无事件日、未来日期和跨午夜建角。给已有多条关系的记忆按编号增加一条，精读新旧两端，预览撤回后在副本执行并逐字节比对。用旧格式的临时库验证升级。核对每个旧名称都能按完整关键词和片段找回，保留库标识与历史。用真实聊天软件验收时分别记录问题、实际查词、打开的原文和最终答复。只看检索名次无法判断是否答对。

写入中断专项运行 `python -m pytest tests/test_interrupted_writes.py tests/test_writer_recovery.py tests/test_history.py tests/test_trash.py`。先核对普通追加和重开，再让编辑器在移开原文前、原位置空出后分别保存。既查磁盘上的每个版本，也查最后的索引、历史、事务号和重试收据。测试批量中断时，分别验证自动续写和手动停止，确认前一篇不会被重复修改，后一篇不会在停止后补写。

文本可携带性是独立验收项。运行 `python -m pytest tests/test_import_text.py tests/test_rebuild_text.py tests/test_text_window.py`。断开源目录，仅凭 Markdown 在新位置还原原文字节、编号、挂载顺序和有向边，再查读。检查缺失、损坏和未知数据库以及切换失败。入口在 `import_text.py`、`rebuild_text.py` 和 `text_window.py`，解析和索引仍走主流程。

日常测试沿用沙悟净，候选包在独立的沙悟净副本上验收。解压源码包后，用已安装候选 wheel 的 Python 运行 `python -m pytest tests/test_import_text.py -k shawujing`，核对 64 篇、主题挂载、行囊更新链和外部参考。

折岸是固定问题和大目录的专项回归数据。用同一环境在解压目录运行 `python -m pytest tests/test_fold_fixture.py` 和 `python scripts/check_lookup.py`。这样能发现仓库有、源码包遗漏的折岸样例。样例只随源码包交付。

查阅回归运行 `python -X utf8 scripts/check_lookup.py --lookup-only`。临时折岸 C 库通过真实 stdio 检查主题、成员、按词查找、按编号打开、参数纠错和 360 篇分页，逐个比对源文件编号。省略该选项还会在临时库写一篇并重连复问，分页共 361 篇。

在沙悟净示例副本中核对宿主收到的 `memory_recall` 原始文本。搜“干粮旧额”应能沿 `supplements` 找到冬行新定额的日期和摘要。加 `date_to="2025-12-31"` 时，更新预览应消失。搜“补给”让新旧两篇同页，或直接精读旧篇，检查没有重复的新版摘要。再搜“行囊与庶务总管”，核对 `topic`、`node_id` 和事件日期。用“我血型是什么”和“金箍棒多重”对照放宽拆词，后者可读兵器清册核实重量。单凭 `match_mode` 无法判定有没有答案。评分和排序另看工作台或 `tests/test_scorer.py`。

主动记录按[折岸复问方法](../examples/fold/主动回忆.md#没有说记住时会不会写)验收。分别看宿主加载的规则、助手有无调用、文件实际变化和新会话采用的依据。完整与精简规则共用 `installer.py` 的记录指引。助手决定何时写，服务不读取整段对话代做判断。

记录与管理回归运行 `python -m pytest tests/test_trash.py tests/test_mcp_service.py tests/test_manage.py tests/test_writer_recovery.py tests/test_panel_actions.py tests/test_sharing.py`。先核落盘和重开后的查询，再用真实宿主换会话复问。分别留存未调用、被拒后重试、实际采用和遗漏。核共享时要从接收方再查一次。工作台和普通写入共用 `share_changes.py` 的受众计算。

当前客户端与后台使用 v10 协议。涉及提交语义或权限的变更要检查新客户端连旧后台时能否在执行前停止。升级后重启后台并重连 MCP，规则是否要更新按[对应版本说明](../DEPLOY.md#升级与回退)处理。MCP 创建主题传 `folder="00_Topics"`。内部文件类型和工作台表单仍有 `layer`。

### 整理与跨会话接续

在临时库运行 `python -m pytest tests/test_unchanged_writes.py tests/test_organizing.py tests/test_history.py tests/test_dreaming.py tests/test_keywords.py tests/test_upgrade_v8.py tests/test_shared_query.py tests/test_mcp_service.py`。在 `web/` 构建后运行 `npm test -- keywords.spec.mjs history.spec.mjs panel.spec.mjs --workers=1`。

1. 先登记一篇旧文，隔天重复挂载、重复加关系，核对磁盘字节、修改时间、维护日、事务和待整理数。混批只改变另一篇，旧哈希提交仍应提示冲突。
2. 比较同批精读返回的 UTF-8 字节数，核对所属主题、共享来源、虚拟入口、分节和后继关系。普通目录保持简短，按需展开元数据后续页不丢选择。
3. 在 OpenCode 的独立配置和临时角色里做一笔有事项号的实改，重复提交一次原值，登记最终哈希。换新会话，按上轮理由找到已登记的原文，核对可回答的问题和实际修订。分别记录宿主送达、助手自行选择的工具和最终结果。
4. 同轮改主题和明细，另手改其中一篇。预览只保留有冲突的事项，引用仍在用的标题、新建或回收须另核对依赖。检查关键词标签的添加、改名、去重和删除。核对未按回车的输入、含逗号的专名、重建与撤回，确认仅出现在关键词中的专名不进入唤醒简报，再检查双链歧义和关系自指。

### 查阅指引与回归

- 运行 `python -m pytest tests/test_installer_cli.py`。两种安装方式共用 `installer.py` 的唤醒、回忆、记录和共享规则。检查旧块替换、切换 `--boot-only`、重复安装和卸载，逐字节核对块外内容。另在新聊天和上下文压缩后核对规则是否各送达一份、助手是否在回复前直接唤醒。记下首次未收到工具和重试的区别。
- 工具参数由契约和 MCP 说明维护。按大意查本库直接传 `method="vector"`，由当次调用报告结果。用 `tests/test_vector_settings.py::test_live_role_switches_without_reconnect` 在同一连接模拟开关变化、超时和恢复，分清调用失败与查询成功但没有命中。修改 Boot 正文时检查 `briefing.py` 的渲染版本、离线缓存和工作台预览。保留用户开场白和 Core 原文。
- 运行 `python -X utf8 scripts/fold_role_check.py <新的输出目录>`，分开看安装规则和三期 Boot。旧示例 Core 也曾包含工具导航，复现实验时记录模板、Core 和宿主实际收到的内容。
- 自主评测从用户原话开始。分开记录是否唤醒、首次列出工具、收到候选编号、打开正确原文和答对。只看总分会把漏启动、没发现工具、读错和判断错混在一起。问到查全时还要核对各来源的续页和宿主截短。
- 位置对照用同题同轮。全样本保留未调用，另报双方都启动的子集。总 Token 含缓存，未缓存输入单列。题目改写和重复运行不能当作新经历。

验收使用临时目录，保留必要的结果记录，及时清理废弃的演练库、客户端副本和测试环境。

## 检索基准

在 PowerShell 中选一个未使用的仓外目录。`verify_m1.py` 检查读写、索引和监听，`verify_m2.py` 检查召回、唤醒和整理。文件名中的编号来自早期开发阶段，这两项仍在使用。

```powershell
$case = Join-Path ([System.IO.Path]::GetTempPath()) ("benchmark-" + [guid]::NewGuid().ToString('N'))
uv run python scripts/make_benchmark_fixture.py $case
uv run python scripts/verify_m1.py $case
uv run python scripts/verify_m2.py $case --samples 3
uv run python scripts/eval_recall_benchmark.py freeze $case "$case/questions.json" "$case/freeze.json"
uv run python scripts/eval_recall_benchmark.py run $case "$case/freeze.json" "$case/report.json" "$case/host-packet.json"
```

`report.json` 是检索结果，`host-packet.json` 是给聊天软件的材料。这两份文件无法证明助手实际读懂了内容。真实评测的 `host-packet.json` 含证据正文，所有产物都应留在仓外。提交或打包前，确认文件清单里没有真实评测数据。虚构评测验证方法，结果不能代表个人记忆的召回质量。

## 线索学习实验

使用[工作台的线索学习设置](WORKBENCH.md#线索学习)准备角色。

`web/ReadingPaths.tsx` 调用工作台的 `reading-paths` 和 `reading-paths/save`。角色和配置指纹沿用面板校验，设置另用 revision 防止旧窗口覆盖。MCP 在线和离线路径共用 `src/echomemo/reading_store.py`，算法在 `src/echomemo/reading_paths.py`。关闭时不学习。角色复制不带这份实验数据库，整目录备份会包含它。

在仓根用临时折岸 C 副本比较八组策略。输出文件放在系统临时目录。

```powershell
$trial = Join-Path ([System.IO.Path]::GetTempPath()) ("reading-" + [guid]::NewGuid().ToString('N'))
uv run --locked python scripts/eval_reading_paths.py "$trial-result.json"
```

安装 Codex CLI 后可在同一终端运行 `uv run --locked python scripts/probe_reading_paths.py --minimum 2 --out "$trial-probe.json"` 验证固定动作和恢复。专用探针使用自己的临时接口，实际面板到 MCP 的联测见 `tests/test_mcp_service.py::test_panel_controls_real_mcp_reading_paths`，算法测试见 `tests/test_reading_paths.py`，浏览器操作见 `web/panel.spec.mjs`。运行这些验证不会开启正式角色的开关。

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

## 增量更新

Windows 完整安装和工作台更新都取自公开 `main` 上同一个 `vX.Y.Z` 标签。GitHub Release 提供完整 ZIP、校验文件和配套的 `EchoMemo-windows-x64.json`。Python 和第三方依赖随 ZIP 交付，增量更新在本机复用兼容的运行环境。发布不需要维护第二条 Git 历史。

### 发布一次新版本

1. 在原工程按三段数字递增 `pyproject.toml` 的版本，用 `uv lock` 更新锁文件，从 `web/` 构建前端并测试。在独立的公开仓副本中接续已有 `main`，只提交审核过的源码、内置资源和构建输入。若用临时分支整理，先把本地 `main` 快进到审核过的提交。核对差异、作者和公开邮箱，再在该提交上创建与版本相符的本地标签，例如 `git tag v0.6.1`。保留本机开发仓和它的历史。
2. 从原工程构建到仓外新目录。命令中的公开仓路径指向上一步的本地副本。打包会核对该仓的 `main` 顶端、版本标签、构建输入和随包应用文件，不改动 Git 引用。省略 `--public-repo` 和 `--release-note` 只生成禁用更新的本地试用包。

   ```powershell
   uv run --locked python scripts/build_windows_bundle.py --output-dir <新目录> --public-repo <公开仓副本> --release-note "本次更新说明"
   ```

3. 将 ZIP、同名 `.sha256` 和 JSON 作为同一次构建验收。核对 JSON 与 ZIP 内 `app/<版本>/release.json` 逐字节一致。用隔离库分别测试新装和从上一个已发布版本升级，核对程序文件、库 ID、默认绑定、原文、MCP 参数、后台切换和再次检查。核对失败回退。实际发布前检查公开文件和更新说明。
4. 获得发布授权后，从公开仓副本复核远端 `main` 未变，只推送该分支和对应标签，例如 `git push --atomic origin main refs/tags/v0.6.1`。在同一标签下创建 GitHub Release 草稿，上传三个文件，核对附件名称、大小和 SHA-256 后发布为最新正式版。保留已发标签和历史。草稿、预发布和单独的源码提交不会触发更新。
5. 从 GitHub 重新取回公开提交和附件，确认 `releases/latest` 指向该标签，下载文件与本地候选一致，公开源码能还原清单内的应用文件。用已安装的 Windows 包再检查一次版本。使用原版 0.6.0 检查 0.6.1 时，应提示使用完整包。在隔离库核对格式 8 到 9 的升级、原文、库标识和角色绑定。同号旧包应另用新目录安装。对于兼容的后续版本，另测增量更新并与新装应用逐文件比较。

### 客户端验证

只有原生 Windows 发行入口启动的默认后台才注册检查和安装接口。源码入口会清除发行标志，后台还会核对解释器、模块路径、目录、清单和默认绑定。用 `uv run --locked python -m pytest tests/test_updates.py tests/test_windows_source_entry.py` 检查开发目录保护、本地修改、跨版更新、标签变化和回退。

默认后台启动时异步查询一次 GitHub 最新正式 Release。发现更高版本时，核对 ZIP、校验文件和更新清单是否均已上传，再读取清单。结果只留在本次后台内存中。工作台从本机读取状态，在「设置」和「软件更新」上提示新版。手动检查会刷新结果。用隔离后台核对检查进行中仍能访问工作台，检查失败可手动重试，开发版启动时不联网检查，刷新和多窗口不会重复检查。发现不兼容的新版时应提示使用完整包。仅检查不得启动安装进程或写入更新任务。

用户确认后重新核对清单，从本机程序和公开提交建立临时仓，用 Dulwich 获取该标签的增量。若 `main` 已经前进，再通过 GitHub 比较对应提交的祖先关系。只按标签下的源码路径还原应用文件，安装元数据取自同一份清单。新目录的 SHA-256 和启动检查通过后再切换。直接在运行目录执行 pull 遇到 Windows 入口锁可能先删掉旧资源。启动失败尝试恢复版本指针和旧后台。入口、运行环境、协议或索引格式不兼容时改用完整包。

## 发布文件核对

每次把候选包放在仓外的新目录，例如 `../Releases/<版本>/<本次构建>/`。验收副本和备份放在 `Data/` 外，避免首次登记时误接入同名旧库。记下源码提交和未提交的输入文件、Windows ZIP 整包 SHA-256、各项实测结果和部署范围。两份文件即使版本号相同，也要按各自的散列区分。验收过的原包、校验文件和记录保留原样。

Windows ZIP 与源码包共用 [MANIFEST.in](../MANIFEST.in) 中的沙悟净清单。增删公开文件时同步维护清单，每行一个文件，日记日期后的空格用 `?` 表示。折岸评测材料另列，只进源码包。引擎收录 `src/echomemo/` 顶层 Python 模块。工作台资源范围在 [pyproject.toml](../pyproject.toml) 中，新增资源类型或调整构建文件名时一并核对。

[首页](../README.md)的横幅和截图也要在清单中逐个列出。换图时同步更新 `docs/images/` 和清单。用 `python -m pytest tests/test_source_docs.py` 核对引用和文件，再解开新构建的源码包，在解压目录重跑该测试并检查首页、指南和示例的本地链接。

先在 `web/` 运行 `npm run build`。用 `tests/test_windows_bundle.py` 检查误放的角色、记忆、缓存、日志和数据库文件，保留 Python 的 `LICENSE.sqlite.txt`。从同一工作树构建到仓外新目录，核对源码包、wheel 和 Windows ZIP 的清单与原件。Windows 脚本在生成校验文件前复查 ZIP 条目。文件名检查无法判断公开文件的正文是否适合分享，发布前仍需审阅实际改动。
