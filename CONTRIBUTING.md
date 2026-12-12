# EchoMemo 开发与验收

安装 Windows 试验包请看[部署指南](DEPLOY.md)。接手开发先看[工程约定](AGENTS.md#接手时先定位)，再按下面的命令运行原工程。试用目录发现的问题也回这里修。

| 想做什么 | 从这里开始 |
| --- | --- |
| 定位实现和测试 | [任务对照表](#从任务找到实现) |
| 改用户界面、唤醒、整理或共享 | [工作台](docs/WORKBENCH.md) |
| 改聊天接入、查读、写入或整理提示 | [宿主与六个工具](docs/MCP.md) |
| 建库、换机器、恢复原文 | [角色目录](#创建自己的角色) · [备份和恢复](#稳定安装备份和恢复) |
| 验证检索效果、开销或助手行为 | [专项回归与对照](docs/EVALUATION.md) |
| 构建、验包、准备公开仓 | [构建与发布](docs/RELEASE.md) |

当前版本 0.5.6，数据库格式 8，后台接口 v10。客户端和服务一起更新。其他格式通过 Markdown 新建库，保留原库供原版本使用。

## 用沙悟净试跑

准备 uv 和 Python 3.12 或更高版本。以下命令在源码目录用 PowerShell 执行。示例将数据和正式运行环境放在源码仓旁的 `../EchoMemoLocal`。

```powershell
uv sync --locked --python 3.12
$local = '../EchoMemoLocal'
$cfg = Join-Path $local demo/shawujing/config.toml
if (-not (Test-Path -LiteralPath $cfg)) {
    uv run echomemo init --from-markdown examples/shawujing/Memory --home $local --env demo --profile shawujing --name '沙悟净（示例）'
    if ($LASTEXITCODE -ne 0) { throw '示例角色导入失败' }
}
uv run echomemo doctor --config $cfg
uv run echomemo boot --config $cfg --offline
```

日常界面测试和发布演示统一使用沙悟净。首次导入后按[示例说明](examples/shawujing/README.md)配置外部参考与核心排序，再在唤醒预览里核对沙悟净的自述。原稿改在仓库的 `examples/shawujing/`，测试写入只进演示库。验证跨角色隔离与共享时，在独立测试目录临时建第二个角色。自动化测试中的北站、南站样本也只用于这类复查。

`uv run echomemo panel open --config $cfg` 启动服务并打开工作台。关网页后服务继续运行。用 `uv run echomemo panel status --config $cfg` 看身份和状态，演示结束用 `uv run echomemo panel stop --config $cfg`。已有其他服务占用端口时，先检查配置和服务归属。

## 修改和验证

先选一个普通例子和一个失败例子。改动后在仓根运行 `uv run --locked pytest -q`。核对目录、折岸查读和写后重连可运行 `uv run --locked python -X utf8 scripts/check_lookup.py`。

在仓根先准备 Python 环境。前端开发使用 Node.js 24，在 `web/` 下运行 `npm ci`、`npm run build`、`npm test -- --workers=1`。构建先检查 TypeScript，再用 Vite 重建整个 `src/echomemo/static/`，包括图标和依赖许可。源码、锁文件和静态产物一起交付。安装用户无需 Node.js。修改后重启后台并刷新页面。

浏览器测试默认使用本机 Chrome 和仓根虚拟环境，可通过 `ECHO_BROWSER` 和 `ECHO_PYTHON` 指定 Playwright 浏览器通道和 Python 路径。测试自行创建临时双角色、启动后台并清理，截图在 `web/test-results/`。仓根运行 `uv run pytest tests/test_panel.py tests/test_panel_actions.py` 检查接口。打包后核对 wheel 包含页面、脚本、样式、图标和许可，源码包同时包含前端源码及锁文件。

## 从哪里读代码

先按[沙悟净试跑步骤](#用沙悟净试跑)打开已有的演示库，首次使用时从示例原文导入，打开它的 Markdown，再从 [EchoMemoService](src/echomemo/service.py) 跟一次读写。这里能看到六项操作如何共用同一角色的索引、写入器和唤醒逻辑。只想改一个行为时，直接按下表定位。

### 源码仓

```text
src/echomemo/           引擎、命令行、后台和 MCP
web/                    桌面浏览器工作台源码和浏览器验收
config.example.toml     角色配置示例
modules.toml            随包提供的主题类型与整理指南
docs/                   按任务拆开的开发参考
skills/                 宿主按需读取服务端指南的短入口
examples/               虚构角色原文和可编辑的 Core 回忆方法模板
tests/                  当前行为的可运行示例
scripts/                验收、检索评测、性能测量和宿主接入探查
pyproject.toml          命令入口、依赖、随包资源
uv.lock                 开发环境的依赖版本
MANIFEST.in             源码包补充清单
```

角色数据在仓外。目录和备份方式见[备份和恢复](#稳定安装备份和恢复)。源码中的默认模块与角色自己的覆盖文件同名。修改默认行为时先确认当前角色加载了哪一份。修改宿主指令还要区分仓内模板与已经安装的副本。

### 从任务找到实现

下表模块名相对 `src/echomemo/`，省略 `.py`。右栏对应 `tests/test_*.py`，可直接查输入、输出和失败示例。

| 要改什么 | 从哪里跟进去 | 相关示例 |
| --- | --- | --- |
| 本地工作台 | `daemon` 挂载 `panel`，搜索、新建和整理见 `panel_actions`。前端见 `web/main.tsx`、`Tree.tsx`、`Reader.tsx`、`Actions.tsx` 和 `data.ts` | test_panel.py、test_panel_actions.py、web/panel.spec.mjs |
| 新建角色、配置、安装规则 | `cli`、`installer`、`config`。独立副本见 `copy_profile` | installer_cli、profile_copy |
| 接入或工具参数 | `mcp_server.MCPDispatcher`、`daemon`、`service`。参数约束见 `contracts`，角色路由与设置核对见 `roles`、`identity` | mcp_dispatcher、mcp_service |
| 原文格式、主题类型 | `markdown` 解析和局部改写，`models` 表示文档，`modules` 加载声明式主题类型 | markdown、foundation |
| 写入、恢复、索引 | `writer.Writer` 组织提交，`recovery` 管锁、身份和中断恢复，`indexer` 发布索引。外部保存从 `watcher` 进入对账 | writer_recovery、indexer_watcher |
| 搜不到、排序或精读有误 | 先看 `tokenizer` 和 `indexer` 是否找到候选，再看 `scorer` 排序、`evolution` 更新链。精读组装在 `read_snapshot` | scorer、recall_benchmark、mcp_service |
| 隐含回忆没有触发 | 对照宿主实际规则、`installer` 的完整或 `--boot-only` 模式、[Core 模板](examples/recall-guide.md) 和实际唤醒结果。模板修改后还要核对角色副本 | installer_cli、briefing，另用新宿主会话验证 |
| 通览、分页或工具字段缺失 | `contracts` 校验，`lookup` 共用范围，`shared_projection` 先限制可见内容，`service` 给分来源续页条件。面板新建模板仍叫 catalog | lookup、mcp_service、shared_query |
| 唤醒内容或缓存 | `briefing.Briefing.build` 选材、渲染、缓存。热度与检索共用 `scorer` | briefing |
| 调拨、合并、整理 | `manage.MemoryManager` 组织业务，提交复用写入器。见[运行指南](src/echomemo/dreaming.md)与[宿主入口](skills/echomemo-dreaming/SKILL.md) | manage |
| 整理进度、异常和变更 | `manage` 记录已整理版本并检查结构，`panel_history` 限定独立记忆仓。界面见 `Actions.tsx`、`Checks.tsx` | manage、panel、panel_history |
| 更新关系交付 | 排序后按可见范围补间接末端，精读复用相同规则。修改时同时检查服务、压缩 MCP、直接精读、共享过滤和工具说明。用折岸 Q02 核中间入口、Q43–45 核权限与异常 | evolution、scorer、read_snapshot、shared_projection、mcp_server |
| 召回解释 | 面板在同一次召回中启用 `explain`，由 `scorer` 记录分数和顺序，`indexer` 在同一快照中核对本页命中字段，`RecallLab.tsx` 展示。共享解释沿用可见范围 | scorer、shared_projection、panel |
| 管理分享 | `share_cli`、`sharing` 负责预览和变更，`share_scope` 计算范围，`share_store` 保存授权 | share_cli、sharing、share_store |
| 阅读分享 | `shared_query` 分来源查询，`shared_access` 打开来源快照，`shared_projection` 限定可见数据 | shared_query、shared_projection |

### 改动时沿着数据走

- **改一篇记忆。** 工具写入从目标编号和原文版本开始，提交后更新索引。外部编辑从文件变化开始。两条路径都要能读到新内容。新增字段时沿解析、写回、索引、读取逐处判断是否需要它。保留未改的字段和正文。
- **读一篇记忆。** 本库在一致快照中读取。跨库先按来源和当前授权限定可见范围，再查询。相同编号可以同时存在于两个角色。引用保留来源和所见原文哈希。
- **增加一个界面。** 复用角色服务。真实召回和精读才记使用，预览传 `record_usage=False`。唤醒预览取 `Briefing.preview()` 返回的分栏正文，由工作台计算篇幅和条数。条数不能表示篇幅占比。工具的 `memory_boot()` 只取正文。推荐篇幅只影响显示。
- **判断是否需要重建。** Markdown 是记忆原文。SQLite 同时保存可重建索引和不可从原文推回的记录。需要全量索引时用 `rebuild`，保留数据库。正常单篇修改走增量路径。

## 创建自己的角色

```powershell
uv run echomemo init --home $local --env profiles --profile atlas --name 星图 --user-label 站长
$cfg = Join-Path $local profiles/atlas/config.toml
uv run echomemo boot --config $cfg --offline
```

在工作台新建角色时，沿用当前角色的运行根和环境，按稳定标识建立同级目录。上例的角色根目录是 `$local/profiles/atlas/`。修改显示名不会改目录名。进入「设置 → 记忆库位置」，可以复制或打开当前角色的 `Memory` 目录。这里只定位目录，不移动数据。备份时应保存整个角色目录。

```text
profiles/atlas/
├── config.toml
├── Memory/
│   ├── 00_Topics/       主题
│   └── 03_Journal/      默认明细目录
├── .data/index.sqlite   索引及运行数据
├── .echomemo-initialized
└── .echomemo.lock
```

新角色从空库开始。可在角色的 `config.toml` 设置显示名、称呼、时区和核心记忆顺序，完整字段见 [配置示例](config.example.toml)。默认时区为 UTC。首次打开时，数据库记录角色身份，并与初始化标记保存同一个库标识。唤醒开场面向模型，默认只说明角色名。称呼从记忆中取得。如需固定称呼，可设置 `[persona]` 的 `user_label`。省略该项或沿用旧占位值「用户」时，开场不写称呼。请为另一身份新建角色。

| 位置 | 用途 |
| --- | --- |
| `profiles/<id>`、`dev/<id>`、`demo/<id>` | 正式、开发、演示各有独立目录。也可直接指定外部角色目录中的 `config.toml` |
| `Memory/00_Topics` | 主题，可用 `group` 分组 |
| `Memory/` 下其他可见目录 | 详细记忆，可自由增加目录，通过 `topics` 挂到主题 |
| `modules.toml` | 可选。按类型覆盖[通用模块](modules.toml)，也可新增类型 |
| `.data/` | SQLite 索引、事务、使用记录、写入收据、整理进度、唤醒缓存 |
| `.echomemo.lock`、`.echomemo-initialized` | 进程互斥和初始化标记，搬移或备份时保留整个目录 |

配置只接受当前字段。未知字段会阻止启动并指出位置。用 `memory.core_order_ids` 指定展示顺序，核心资格由 `pinned: core` 决定。

可把 `Memory` 单独作为 Obsidian 库。`memory.vault_dir` 可选，用于检查 `note_refs` 指向的外部笔记是否存在。未配置时引用的 `exists` 为 `null`。正式角色可创建示例布局下的 `EchoMemoLocal/Notes`，并在配置的 `[memory]` 表加入 `vault_dir = "../../Notes"`。若配置还没有 `[memory]`，先添加该表。开发和演示角色须在各自目录内、`Memory` 和 `.data` 之外另建笔记目录，例如 `Vault`。

## 稳定安装、备份和恢复

Windows 包的停机、切换和回退见[部署指南](DEPLOY.md)。需要独立 Python 运行目录时按 [wheel 安装说明](docs/RELEASE.md#独立安装-wheel) 建立环境。下文的 `echomemo` 指该环境的命令，开发时可用 `uv run echomemo`。`$python` 指该环境的 Python 路径，在源码环境可用 `$python = (Resolve-Path .venv/Scripts/python.exe).Path`。

### 连同本机记录一起备份

同版本备份或搬移前，停止相关服务、客户端和外部编辑，完整保存角色目录（含隐藏文件），独立外部笔记库另行备份。

**搬移同一个角色**时，移动整个角色目录，包括 `config.toml`、`Memory`、`.data` 和 `.echomemo-initialized`。配置文件和 SQLite 中记录的角色身份须一致，数据库与初始化标记的库标识须匹配。角色内的 `vault_dir` 改用角色内相对路径。若配置引用了角色外的相对笔记路径，搬移时保留笔记库和角色的相对位置，或更新 `vault_dir` 指向原笔记库。移动后将客户端和服务指向新配置。

**搬移前核对本机授权。** 向量配置、密钥和索引绑定库标识与绝对位置，分享账本绑定运行根和角色配对。移动或改名可能使原配置不可见或授权暂停，移回原址又可能生效。搬前在旧位置关闭向量、撤销不再需要的分享并记录需要恢复的范围。搬后核对当前角色、接口和接收方，再按需授权、重建向量和预览分享。旧位置残留不会随新位置删角自动清理。手工复制整个目录也会复制库标识，独立副本请用复制角色工具。

**另建独立演练副本**时，使用 `echomemo.copy_profile`。命令核对已初始化的源库，通过 SQLite 备份生成一致副本，并为目标分配新的库标识。目标目录须尚不存在。角色内的笔记随角色复制。若笔记库位于角色外，副本仍引用同一笔记库，并以副本的配置目录重新计算相对路径。Windows 跨卷时用绝对路径引用外部库。若同时启动常驻服务，须为两端配置不同端口。

```powershell
$trialRoot = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$trial = Join-Path $trialRoot profiles/atlas
& $python -m echomemo.copy_profile $cfg $trial
$trialCfg = Join-Path $trial config.toml
& $python -m echomemo.cli rebuild --config $trialCfg
& $python -m echomemo.cli boot --config $trialCfg --offline
```

演练时核对正文、检索、收据和整理进度。结束后关闭演练进程，确认无需保留临时数据后清理 `$trialRoot`。单独删除数据库会丢失持久记录。`rebuild` 用于恢复待处理写入和重建派生索引。

### 纯文本导入和重建

安装后打开 `echomemo-text`（Windows 在 Python 环境的 `Scripts/echomemo-text.exe`，需 Tk）。两种操作共用日常索引器。先停止相关服务、客户端写入和外部编辑。选好目录，确认后查看篇数、主题、归属、关系和逐文件问题。无桌面时也可用以下命令，二选一。

```powershell
# 只拿到文本，导入一个尚不存在的独立角色
echomemo init --home D:/EchoData --env profiles --profile reader --from-markdown D:/带走的资料/Memory

# 现有角色只剩原文和配置，或决定完全按磁盘现状重建
echomemo rebuild --config D:/EchoData/profiles/reader/config.toml --from-markdown
```

- **文本怎么带走**。保留目录、文件头和正文即可。顶层 `00_Topics/` 存主题，其他目录存明细。`id` 标识一篇，`topics` 记录归属和顺序。关系从当前篇指向字段中列出的编号，例如新通知写 `updates: [A17]`。同样可携带 `extends`、`caused_by`、`derives`、主题接续 `succeeds_topic` 和正文 `[[A17]]`。只带部分内容也可以。结果列出没有实体的主题、缺失的关系目标，以及找不到唯一目标的正文双链。补齐目标或消除重名再刷新即可。外部工具的绝对路径、依赖原笔记库前缀的双链和自定义编号规则不会随目录自动转换，优先使用显式编号。
- **导入普通笔记**。已有角色选单个 `Memory/`，选到角色外层会提示重新选择。普通目录保留子目录，根部散篇放进 `02_Notes/`。没有编号时按目录策略和文件名推定，跨目录引用宜写明稳定编号。只复制可读取的普通 Markdown，隐藏项、链接、重名冲突及解析问题见结果。核对复制和入索引的数量。源文件不改动。其他工具的专有关系需要映射到上述公开字段，外部笔记、附件和自定义配置另带。
- **原地从文本重建**。先核实磁盘原文完整，尤其是有未完成写入时。根部散篇需移入子目录或改用新角色导入。若所有候选都解析失败，不切换库。程序另建并检查数据库，备份旧状态后切换到新库身份。返回的同级 `.echomemo-backups/` 下保存原有 `.data` 和身份标记（如有），原文仍在原处，请另行备份。撤回历史、回收站、收据、整理进度、自定义指南及使用记录不会从正文还原。需要这些记录时保留完整同版备份。切换期间意外断电时先检查备份和角色目录。
- **重新接入**。按新配置运行 `echomemo doctor --config <配置路径> --mcp-args`，更新客户端，核对共享规则（尤其通配范围）和向量设置，再按需授权和建向量。外部保存的旧授权材料可能仍在本机，搬前宜撤销不用的授权。
- **平时刷新**。同一个可用库直接用 `echomemo rebuild --config <配置路径>`，会处理待恢复写入并保留本机记录与身份。其他数据库格式不原地升级，直接用上面的文本入口。
