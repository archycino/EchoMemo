# EchoMemo

让你的 AI 助手在新的聊天里，仍能想起你们说过的事。记忆原文保存在你选的电脑文件夹里，你随时可以打开、修改和带走。

比如，你告诉助手「下次出差，记得提醒我带读卡器」。过几天换个聊天问「明天出差，行李还有什么要检查的？」助手可以翻到上次的约定，提醒你检查读卡器。你也能在工作台里看到它究竟记下了什么。

## 平时怎么用

- **接着上次聊。** 给助手起个名字，告诉它怎么称呼你、你们习惯怎样交流。每次开启聊天，它都可以先读到这些约定。
- **找回一件事。** 说出人名、主题或你记得的一句话，让助手去找原文。你也可以双击 EchoMemo 图标，按日期或主题自己翻。
- **改正和整理。** 记错了可以直接编辑。想回顾一段时间的经历，可以请助手整理，再到工作台查看它改过什么。
- **保管自己的记忆。** 每个角色有自己的记忆文件夹。原文是普通文本文件（Markdown），用文本编辑器就能读。整个复制角色的 `Memory` 文件夹，可以带走原文、主题和关联。要连同设置和修改记录一起搬家，可以请助手做完整备份。

## 先看一个例子

沙悟净是 EchoMemo 的标准示例角色。你可以翻看他记下的取经经历、师徒关系和行囊变化，也可以请助手找一找，同一件事前后是怎么变的。[打开沙悟净的示例记忆](examples/shawujing/README.md)

## 请助手安装

Windows 10/11 x64 试验包已包含 Python 和应用依赖。电脑需要 Microsoft Visual C++ v14 x64 运行库，缺少时按[部署指南](DEPLOY.md#系统要求)安装一次即可。工作台请用新版 Edge、Chrome 或 Firefox 打开。

把仓库地址和下面这句话发给能操作这台电脑的 AI 助手。如果仓库的 Releases 暂时没有试验包，请同时提供 Windows ZIP 和配套的 `.sha256` 文件。

> 请帮我安装 EchoMemo，先和我确认程序、记忆放在哪里，用哪个角色，接入哪个聊天软件。核对安装包的 SHA-256 后，按包内的 `DEPLOY.md` 配置，最后帮我验证新聊天能记得刚才约定的内容。

装好后，平时照常聊天即可。双击 EchoMemo 图标可以看记忆，关掉网页后助手仍能使用后台。Windows 试验包在通知区域显示 EchoMemo 托盘图标，单击或右键可查看运行状态和助手连接、设置随登录启动，或退出后台。双击直接打开工作台。工作台顶栏的「使用说明」里可以查到各项操作。

[安装与维护指南（DEPLOY.md）](DEPLOY.md) · [Windows x64 试验包 v0.5.6](https://github.com/archycino/echomemo/releases/download/v0.5.6/EchoMemo-0.5.6-windows-x64-preview.zip) · [SHA-256 校验文件](https://github.com/archycino/echomemo/releases/download/v0.5.6/EchoMemo-0.5.6-windows-x64-preview.zip.sha256)

## 作者与许可

[ArchyCino](https://github.com/archycino) · [EchoMemo 源码仓库](https://github.com/archycino/echomemo) · [MIT 许可](LICENSE)

第三方组件保留各自的许可。详见[随包说明](third_party/README.md)和[工作台依赖清单](src/echomemo/static/licenses.md)。
