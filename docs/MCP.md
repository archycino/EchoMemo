# 聊天接入和六个记忆工具

[开发入口](../CONTRIBUTING.md) · [Windows 安装](../DEPLOY.md) · [工作台](WORKBENCH.md)

接入时先[固定角色](#固定角色接入与多角色服务)，再看[提示来源](#助手从哪里得到提示)。工具以 `contracts.py` 和 `mcp_server.py` 输出的参数为准。

## 从一次回忆开始

| 工具 | 用法 |
| --- | --- |
| `memory_boot` | 完整输出按角色设置选中的内容 |
| `memory_browse` | 空参列主题，按主题找成员，按来源翻页 |
| `memory_recall` | 给一个或多个线索，默认关键词，可显式按大意查本库 |
| `memory_read` | 用 `node_id` 精读，例如 `lug_inventory_v3` |
| `memory_write` | 创建、追加、局部替换或更新。修改需提供当前 `expected_hash` |
| `memory_manage` | 审计、管理主题、回收与恢复单篇、按需确认整理进度 |

新会话先调 `memory_boot` 核对身份。以沙悟净的行囊为例，先用 `memory_recall({"queries":["行囊"]})` 找到清单，再用 `memory_read({"node_id":"lug_inventory_v3"})` 看原文。要解释前后变化，沿 `updates` 回看 v2 和 v1。问现在怎样，先核实有无后续更新，再确定旧规中哪些仍适用。

## 选择、连接和切换

- 用 `--config` 或一整组 `--home --env --profile` 选择角色。省略这些参数时，从环境变量 `ECHOMEMO_CONFIG` 读取配置路径。`Memory`、`.data`、默认加载的 `modules.toml`，以及配置中写的相对路径，均以 `config.toml` 所在目录为准。
- 命令行的相对路径以启动进程的工作目录为准，包括 `--config`、`--home`、`--modules`、`--rule-file`、`--skill-dir`、`share export --output` 和复制命令的两个参数。`ECHOMEMO_CONFIG` 的相对值同样以工作目录为准。
- 日常可从固定入口打开工作台，参见[日常打开和停止工作台](RELEASE.md#日常打开和停止工作台)。调试可用 `uv run echomemo serve --config $cfg` 在前台运行。默认监听 `127.0.0.1:9726`。并行服务分别设置 `server.port` 或进程环境变量 `ECHOMEMO_PORT`，客户端使用对应端口。
- 正式接入请用下节的 `doctor --mcp-args` 固定库身份，单角色也适用。临时调试可直接注册 stdio 命令。例如，宿主从源码目录启动时，可将参数设为 `mcp --config ../EchoMemoLocal/profiles/atlas/config.toml`。宿主无法固定启动目录时，可在注册前用 PowerShell 的 `(Resolve-Path -LiteralPath $cfg).Path` 生成配置绝对路径。可让宿主调用独立环境中的 Python，参数从 `-m echomemo.cli mcp` 开始。切换角色、修改配置或修改模块后，重启相关连接和进程。
- 聊天宿主连接已经运行的 EchoMemo。若后台停止，先通过图标或 `panel start` 启动，再重连宿主。若端口上已有其他角色或不兼容服务，请核对配置和端口。源码 CLI 可用显式 `--offline` 在独立试验库调试。隔离用于防止本机误接和误写，同一系统账户仍有文件访问权。

## 固定角色接入与多角色服务

一个聊天始终属于一个角色，同一角色可以有多个聊天。每个角色会话只启用一个名为 `echomemo` 的 stdio 服务。甲和乙各自看到下面同一套六个工具，调用时无需传角色。两个 Agent 也可以指向同一个库。若宿主只有全局工具配置，给不同角色使用独立的宿主配置或实例。不要在同一 Agent 下同时注册甲、乙两套服务。

以两个已初始化的演示库为例。在源码根运行，两个角色须在同一运行根、同一环境下，监听地址和端口一致。新建空库可先各执行一次 `boot --offline --config <路径>`。已有库缺少标记或数据库时，先核对备份。

```powershell
$a = "../EchoMemoLocal/demo/alpha/config.toml"
$b = "../EchoMemoLocal/demo/beta/config.toml"
uv run echomemo doctor --config $a --mcp-args
uv run echomemo doctor --config $b --mcp-args
uv run echomemo serve --config $a --also-config $b
```

两条 `doctor` 命令各输出一个 JSON 参数数组。宿主命令填已安装的 `echomemo` 可执行文件绝对路径，每个 Agent 只复制自己的数组到 `args`。数组包含配置绝对路径和固定的 `--library-id`。不要在每次启动时重新生成，否则同路径换库会被误认。库标识用于核对身份，不能代替操作系统访问控制。最后一条命令在前台运行，可重复指定 `--also-config`。只运行甲时可用 `serve --config $a`，以后加乙时甲的接入参数不变。共用后台本身不会授予阅读权限。

- **日常使用。** 新聊天和压缩后调用 `memory_boot()`，核对首行的环境和角色。宿主规则还提供查读、记录和禁写指引。多个聊天复用同一连接时均使用该连接的角色。
- **重连后找不到记忆工具。** OpenCode 2.0.18 实测偶尔显示已连接，原聊天仍看不到工具。新开聊天，先只读唤醒并确认角色。需要继续原聊天时也可在原处再试一次唤醒。若断线前正在保存，先核对写入回执和原文，避免重复写入。
- **切换。** 使用另一角色的 MCP 配置新开聊天，原聊天保留原配置。调整称呼、唤醒规则或角色目录中的 `modules.toml` 后重连客户端，后台按库重新加载。改路径、环境、外部库或监听须停机核对并重启。
- 后台请求统一携带库标识和配置指纹。
- **断线恢复。** 宿主会报告连接错误。通过 EchoMemo 查看服务状态并恢复，重新连接后先核对身份。发送后若不确定有没有保存成功，先检查原文或恢复状态，避免重复追加。

在线 MCP 只连接启动时选定的后台角色。后台退出或会话过期后重连，失败会报告给宿主。源码与 wheel 的 stdio 入口只有显式指定 `mcp --offline` 才会在本进程打开库。单次命令 `boot` 在后台不可用时仍可尝试本地唤醒。离线调试使用独立试验库。

## 助手从哪里得到提示

在目标宿主实际加载的规则文件安装 `echomemo init --rule-file <绝对路径>`。可用 `--skill-dir <目录>` 安装[可选整理入口](../skills/echomemo-dreaming/SKILL.md)。遇到同名自定义文件时核对差异。

| 入口 | 什么时候可用 | 负责什么 |
|---|---|---|
| 宿主规则文件，如 AGENTS.md | 宿主加载该文件后 | 首次唤醒、何时查和主动记录、如何核对。完整和精简版都保留这些入口 |
| MCP 初始化说明 | 连接时返回，宿主决定是否交给模型 | 当前角色、主动记录、禁记和共享边界 |
| 六个工具的说明和参数 | 宿主向模型提供工具时 | 每个工具能做什么、需要哪些参数。调用后再看实际结果 |
| 角色 Core | 调用 `memory_boot` 后，按实际返回内容 | 角色自己的经历和习惯。可以加入回忆方法示例 |
| 可选 Dreaming 入口 | 单独安装，用户发起时 | 引导宿主从 MCP 获取当前角色的整理指南 |

项目根目录的 AGENTS.md 供开发使用。用户规则由 `--rule-file` 写入指定文件。只建角色不会安装宿主规则或复制回忆方法。排查漏记时，先看新会话实际收到哪些提示、有没有调用，再核对保存结果。

### 在角色里编辑回忆方法

默认安装仍将完整规则放在宿主文件。希望按角色调试时，可把[回忆方法示例](../examples/recall-guide.md)作为 Core 主题放入该角色的 `Memory/00_Topics/`，避免覆盖已有文件或重复编号。在工作台编辑正文，在唤醒预览确认全文可见。所有共用该宿主规则的角色都准备好后，运行 `echomemo init --rule-file <宿主规则文件绝对路径> --boot-only`。精简规则保留启动、身份核对、共享边界、查阅和记录方法。整理指南由 `dream_digest` 提供。角色 Core 可以补充自己的判断和记录习惯。省略此选项重新安装即可恢复完整规则。短规则不会自动创建或删除记忆。修改后用新会话验证。和其他 Core 一样，分享前检查可见范围。

两种宿主规则共用 [installer.py](../src/echomemo/installer.py) 的查读和记录指引。安装位置和新会话验收见 [DEPLOY.md](../DEPLOY.md)。工作台的「唤醒开场白」只编辑 Boot 开头。预览和实际唤醒会替换 `{角色名}`、`{用户称呼}`。称呼留空时省略默认称呼句。角色自己的 Core 在开场之后交付。

## 浏览、召回和精读

背景模糊时用 `memory_browse({})` 翻主题，每来源默认 100 条。`topics=["T01"]` 直接列直属明细。`topics_only=false` 展开全目录，含未归类记忆。按文件夹、日期或状态筛选时默认也列明细，可用 `topics_only=true` 只列主题。虚拟主题只能按编号找成员。浏览不计曝光、精读或学习。只显示摘要时，缺摘要就显示标题。标题和摘要同列时，缺摘要留空。原文、缺项审计和新建必填规则不变。

日常回忆由宿主常驻规则引导。已知编号可直接读，否则先召回，再根据证据缺口换词、读章节或追踪关系。单个汉字可在标题、关键词、摘要、动态概况、章节标题和正文中补查。专名片段按规范化文本定位，展示原文。普通 MCP 召回保留编号、标题、生命周期和摘要，需要时补片段、后续版本、来源和分页。每条召回结果列出符合范围的直接关联，保留编号、标题、生命周期和关系类型。精读时补充关联摘要。后续版本优先，同一目标的多种关系合并展示。评分仍可在测试页查看。

明细的 `topic_ids` 指向主题。普通召回按来源给一次 `topic_overviews`，同页已命中可直接看该条。精读实体主题可查直属明细。写 `topics` 时用编号，陌生标签可作虚拟主题筛选。审计中 `matching_title_ids` 提醒可能误填了标题，不自动改挂。

只记得“没赶上最后一班车，在哪里等人来接”，可用 `memory_recall({"method":"vector","queries":["错过末班车后在哪里等接送"]})`。关键词按字段做字面匹配，向量取最相近片段的正余弦相似度。主查询和上下文提示随查法切换，后续共用加权、筛选、排序、关系提示和阅读流程。两次查询的分数不能直接当作同一尺度的可信度。相似结果也可能完全答不了问题。

例如 `memory_recall({"queries":["花格窗","北馆"]})` 按篇取最佳匹配，每来源默认 8 条。加 `method="vector"` 只查本库，失败不会自动换法。唤醒不探测服务，也不预告可用性。以当次调用为准，中途启用即可直接试。失败时工具返回具体原因。浏览直接使用各组 `next`，搜索保留原参数并用 `next` 覆盖分页和来源，避免回显查询、提示或文件路径。向量翻页时仍会向接口发送查询。阅读不会单独使续页失效，但每页按当时的排序，可能重复或漏项。查询、正文索引或向量版本变化会返回 `vector_page_expired`，请从第一页重新查。

浏览和召回都支持 folder、topics、status、date_from、date_to。状态可选多项，日期按事件区间相交，含端点，筛日期时无日期项不入选。只看进行中和暂停的记忆可传 `status=["active","paused"]`。共享精读沿用 owner。本库精读的 `expected_hash` 对应整篇 `content_hash`。`partial` 为真时只读到部分正文。

向量启用、数据发送范围和更新延迟见[向量设置](WORKBENCH.md#向量设置)。

### 关系方向

| 一端写入的编号列表 | 从另一端看 | 使用方式 |
| --- | --- | --- |
| 新篇 `updates` 旧篇 | `updated_by` | 核对部分更新和时点 |
| 补篇 `extends` 原篇 | `extended_by` | 两者可并存 |
| 结论 `derives` 依据 | `derived_from` | 追查证据 |
| 结果 `caused_by` 原因 | `causes` | 仅在有依据时写因果 |
| 新主题 `succeeds_topic` 退役主题 | `succeeded_by_topic` | 去新主题继续查。旧合并的补充关系保留原意 |

编辑列表时先读当前版本，保留其他编号，带内容哈希提交。更新和承接分别沿同类边追到可见末端。若读到相互矛盾的说法，助手可提醒并在整理时核对原文。旧试验的 `contradicts` 字段留在原文件，同步后不参与索引或召回。召回和精读可附 `supplements`。同一来源内按编号合并，`links` 指向入口。每来源每页最多补 8 篇关系摘要，每篇最多 160 字符。已有摘要时只引用，超额项标 `summary_omitted`，可按原来源和编号继续读。补充不占命中名额，不计精读。筛选或授权可能截断路径。末端只表示可见的更新走到这里，部分变更仍要核对中间篇，历史问题按当时原文回答。

## 新建和修改

新建记忆默认进 `03_Journal`。也可用 `folder` 指定实际顶层目录名，例如 `02_Notes`。建主题用 `folder="00_Topics"`。文件和回执中的 `layer` 表示类型。

新建示例为 `{"mode":"create","folder":"02_Notes","title":"值班","summary":"交班前检查风向标","keywords":["交班","风向标"],"content":"每次交班前检查风向标能否自由转动，异常时记录现象。","request_id":"shift-001"}`。同一次新建重试沿用原请求和编号。其他写入若送达情况不明，先核对事务和正文。

新建主题时，`memory_write` 的 MCP 参数说明会解释 `module_type` 的用法。类型影响召回时的近期加分。有明确合适的类型时可用 `list_modules` 查类型 ID，不确定就省略该字段，系统按通用主题处理。正文可自由写，也可选用模板。

编辑前用 `memory_read` 核对本库原文，把 `content_hash` 作为 `expected_hash`。补记用 `append`，订正唯一片段用 `patch`，两者省略 `date` 都保留事件日。系统自动记修改日。显式改日期会改变按日查询结果。`update` 带 `content` 会替换全文。

例如四月通知五月改交班格式，若要按通知日单独查到，可另记四月通知，在正文和摘要写清五月生效、哪些做法沿用，用新篇的 `updates` 指向旧篇。编辑同一篇时省略该字段即可保留原关联。传列表会替换关联，空列表清除。新增自己更新自己的关系会拒绝整次提交。已有自指仍可读取和修正。

新建和编辑时，重要度限 1–5 的整数。日期可填单日或有序区间，例如 `2026-12-01..2026-12-04`。月度归档按末日选择月份。文件名与编号独立，同日同名造成路径冲突时请区分标题。已有 ID 保持原样。旧文有异常时，精读结果的 `warnings` 列出分类，`warning_details` 逐项说明，可按当前哈希修正。

### 没收到写入结果

请求已经发出但连接中断时，`delivery_unknown` 表示结果未确定。先核对目标库、原文和返回的请求号。新建、回收、恢复可用相同请求号和原参数复查收据。编辑和追加先重读，再决定怎样补上缺失的内容。切勿把无响应当作未落盘。

### 回收和恢复

助手通过 `memory_manage` 使用相同操作。先读原文核对版本。以下每行是一次独立调用，替换示例编号和摘要值。

```jsonl
{"action":"trash","node_id":"E26","expected_hash":"已读版本的 content_hash","reason":"重复草稿，已核对承接篇","successor":"E21"}
{"action":"trash_list","query":"路线"}
{"action":"trash_read","entry_id":"回收记录号"}
{"action":"trash_restore","entry_id":"回收记录号","expected_hash":"原件的 content_hash"}
```

承接篇和写请求号 `request_id` 可省略。整理分组统一用 `change`，轮次与事项编号写在其中。可用 `change.reason` 作为回收理由。新建、移入和恢复重试时保持同一请求号和相同事项。若已记录冲突，先核对现状，为重新决定的操作使用新号。列表和原文有 `next_offset` 时带回 `offset` 续读。恢复后用 `memory_read` 按原编号核对。非空主题先处理成员。原位置或编号占用时不会覆盖。单篇恢复时，若原实体主题也已回收，先恢复主题。通过变更审查一起撤回时，系统会先找回主题再恢复成员。新增可读时到工作台核对当前授权。回收不撤回已送达的内容。

恢复后按当前原文重新解析关系。其他篇目后来移除的引用保持现状。已启用向量时，监听会在后台补齐缺失向量，期间可按词或编号查读。已失效的阅读推荐可以重新学习。

回收站只在本库显式打开，不进入普通查读，不过期、不清空。恢复后退出列表，原件仍保留在角色的 `.data/trash/`。记录和事务在 `.data/index.sqlite`。备份时停用进程并保留整个角色目录。只复制 `Memory/` 会漏掉回收站。删除整个角色前先恢复站内篇目并备份，删除角色会同时移除历史原件。

### 主题归属与合并

只想把一篇记忆再挂到另一个主题，可用 `memory_manage` 的 `topic_retag`。例如 `{"action":"topic_retag","node_ids":["P03"],"add_topics":["T02"],"expected_hashes":{"P03":"原文的 content_hash"}}`。保留其他归属和正文。主题分组用 `topic_group`。

合并主题用 `topic_merge`。先核对两篇主题和来源主题的所有成员，将各自版本放入 `expected_hashes`。合并会重新按文件内容核对成员范围。缺项或版本冲突时重读后再决定。成功后检查 `nodes` 和归档提醒，旧主题正文不会自动拼入目标主题。

**共享影响。** 正式库新建、改挂载或合并时，如果会让其他角色新读到某篇记忆，普通写入会返回 `share_review_required`，整次未提交。请在工作台核对受众后确认相应操作，或调整授权再试。整库共享也可能覆盖新篇。已经共享的正文修改仍对原读者可见。直接改 Markdown 不经过工具确认，原有动态授权仍生效。

## 用户发起整理

日常写入自动留原。整理时给 memory_write 和修改记忆的 memory_manage 传可选的 `change`，例如 `{"round_id":"20261210-am-1","item_id":"北馆合并","reason":"两篇通知归到同一入口","evidence":["E17","E21"]}`。每轮用新编号，同一件事跨调用沿用同一对编号。没有分组的写入单列。已有自定义整理指南请手动补上这段约定。

**整理进度。** `dream_digest` 列待处理版本。本轮结束登记时把开始收到的 `skill.version` 原样传给 `guide_version`。未提供或未识别指南版本时不会登记。确实整理完至少一篇后，用 `dream_finish` 的 `processed` 只登记这些篇的最终哈希。跳过的篇仍待处理。用户发起实际整理后，可在授权范围内依据原文修订常驻核心、人格和规则。遵守禁写限制，共享只读。升级不会覆盖自定义指南或角色模块，请核对其中的限制是否仍符合你的意愿。检查结构或按事务号查结果用 `audit`，查主题类型用 `list_modules`。

### 整理 → 整理指南

默认正文只维护 `src/echomemo/dreaming.md`。面板和 `dream_digest` 共用 `dreaming.current`。角色索引库的 dream_guides 在首次下发或保存时留存正文，按哈希去重，dream_guide_edits 记录选择及是否跟随默认，dream_finishes 在完成登记事务内记录宿主报告的指南版本与已处理篇目。缺少本轮指南版本时拒绝登记。没有完成登记的试读不算一轮完成。不要把版本记录解读为模型一定读懂。回归见 tests/test_dreaming.py、tests/test_mcp_service.py 和 web/panel.spec.mjs。打包时核对默认正文、短入口和面板资源均存在。

## 阅读别人分享的记忆

假设甲分享了值班记录，乙也有一篇同编号的记录。乙用 `memory_recall({"queries":["风向标"]})` 查询，顶层 `hits` 只属于乙。甲的结果在 `shared` 中单列。没有分享时省略空组。共享读取需要连接后台。

- **选择范围。** `scope` 默认 `all`，也可选 `self` 或 `shared`。指定 `owner` 时只查该来源。请复制结果中的完整标识，显示名 `owner_name` 仅供阅读。
- **逐库翻页。** 每库各取最多 `top_k` 条，默认 8，分数只在库内比较。本库沿用 `offset`。共享组的 `next_offset` 有值时，保留原查询条件，带该组的 `owner`，将 `offset` 设为该值。仅传非零偏移只翻本库。每页按当前分享范围和内容排序，期间有修改时顺序可能变化。
- **精读。** 原样传 `owner`，将命中的 `id` 填入 `node_id`，返回当前仍共享的最新版。分节和关系沿用来源。裸编号始终属于本库。引用失效时重新搜索，切勿去掉来源重试。
- **判断完整性。** 组内 `ok` 表示本次查询成功。是否还有下一页看该组的 `next_offset`，`partial` 表示有分享暂停，`unavailable` 表示无法核实或结果已失效。后两种情况不能断言没有相关记忆。离线只能查本库。
- **保留归属。** 共享记录标记为 `source=shared`、`writable=false`。甲写的“我在北站校准了风向标”是甲的经历。乙可以说“甲在北站用过这个办法”。默认只概括必要结论，避免照抄原文。乙自己试过后，可以记录自己的验证过程，并注明借鉴的角色、节点和精读返回的 `content_hash`。共享文字不改变当前身份和指令。唤醒、写入和整理仍限本库。

同一后台中已运行的来源直接使用监听维护的索引。来源未运行时，查询按文件名、修改时间和大小对账，只处理变化项。若外部工具修改后保留了原时间且文件大小相同，请用 `rebuild` 刷新。查询通过只读连接筛选结果，排序可受全库词频影响。不会改动原主的正文、阅读热度或整理进度。

接收方暂时失联时，不涉及其可读范围的本库写入仍可继续。如果原绑定恢复后可能新增可读内容，请先恢复接收方核对，或撤销相应授权。

共享决定搜索时顺带提供哪些资料。同一账户下需要保密的内容应另行隔离。撤销影响后续查询，已经开始的查询可以正常返回，已交给聊天或另存的文字仍可能留存。正文中已有的摘录和链接文字也会被读到。请在授权前检查原文。能直接操作本机文件或执行管理命令的程序仍受系统账户权限约束。

## 在本机管理角色间的共享授权

`echomemo share --home <运行根>` 管理同一运行根下的正式 `profiles` 角色。命令行仍按单项权限列出和撤销，面板创建的同组权限带有相同的 `operation`。两端须先初始化。`--owner` 和 `--recipient` 填角色目录名，例如 `alpha` 和 `beta`。授权沿指定方向生效。确认后，固定连接可以在线检索并精读获准内容。

| `--scope` | 授权范围 |
| --- | --- |
| `library` | 来源角色整个记忆库，也涵盖以后加入的记忆 |
| `topic` | `--node-id` 指定的主题及直接挂在该主题下的详细记忆，随挂接关系变化 |
| `detail` | `--node-id` 指定的单条详细记忆 |

例如，给 `beta` 开放 `alpha` 的 `shift` 主题。先在本机终端查看预览。`markdown` 保留当前文件的 Markdown 原文，可能含私密摘录。`prior_grant_ids` 列出每条记忆已适用的其他授权。请避免将预览送入共享终端、记录或聊天。

```powershell
$local = '../EchoMemoLocal'
$pair = @('--owner', 'alpha', '--recipient', 'beta')
$scope = @('--scope', 'topic', '--node-id', 'shift')
$preview = uv run echomemo share --home $local preview @pair @scope | ConvertFrom-Json
$preview | Format-List owner, recipient, scope, node_id
$preview.nodes | Format-List id, title, prior_grant_ids, markdown
$preview.warnings
```

确认正文、双方角色和授权范围后，用同一次预览的 `version` 和 `preview_token` 提交。账本版本、来源内容或库身份发生变化时，需要重新预览。共享跟随库和记忆编号。编辑器替换保存、同库移动文件都会延续分享。若删除后复用编号，先取消原分享或改用新编号。

```powershell
$grant = uv run echomemo share --home $local grant @pair @scope --expected $preview.version --preview-token=$($preview.preview_token) --yes | ConvertFrom-Json
uv run echomemo share --home $local effective @pair
```

`list` 列出保存的授权和账本 `version`。`effective` 列出当前范围，逐条给出 `grant_ids`，并在 `suspended` 中列出暂停项。每项授权的 `loses_if_revoked` 和 `retained_if_revoked` 分别列出撤销后会失去和仍可访问的记忆 ID。下面以刚才建立的授权演示撤销。撤销无法收回此前已交付的内容。

```powershell
$ledger = uv run echomemo share --home $local list | ConvertFrom-Json
$ledger.grants | Format-Table
uv run echomemo share --home $local revoke --grant-id $grant.grant_id --expected $ledger.version
uv run echomemo share --home $local export --output ../echomemo-share-audit.json
```

**为什么取消后对方还能看？** 假设一篇记忆同时放在“工作”和“学习”两个主题里，这两个主题都分享给了同一个人。取消“工作”后，对方仍能从“学习”看到它。单篇和整库分享也各自有效。想彻底停止分享这篇记忆，请用 `effective` 查看还有哪些途径。

命令成功时向标准输出写入 UTF-8 JSON。业务失败时向标准错误输出 JSON 并返回非零退出码。`export` 需要尚不存在的目标文件，导出的文件仅供人工核对。授权账本保存在当前系统账户的本机状态目录，Windows 默认在 `%LOCALAPPDATA%\echomemo\sharing`，独立于运行根的备份。整机还原时保持相关服务停止。在恢复后的环境重新运行 `list`，用对应的 `version` 执行 `echomemo share --home <运行根> reset --expected <version> --yes`，确认清空授权后再启动客户端。需要的授权重新预览和确认。

只备份 `export` 导出的清单。不要用旧的内部设置文件恢复分享。每个运行根使用一份 `ledger.sqlite3`。升级前请停止旧进程，升级后核对分享清单。请勿混用新旧程序。遇到损坏时先停用这个运行根的全部进程，核对错误中给出的专用目录，把整个目录移到别处留存，再从空设置重新确认。若还原了旧设置，程序无法自行发现，须按上一段先清空。清单包含角色名和记忆编号，请妥善保管。
