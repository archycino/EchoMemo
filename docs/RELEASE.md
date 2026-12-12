# 构建与发布

[开发环境和示例库](../CONTRIBUTING.md#用沙悟净试跑) · [专项回归](EVALUATION.md) · [Windows 安装与回退](../DEPLOY.md)

从同一份审核过的源码在仓外新目录构建。记录源码提交或逐文件哈希、整包 SHA-256、验证环境、实际通过的项目与未验证项。同版本重新构建也要单独记录。

## 构建 Windows x64 试验包

| 位置 | 用途 |
|---|---|
| 本仓库 | 修改 `src/echomemo/` 中的引擎、`web/` 中的工作台、`scripts/windows_entry/` 中的 Windows 入口与图标，以及部署指南和构建脚本。工作台编译后更新到 `src/echomemo/static/`。 |
| 仓外的 `builds/<版本>/<本次构建>/` | 保存一次完整构建的 ZIP、SHA-256 和对应的验证记录。仓内 `dist/` 可能留着旧版本。查当前包要看构建记录。 |
| 解压目录、角色目录和临时目录 | 解压目录用于运行程序。角色目录保存配置和记忆。临时目录用于编译、组装或隔离试验。 |

在 Windows x64 构建机准备 Python 3.12、uv、Windows PowerShell、系统 .NET Framework 4.x 编译器和 [Microsoft Visual C++ v14 x64 运行库](../DEPLOY.md#系统要求)。先在 `web` 运行 `npm ci` 和 `npm run build`，再回项目根目录运行下列命令。将成品、构建缓存和试用角色放在源码目录以外。

```powershell
$version = (uv version --short).Trim()
$buildDir = Join-Path "../EchoMemoLocal/builds/$version" (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
& .venv/Scripts/python.exe -I scripts/build_windows_bundle.py --output-dir $buildDir --cache-dir ../EchoMemoLocal/builds/.cache
```

脚本验证固定 CPython 发行件的 SHA-256，按 `uv.lock` 选择 Windows 运行依赖，构建本项目 wheel 和含图标的 GUI 入口，输出 ZIP 及其 SHA-256。构建中的临时子目录由脚本创建并清理。发布 ZIP 前核对安装的程序文件清单、内容和随包资源。若输出目录已有同名包或校验文件，构建会停止。已有 Python 归档和 uv 缓存时可加 `--offline`。消费者从 ZIP 解压运行。按[部署说明](../DEPLOY.md)新建或接入试用角色，在含中文和空格的路径复验独立双击、连接显示、退出宿主后工作台继续读写、关闭页面后 MCP 继续访问。停止 EchoMemo 后再接入，核对服务保持停止及原文不变。另查版本、库 ID、进程复用和端口冲突。独立发布试用使用从干净源码构建的同一份候选文件。

**运行库与许可。** 构建脚本解压 CPython 时排除两份 VC Runtime DLL，打包时检查依赖是否又带入运行库。ZIP 根目录须有 [LICENSE](../LICENSE) 和 [third_party](../third_party/README.md)，源码包与 wheel 也要保留项目许可。更换 Python 或原生依赖后，重新核对系统依赖、入口提示和第三方许可。在未装运行库的机器上先检查缺库提示，再按部署指南从微软安装并重试。不要从构建机复制 DLL 到包里。[微软再分发说明](https://learn.microsoft.com/zh-cn/cpp/windows/redistributing-visual-cpp-files?view=msvc-170)

Windows 入口嵌入 `scripts/windows_entry/EchoMemo.ico`，随包的快捷方式图标使用同一份 ICO，文件名带内容散列。浏览器标签页用 `web/public/favicon.svg`，与 Windows 入口同为浅白圆角方底。更新时运行前端构建并递增 `web/index.html` 中的图标版本参数，再分别核对桌面快捷方式、资源管理器里的 EXE 小图标和浏览器标签页。

首次建库时，恢复表和库身份在同一事务初始化。只开索引也可预览分享或删除空角色。已建库缺少恢复表时，打开、复制和删角应停止，避免用新空表掩盖丢失的记录。回归见 `test_profile_copy.py`、`test_sharing.py` 和 `test_panel.py`。

## 独立安装 wheel

Windows 试验包已含 Python。需要单独验证 Python 包时，使用下面的独立环境。先按[试跑步骤](../CONTRIBUTING.md#用沙悟净试跑)准备 `$local` 和 `$cfg`。本例构建源码包和 wheel，使用新的安装位置。

```powershell
$version = (uv version --short).Trim()
$dir = Join-Path $local "builds/$version/$(Get-Date -Format 'yyyyMMdd-HHmmss-fff')"
uv build --out-dir $dir
if ($LASTEXITCODE -ne 0) { throw '构建失败' }
$runtime = Join-Path $dir runtime
uv venv --python 3.12 $runtime
$python = Join-Path $runtime Scripts/python.exe
$deps = Join-Path $runtime requirements.txt
uv export --locked --no-dev --no-emit-project --output-file $deps
uv pip sync --python $python $deps
uv pip install --python $python --no-deps (Join-Path $dir "echomemo-$version-py3-none-any.whl")
uv pip check --python $python
& $python -m echomemo.cli doctor --config $cfg
```

把 wheel、导出的依赖清单和各自的 SHA-256 一起留存。换机器安装时先核对散列，再从创建独立环境这一步开始，直接使用保存的依赖清单，跳过构建和导出。安装完成后从开发目录以外运行上面的检查。

**升级时保留一条能走回去的路。** 先关闭所有写入端，包括旧的 MCP 连接、服务和外部编辑器。按[备份步骤](../CONTRIBUTING.md#稳定安装备份和恢复)备份整个角色、外部笔记和宿主配置，记下授权范围、启动参数、规则选项及手改内容。保留原程序，在另一个独立环境安装新版。先用副本演练，确认同版恢复能找回原文、写入收据和整理进度。只有 Markdown 时走文本导入。

切换时把服务入口、快捷方式和各宿主的 MCP 命令一起指向新环境。用 `doctor` 核对本地程序和角色，用 `panel status` 核对运行中的服务，双方都应使用 v10。按原选项更新规则和整理入口，见[宿主接入说明](MCP.md)。重新连接后在新会话核对唤醒身份、手改 Core、角色指南和一次实际查读。需要回退时先停新版，另存升级后的新内容，用原程序、原配置和升级前的完整备份一起恢复，重新核对授权，再决定怎样补回新增内容。

## 日常打开和停止工作台

**Windows 试验包。** 双击解压目录的 `EchoMemo.exe` 打开默认工作台。`EchoMemo.exe panel start` 适合登录时静默启动。两个入口复用当前后台。通知区域的图标由包内 Windows 程序提供。安装、登录启动开关和备份停机见 [DEPLOY.md](../DEPLOY.md)。下面的 Python 环境命令用于源码开发和单独安装 wheel。

在独立环境安装后，运行 `echomemo panel open --config <角色配置的绝对路径>`。第一次会准备单个新角色的索引，启动后台服务，并在浏览器打开指定角色。下次直接复用与指定角色和版本相符的服务。若端口已有其他服务，先核对角色、端口和程序版本。需要加载多个角色时，先初始化各角色，在启动、打开和重启命令中重复指定 `--also-config <配置路径>`。可在 `config.toml` 固定端口，快捷方式和宿主需使用相同的端口设置。

```powershell
$echo = Join-Path (Resolve-Path -LiteralPath $runtime).Path Scripts/echomemo.exe
$cfg = (Resolve-Path -LiteralPath $cfg).Path
& $echo panel open    --config $cfg
& $echo panel status  --config $cfg
& $echo panel logs    --config $cfg
& $echo panel restart --config $cfg
& $echo panel stop    --config $cfg
```

`start` 只启动服务。`restart` 按当前配置重启后台服务，端口修改后也可用。`stop` 会等待后台完成退出。如果启动或退出还在进行，稍后用 `status` 查看，或用 `stop` 继续等待。手动在终端运行的 `serve` 也可用于打开工作台，停止它请回到启动终端按 Ctrl+C。服务日志在当前用户的本机状态目录，`logs` 输出路径和最近一次启动与退出的记录。日志省略请求、记忆和密钥。配置改动、备份、搬家或升级前先按需要停止后台与宿主写入器。

**独立 Python 环境的桌面快捷方式。** 先用上面的入口成功打开一次，再运行下面的命令。快捷方式固定已安装程序、配置绝对路径和当前库标识。若重建后库标识变了，核对新库再建快捷方式。多角色可在 `$panelArgs` 末尾追加引用绝对路径的 `--also-config` 参数。

```powershell
$mcpArgs = & $echo doctor --config $cfg --mcp-args | ConvertFrom-Json
$panelExe = Join-Path (Split-Path -Parent $echo) 'echomemo-panel.exe'
$panelArgs = '--config "{0}" --library-id {1}' -f $cfg, $mcpArgs[-1]
$shell = New-Object -ComObject WScript.Shell
$desktop = $shell.SpecialFolders.Item('Desktop')
$linkPath = Join-Path $desktop 'EchoMemo.lnk'
if (Test-Path -LiteralPath $linkPath) { throw "Choose a different shortcut name: $linkPath" }
$shortcut = $shell.CreateShortcut($linkPath)
$shortcut.TargetPath = $panelExe
$shortcut.Arguments = "open $panelArgs"
$shortcut.Save()
```

**可选随 Windows 登录启动。** 在上述 PowerShell 中把 `$desktop` 的取值改成 `$shell.SpecialFolders.Item('Startup')`，把快捷方式的 `Arguments` 改为 `"start $panelArgs"`，另建这份快捷方式。它在登录后启动后台服务。删除启动目录里的这份快捷方式即可关闭登录启动。桌面入口可继续使用。

## 托盘、日志与恢复

**托盘实现。** `scripts/windows_entry/` 使用 WinForms 的 `NotifyIcon` 和 `ContextMenuStrip`。左右单击打开同一菜单，双击打开工作台。菜单显示后台运行状态与助手连接数，连接明细放在子菜单里。显示时先沿用上次结果，再通过 `TrayCommand` 异步调用 Python 启动器。实例记录、控制锁和回环认证统一由 Python 处理。登录启动沿用 `StartupShortcut` 和默认部署绑定。

**后台恢复。** 托盘等待工作进程退出和系统消息。异常退出后按 1、3、10 秒退避，稳定运行一分钟后在下次异常时恢复额度。主动退出先撤销恢复意图，等运行锁释放后退出托盘。系统注销时暂停恢复。

**后台日志。** `service_log.py` 沿用受管后台的 `service.log`，按 256 KiB 轮换，保留当前与上一段。记录启停、托盘恢复及少量服务故障。异常只保留类型和 EchoMemo 源码定位，已有后台警告根据固定消息采集。维护日志时排除请求内容、记忆正文、配置和凭证。「设置 → 后台日志」首次打开、刷新时通过同源 POST 读取最近 32 KiB，导出时读取两段保留记录。退出该页后停用读取。用 `tests/test_service_log.py`、`tests/test_launcher.py` 和工作台的后台日志浏览器测试核对。

**回归与性能验收。** 在 Windows 运行 `uv run --locked pytest -q tests/test_windows_bundle.py tests/test_windows_entry.py tests/test_launcher.py tests/test_portable.py tests/test_startup_shortcut.py tests/test_host_connections.py`。用新 ZIP、隔离角色和端口核对浅色空连接、深色多助手子菜单、异常状态和主动退出。单独采样托盘 PID，菜单收起后静置 60 秒，CPU 时间增量 ≤0.1 秒，读写操作增量均为零。登录开关使用临时 Startup 目录测试。实际登录另行核对。

## 验交付件

1. 对照本次输入逐项核对源码包内的测试、脚本、示例、文档、前端源码及静态产物。校验 wheel 和 ZIP 内的程序、示例、许可清单和校验文件。只在仓外解压运行。
2. 在独立的测试环境用 `uv export --locked --no-emit-project` 导出含开发依赖的清单，安装这些依赖和候选 wheel。从解压后的源码包目录运行 `python -m pytest -q -rs` 和 `python -X utf8 scripts/check_lookup.py`，核实导入来自该 wheel。在 `web/` 设 `ECHO_PYTHON` 为测试解释器绝对路径后运行浏览器回归。
3. 在隔离的 Windows 环境按 [DEPLOY.md](../DEPLOY.md) 从 ZIP 操作。单独验证首次安装、新聊天唤醒和复问、双角色、停机搬移、升级与回退。记录跳过项和失败。脚本直调 MCP 与聊天软件实际调用分开报告。

## 路径与搬移验收

- 从源码仓运行示例时，以 `../EchoMemoLocal` 作为示例根目录。虚构角色、独立环境和评测产物均放在源码仓外。文档和配置示例用相对路径，并注明基准。CLI 参数和 `ECHOMEMO_CONFIG` 以进程工作目录为基准。角色配置中的路径以 `config.toml` 所在目录为基准。
- 用虚构库验证正常启动、停机整目录搬移、搬移后的读写和独立副本。用不同进程工作目录验证相对路径。检查搬移后的正文、收据和整理进度。验收 MCP 时同时核对宿主的启动目录及配置选择。

## 第一次公开

1. 在仓外备份原仓历史、未提交文件、忽略文件和真实数据，试读备份。保留旧仓供私人追溯。
2. 在空目录逐项复制审核过的源码、配置示例、虚构样本、测试、通用脚本、说明和依赖锁。检查隐藏文件、文件名、链接、截图、作者和邮箱。不要复制旧 Git 元数据、角色、运行目录、私人规则、真实评测、客户端配置或构建缓存。
3. 仅用候选目录安装并跑全套测试，从随包沙悟净原文建独立副本，验证唤醒、读写、重启和错误连接。构建 wheel 和源码包，解包核对文件清单、正文和元数据。再把 wheel 安装到仓外独立环境验证。
4. 从审核后的文件建立无旧父提交的公开起点。核对暂存清单、差异、提交说明和作者，再检查全部待公开历史。只推选定的公开分支，不镜像推送，不携带旧分支或旧标签。之后在这个仓持续开发。

公开仓为 [archycino/echomemo](https://github.com/archycino/echomemo)。项目署名为 `ArchyCino`，自有代码使用 [MIT 许可](../LICENSE)。核对发布账号、仓库地址和提交邮箱，Git 提交里的作者信息不能证明当前登录的是发布账号。主分支保留通过验收的版本，开发和修复使用短分支。未准备公开的工作留在本地并另行备份。私人记忆仓独立管理。

## 每次提交、合并或推送前

- 用 `git status --short --ignored` 和 `git ls-files` 核对忽略规则与已跟踪文件。忽略规则不会移除已跟踪内容。
- 查看 `git diff`、`git diff --cached` 和 `git diff --check`。新文件逐个打开。真实路径、身份、私人记忆原文和运行产物必须留在仓外。
- 更新远端基线后，检查每个待推引用。例如对主分支用 `git log --format=fuller --stat origin/main..HEAD` 和 `git log -p origin/main..HEAD`。也检查合并提交、二进制、标签说明和最终文件树。首次公开没有远端基线，检查从根提交开始的全部历史。
- 任一中间提交含私人内容就停止推送。尚未公开的工作可在本地整理后重新逐项检查。已推送的内容可能已有副本，后续删除或压缩不能保证撤回。
- 回归通过后合入主分支。发布时同步 `pyproject.toml`、`uv.lock`、安装示例和变更说明，按需打标签。核对源码、Python 包和 Windows ZIP 的许可与署名一致。
