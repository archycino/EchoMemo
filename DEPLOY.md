# EchoMemo 部署与维护指南

适用于 Windows x64 试验包。可以自己操作，也可以把本文和选定的 ZIP、SHA-256 一起交给能操作电脑的助手。首次使用先校验、解压，再按下面的说明准备 PowerShell。命令中的路径请替换成实际值。

| 任务 | 操作 |
| --- | --- |
| 第一次用 | [准备一个角色，启动后台，接入聊天软件](#首次安装) |
| 已经能用 | [增加软件或角色](#增加软件或角色) · [排错和备份](#日常维护) |
| 迁移或换版本 | [恢复备份](#备份与恢复) · [升级与回退](#升级与回退) |
| 只查参数 | [命令速查](#命令速查) |

## 准备工作

### 系统要求

Windows 10/11 x64。包内已有 Python 和应用依赖，电脑需要 Microsoft Visual C++ v14 x64 运行库。首次安装和升级时，在解压目录打开 PowerShell，执行 `.\EchoMemo.exe --help | Out-Host`。能正常显示帮助且 `$LASTEXITCODE` 为 `0` 就无需另装。

**工作台浏览器。** 桌面图标用系统默认浏览器打开本机网页。请使用新版 Edge、Chrome 或 Firefox 并启用 JavaScript。部分全新 Windows 10 的默认浏览器仍是 IE 11，预装的 Edge 也可能太旧。若页面停在打开提示或一片空白，先用 `panel status` 确认后台，再将地址栏中的完整网址复制到同一台电脑的新版浏览器中打开。换浏览器无需重建记忆库。需要修改系统默认浏览器时先征得用户同意。

如果提示缺少 `vcruntime140.dll`、`vcruntime140_1.dll` 或找不到运行库入口点，从[微软官方下载页](https://learn.microsoft.com/zh-cn/cpp/windows/latest-supported-vc-redist?view=msvc-170)选择 **X64**（[直接下载](https://aka.ms/vc14/vc_redist.x64.exe)），安装或修复后按系统提示重启，再重试上面的命令。已有 x86 版时也需要 x64 版。无需安装 Visual Studio 或单独下载 DLL。

EchoMemo 由 [ArchyCino](https://github.com/archycino/echomemo) 以 [MIT 许可](LICENSE)发布。第三方组件见[随包说明](third_party/README.md)。

### 目录分离

| 位置 | 存放内容 | 注意事项 |
| --- | --- | --- |
| 程序目录（如 `D:\EchoMemo`） | `EchoMemo.exe`、`app\<版本>\`、`deployment\current.txt`、随包图标（`deployment\*.ico`）、`examples\` | 首次 `bind` 生成 `deployment\default.json`，保存本机默认角色绑定。升级时不得覆盖 |
| 记忆目录（如 `D:\EchoData`） | 角色目录（`profiles\<编号>\` 或 `demo\<编号>\`），内含 `config.toml`、`Memory\`、`.data\`、`.echomemo-initialized` | `.data\` 保存索引、事务、回收站和变更历史，不可当作缓存清空 |
| 本机状态目录 | Windows 默认位于 `%LOCALAPPDATA%\echomemo\panel\`（后台状态与日志）、`%LOCALAPPDATA%\echomemo\sharing\`（共享授权账本） | 共享账本不可直接拷回旧文件恢复，见「备份与恢复」 |

### 核心机制

- **后台独立运行，聊天软件只负责连接。** EchoMemo 后台与系统托盘独立于聊天软件运行。关闭工作台网页后聊天仍可正常使用，退出后台后才会停止服务。MCP 不会自动拉起后台，必须先启动后台再连接。
- **默认绑定与 MCP 相互独立。** `bind` 写入的 `deployment\default.json` 决定双击 `EchoMemo.exe`、桌面快捷方式、登录自启及默认 `panel` 命令所用的角色。给聊天软件注册 MCP 时，始终使用 `doctor --mcp-args` 生成的固定角色参数。

### PowerShell 调用方式

1. **同步调用 `EchoMemo.exe` 并检查退出码。** `EchoMemo.exe` 是 Windows GUI 入口，在 PowerShell 中直接执行会立即返回而不等待结束。所有命令必须通过管道或捕获输出等待完成，并检查 `$LASTEXITCODE`。任一步失败先解决当前问题，不要跳过继续。

   ```powershell
   $exe = (Resolve-Path -LiteralPath '<程序目录>\EchoMemo.exe').Path
   [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
   function Invoke-EchoMemo {
       $result = & $exe @args | Out-String
       if ($LASTEXITCODE -ne 0) { throw "EchoMemo 执行失败，退出码 $LASTEXITCODE" }
       $result
   }
   ```

   自动化测试要分开记录标准输出和标准错误。首次建索引时，分词依赖可能在标准错误输出 `SyntaxWarning`。若外层 PowerShell 因此中断，先查退出码、目标目录和已有配置，按下文的「中断重试」接回已建角色。

2. **只合并、不覆盖。** 编辑客户端配置与规则文件前先备份原件。只维护 `echomemo` 这一项，保留原有其他服务、设置、注释和手改内容。禁止未经确认覆盖已有角色目录、原文、默认绑定或指向别处的同名快捷方式。
3. **整包校验。** 仅凭版本号或文件名无法区分同版的不同构建。安装和升级前，必须用 `Get-FileHash -Algorithm SHA256 -LiteralPath <ZIP路径>` 核对整包与配套 SHA-256。缺少发行包或校验值时先向用户说明并暂停。

## 命令速查

以下命令均通过 `Invoke-EchoMemo`（或以管道同步调用 `$exe`）执行，路径参数优先使用绝对路径。完整参数可用 `Invoke-EchoMemo <子命令> --help` 随时查看。

| 用途 | 命令 | 关键说明 |
| --- | --- | --- |
| 新建角色 | `init --home <数据根> --env <profiles\|demo> --profile <编号> [--name <显示名>] [--user-label <称呼>] [--identity <介绍>]` | `--profile` 长度 1–64，仅限 ASCII 字母、数字、`-`、`_`（首字符为字母或数字，避开 Windows 保留名）。传 `--identity` 创建全文常驻的「我是谁」主题。省略则建空库 |
| 导入纯文本建角 | `init --from-markdown <Markdown目录> --home <数据根> --env <profiles\|demo> --profile <编号> [--name <显示名>] [--user-label <称呼>]` | 导入后自动建索引。不可与 `--identity` 同用 |
| 维护规则块 | `init --rule-file <规则文件路径>` | 须单独执行，不可与建角参数混用。只维护 EchoMemo 标记块，保留块外内容。卸载加 `--uninstall`，可选技能另行管理 |
| 安装可选整理入口 | `init --rule-file <规则文件路径> --skill-dir <宿主技能根目录>` | 将 `echomemo-dreaming/SKILL.md` 装到选定技能目录。已有不同文件时保留原件并报错。未安装技能也可用 MCP 的 `dream_digest` 获取当前角色的指南 |
| 核对配置 | `doctor --config <cfg>` | 只读校验运行环境、SQLite FTS5、配置与路径 |
| 生成 MCP 参数 | `doctor --config <cfg> --mcp-args` | 输出固定角色的 JSON 字符串数组（含配置绝对路径与 `--library-id`），角色须已初始化 |
| 绑定默认角色 | `bind --config <cfg> [--library-id <库ID>]` | 首次无默认绑定时自动为新库建索引。更换已有默认角色时必须显式传入目标 `--library-id` |
| 初始化 / 重建索引 | `rebuild --config <cfg>` | 用于初始化非默认新角色或全量重建索引。`--from-markdown` 会更换库标识并另存原运行数据，见下文恢复说明 |
| 管理后台与工作台 | `panel <open\|start\|status\|stop\|restart\|logs>` | 默认操作绑定角色。操作其他角色须同时带 `--config <cfg> --library-id <库ID>`。同后台加载多个同环境角色可重复加 `--also-config <cfg2>` |
| 登录自启 | `startup <status\|on\|off>` | 管理当前用户 Startup 目录中默认后台的静默启动入口，返回 JSON 状态 |
| 导出共享清单 | `share --home <数据根> export --output <新文件路径>` | 导出跨角色共享授权清单留档。另支持 `list` 与 `reset --expected <version> --yes` |

## 首次安装

1. **先摸清现状，再一次性确认选择。**
   - 仅在用户指定范围内检查：是否已有 EchoMemo 安装、已有角色的 `config.toml`、正在运行的工作台，以及目标聊天软件的 MCP 配置和实际生效的规则文件。已有安装优先复用。
   - 使用用户已选的设置，缺失时再确认：程序目录、记忆目录（可放另一块盘）、角色方案（沿用已有 / 试用示例角色 / 新建角色）、要接入哪些聊天软件及作用范围（仅当前项目还是全局）、是否随系统登录启动后台。
   - 新建角色时向用户确认名字、对用户的称呼以及期望的相处方式。可只给名字，以后再补。把用户明确表达的内容整理成简短原文作为介绍，不要补造经历。沿用当前助手相处方式但尚无 EchoMemo 角色时，请用户确认拟写入的新角色介绍。其他记忆软件的旧数据迁移单独办理。

2. **校验并解压程序。**
   - 从用户给出的仓库的 Releases 或用户指定的位置取得同一次发布的 `EchoMemo-<版本>-windows-x64-preview.zip` 和同名 `.zip.sha256`。GitHub 自动生成的 Source code 压缩包不含 Windows 运行环境。缺少发行文件时向用户索取，不要直接运行来源不明的同名包。
   - 按上文核对文件名和整包 SHA-256，校验一致后再解压到选定的可写目录。按包内 `DEPLOY.md` 的[系统要求](#系统要求)试运行并准备好 `Invoke-EchoMemo`，再创建角色。

3. **准备角色（三选一）。**
   - **试用示例角色**可用下面的命令。已有配置时直接沿用，首次导入应见 `copied=64`、`indexed=64`、`topics=16`。查看 `issues`，遇到异常先核对原文。首次导入后，将示例的 `Vault` 目录复制到 `$cfg` 所在目录，再按[示例配置](examples/shawujing/README.md)合并 TOML 字段。保留已有字段，避免重复表头。

     ```powershell
     $dataRoot = 'D:\EchoData'
     $sample = Join-Path (Split-Path $exe) 'examples\shawujing'
     $cfg = Join-Path $dataRoot 'demo\shawujing\config.toml'
     if (-not (Test-Path -LiteralPath $cfg)) {
         $memory = Join-Path $sample 'Memory'
         Invoke-EchoMemo init --from-markdown $memory --home $dataRoot --env demo --profile shawujing --name '沙悟净（示例）'
     }
     ```

   - **新建个人角色**：选定未使用的英文/数字编号运行 `init`（`--env profiles`）。只给名字时介绍只写名字并省略 `--user-label`。用户明确从空库开始时省略 `--identity`。新角色默认时区为 `UTC`、默认监听 `127.0.0.1:9726`，可按用户所在时区在 `config.toml` 的 `[memory]` 中补充 `timezone`（如 `Asia/Shanghai`），按需在 `[server]` 调整 `port`。

     ```powershell
     $dataRoot = 'D:\EchoData'
     $cfg = Join-Path $dataRoot 'profiles\atlas\config.toml'
     Invoke-EchoMemo init --home $dataRoot --env profiles --profile atlas --name '星图' --identity '我叫星图。'
     ```

   - **接回已有角色或中断重试**：将 `$cfg` 指向原 `config.toml` 的绝对路径，先只读核对角色名、数据位置和已有 Core，禁止重建或用样例替换。仅在用户明确要求时修改已有记忆。

4. **核对、绑定并启动独立后台。**
   下面的命令用于首次绑定或接回同一默认角色。`panel status` 能报告未启动或版本不符，须看输出中的实际状态。端口被占时先核查服务归属，并行服务可在各自 `[server]` 设置不同的 `port`。

   ```powershell
   Invoke-EchoMemo doctor --config $cfg
   Invoke-EchoMemo bind --config $cfg
   Invoke-EchoMemo panel start
   Invoke-EchoMemo panel status
   [string[]]$mcpArgs = Invoke-EchoMemo doctor --config $cfg --mcp-args | ConvertFrom-Json
   $mcpArgs
   ```

   已有其他默认角色时可[另加一个角色](#增加软件或角色)。要更换默认角色，先用原绑定停掉原后台。初始化新角色后核对 `doctor --mcp-args` 中的库标识，再用 `bind --config $cfg --library-id <目标库ID>`。`bind` 只更新默认绑定，已启动的进程和宿主配置需要另行切换。

   - **桌面快捷方式**：在桌面创建名为 `EchoMemo` 的快捷方式，目标为程序目录中的 `EchoMemo.exe`，参数留空，工作目录为程序目录，图标使用随包 `deployment\` 目录中的 `.ico` 文件（若有多个先核对选用）。若同名快捷方式已指向别处或带有参数，先核对，不要覆盖。
   - **随登录启动**：先用 `startup status` 检查现状，按用户意愿执行 `startup on` 或 `startup off`，再用 `startup status` 核对。若系统启动应用设置（如 Windows「设置 → 应用 → 启动」）禁用了该入口，提醒用户核对并在下次实际登录后检查托盘。

5. **接入聊天软件（通用原则）。**
   - 对用户选定的每个聊天软件分别操作，按该软件自身的配置文件规范和规则加载机制完成接入：
     - **获取固定参数**：使用上一步的 `$mcpArgs`，形如 `["mcp","--config","配置绝对路径","--library-id","库标识"]`。保留示例中的 `[string[]]`。在 Windows PowerShell 5.1 中把参数嵌进配置再转成 JSON 时，未经转换的结果可能变成带 `value` 和 `Count` 的对象。写后检查实际文件中的参数是数组。
     - **注册 MCP 服务**：在选定作用范围（项目级或全局）的配置文件中，仅合并一个名为 `echomemo` 的本地 **stdio** 服务——可执行文件填 `$exe` 的绝对路径，参数原样填入刚生成的字符串数组，保留其中的配置绝对路径和 `--library-id`，不要把整条命令拼成单个字符串。同一助手/同一作用范围内只启用一个 `echomemo` 连接。若同名连接已指向别的库，先与用户确认范围。重装时沿用原来的固定绑定。需要更新参数时，先核对库 ID 与原记录相同。
     - **确保工具直接暴露**：若目标软件对本地 MCP 提供会把工具包装成代码执行而非直接暴露工具的模式，关闭该模式，让助手能直接发现并调用记忆工具。
     - 用 `init --rule-file <绝对路径>` **安装唤醒和查读规则**，路径填宿主实际加载的规则文件。`memory_boot`、`memory_browse` 和 `memory_read` 的通用用法都写在该文件的 EchoMemo 标记块中。命令不会查找宿主文件，建角色也不会自动安装规则。文件已有手改 EchoMemo 块时先保留定制文字。若已有其他记忆系统的启动规则，先与用户约定当前范围，或使用独立项目和配置。每个作用范围只保留一份 EchoMemo 规则。
       - **Codex** 项目接入通常在目标项目根目录的 `AGENTS.md` 安装规则。全局接入用 Codex 用户目录的 `AGENTS.md`（默认 `~/.codex`，可由 `CODEX_HOME` 指定）。同级有生效的 `AGENTS.override.md` 时安装到该文件。MCP 在相应 `config.toml` 合并 `[mcp_servers.echomemo]`，分开填 `command` 和 `args`。项目 `.codex/config.toml` 须由宿主信任该项目才会加载。见 [Codex 规则](https://learn.chatgpt.com/docs/agent-configuration/agents-md) 和 [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)。
       - **OpenCode** 项目接入通常使用目标项目根目录的 `AGENTS.md`，全局用用户配置目录的 `AGENTS.md`（默认 `~/.config/opencode/AGENTS.md`）。OpenCode 2 在 `opencode.json` 或 `opencode.jsonc` 的 `mcp.servers.echomemo` 下设 `type: "local"`、`codemode: false`，`command` 数组首项为入口路径，之后接生成的参数。见 [OpenCode 规则](https://opencode.ai/docs/instructions) 和 [OpenCode MCP](https://opencode.ai/docs/mcp-servers)。
       - 默认安装完整规则。角色已有在唤醒中完整可见的《我怎样回忆和记录》时，可加 `--boot-only`，保留启动、查读和记录指引。若需要可选整理技能，可加 `--skill-dir` 指向宿主实际读取的技能根目录，例如 OpenCode 项目内的 `.opencode/skills`。见 [OpenCode 技能](https://opencode.ai/docs/skills)。
   - 完成后按软件机制重载连接和规则。客户端需要重启时，明确请用户重开。

6. **验收并向用户交付。**
   - **工作台核对**：双击桌面图标，确认页面能显示和打开原文。只有 HTTP 响应时继续检查[浏览器](#系统要求)。核对宿主连接状态中已连的软件与角色，并在唤醒设置/预览页面核对角色介绍。
   - **新聊天唤醒和查读验收**：从生效范围新开聊天，自然提问（不要把预期答案或工具名写进问题，例如问平时怎么称呼、希望怎样给建议），核对实际调用了 `memory_boot`、命中目标库和正确角色，且回答与约定一致。再用一条唤醒简报只有标题或摘要的旧记忆提问，核对助手是否浏览或检索后打开了正确原文、答出只在原文里的事实。
   - **跨聊天写读验收（按需）**：经用户同意记录一条可长期保留的约定，换新聊天提问复核。若客户端要求用户批准写入而结果被取消或拒绝，如实说明尚未保存，待用户确认后再试。核对写入回执、原文与新聊天实际回答。
   - **如实交付**：向用户说明桌面入口、记忆目录、自启选择以及实际验证过的软件。仅做到连接或预览成功时，如实记录已通过步骤并标注新聊天结果仍待查。只能由用户重开客户端的，写明重开后问什么、预期答什么。

## 增加软件或角色

- **同一角色多接一个聊天软件**：直接复用现有后台与同一份 `doctor --config $cfg --mcp-args` 参数，按首次安装的第 5、6 步接入并验收。
- **同机新增其他角色（保留原默认绑定）**：
  1. 用 `init` 创建新角色，再运行 `rebuild --config <新cfg>` 完成首次初始化（通过 `init --from-markdown` 导入的已自带索引，可跳过 `rebuild`）。
  2. 执行 `doctor --config <新cfg> --mcp-args` 取得该角色的连接参数与 `--library-id`。
  3. 选择运行方式：
     - **共用同一后台**（同数据根、同环境、同端口）：启动或重启时用 `panel restart --also-config <新cfg>` 一并加载。每次启动或重启须列全附加角色。默认登录启动仅加载绑定角色。
     - **独立后台**：在 `<新cfg>` 的 `[server]` 设未占用的 `port`，通过 `panel start --config <新cfg> --library-id <库ID>` 单独启动。
  4. 按首次安装的第 5、6 步，在独立的项目或客户端配置中接入该角色并验收。

## 日常维护

### 运行状态与排错路线

- 排错顺序：`panel status` 查后台状态 → `panel logs` 看最近一次启停日志 → `doctor --config <cfg>` 核对配置与环境。连接数统计的是 MCP 连接，共用连接的多个聊天可能只显示一个。收到 `delivery_unknown` 时先查实际原文和写入收据，避免重复追加。
- **托盘与自动恢复**　后台就绪后，Windows 通知区域会出现 EchoMemo 图标，可能收在隐藏图标里。单击或右键查看运行状态和助手连接，双击打开工作台。默认部署可以勾选「开机自启」，让后台随 Windows 登录启动。退出会关闭后台，并保留下次登录时的启动选择。遇到异常，托盘在 1、3、10 秒后依次重试，仍未恢复时可以在菜单里手动重试。
- **重连与配置变更**：后台恢复后若聊天软件显示断开，或重连后看不到记忆工具，请在客户端重连并新开聊天核对身份。改过端口或配置后执行 `panel restart`。角色路径或库标识变更后，重新运行 `doctor --config <cfg> --mcp-args` 更新客户端连接并验收。

### 备份与恢复

- **完整备份**（保存在程序版本目录之外）：
  1. 结束聊天写入与外部编辑，执行 `panel stop` 并用 `panel status` 确认后台已完全停止。
  2. 复制整个角色目录（含隐藏项、`config.toml`、`Memory`、`.data`）、独立外部笔记目录、程序目录的 `deployment`，以及各客户端配置与规则文件。
  3. 若有共享，用 `share --home <数据根> export --output <新文件路径>` 导出清单留档。记录多角色启动参数，以及启用过的向量接口和密钥保管位置。
  4. 保留本次使用的安装包、SHA-256 和程序版本。多个独立后台分别停止并核对。仅带走纯文本时，复制 `Memory` 中的 Markdown 和相对目录，用 `init --from-markdown` 导入新角色即可。

- **同版恢复**。先保留现状，停掉所有写入端，用原版本恢复完整角色和外部笔记。原路径可沿用对应的 `deployment` 和客户端配置，换路径时重新核对 `vault_dir`、绑定和 `doctor --mcp-args`。不要同时启动同一库的两个副本。
  1. 启动前核对分享和向量设置。返回旧路径时原授权可能再次生效，启用的向量接口可能自动收到变化的原文。用 `share --home <数据根> list` 查看当前授权，按清单逐项核对。不要覆盖本机共享账本。只有决定撤销该根下的全部授权时才用 `reset --expected <当前version> --yes`，再按需要重新授权。
  2. 按首次安装第 4 至 6 步重新连接，核对库标识、原文、收据、变更历史和整理进度。恢复配置时保留宿主中无关的改动。
- **只剩原文和配置**。优先导入新角色。若要原地重建，先备份，核对原文完整且无待恢复写入，再停机执行 `rebuild --config $cfg --from-markdown`。新库不继承旧历史、回收站、收据和整理进度。核对返回的备份位置、解析问题和新库标识，重新绑定并更新所有客户端。平时刷新索引用普通 `rebuild --config $cfg`。

## 升级与回退

本版 0.5.6 使用数据库格式 8、后台接口 v10。客户端与后台一起更新。数据库格式不兼容时另建角色导入 Markdown，保留原库和原程序。

1. **先读说明与核兼容性**：阅读目标版本随包说明，核对整包 SHA-256、存储格式和后台接口兼容性及入口变化。缺少升级说明或兼容性未经确认时，保留原部署不动。
2. **副本先试**：在独立目录和角色副本上试跑新版，确认唤醒、查读与写入正常。
3. **停机与完整备份**：关闭旧 MCP 连接，用旧入口执行 `panel stop`，再用 `panel status` 确认旧后台退出。若是前台启动的服务，回到启动它的终端按 Ctrl+C。按「日常维护」做好完整备份，保留旧版程序、入口与图标。旧版支持登录启动时记下 `startup status`。0.5.5 没有 `startup` 命令，升级和回退时跳过该版本的自启命令，另行核对用户已有的启动项。
4. **切换程序（保留 `deployment\default.json`）**：不得用新包的默认部署文件覆盖本机角色绑定。结合新版变化选择切换方式：
   - **沿用原安装目录**。新版使用不同版本的 `app\<版本>\` 且目标目录尚不存在时，将新版的运行时目录、入口程序、随包图标和 `DEPLOY.md`、`LICENSE`、`third_party\`、`examples\` 放入原目录，保留旧版运行时目录，再更新 `deployment\current.txt` 指向新版本。桌面快捷方式、自启入口和各客户端 MCP 路径可保持不变（图标文件名变化时同步更新快捷方式图标）。同版本但 SHA-256 不同的包应解压到新目录，避免混用运行时文件。若包结构有变化，以新包随附说明为准。
   - **切换至新安装目录**：解压后用新入口对原角色重新 `bind`，核对库 ID 与原记录一致。同步更新桌面快捷方式及所有客户端 MCP 中的 `$exe` 路径。旧入口若开启了登录启动，先用旧入口执行 `startup off`，再用新入口执行 `startup on`，分别核对状态。
5. **同步规则并验收**：若新版更新了托管规则或协议，按原规则路径和原选项重跑 `init --rule-file`，包括原来选用的 `--boot-only`。安装新版整理入口遇到内容不同的 `SKILL.md` 时，先另存原件并保留所需定制，再重跑安装。启动新版后台并重连客户端，在新聊天核对库标识、旧记忆、手改规则和一次写后复问。
6. **失败回退时**，关闭新版 MCP 连接并用新入口停止后台，若切换过登录入口先关闭新版的登录启动。单独另存升级后新增或修改的记忆，从升级前备份恢复匹配的旧版程序、指针、角色绑定、角色目录、桌面入口及客户端配置与规则。按原设置恢复旧入口的登录启动，启动旧版并核对同一条旧记忆，再决定怎样补回升级后新增的内容。共享授权按「日常维护」重新核对。
