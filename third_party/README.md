# Windows 发行包的第三方许可

EchoMemo 自有代码的 [MIT 许可](../LICENSE)由 ArchyCino 授予。各依赖沿用自己的许可。解压后，Python 依赖随附的许可位于 `app/<版本>/Lib/site-packages/` 下各自的包或 `.dist-info/` 目录，工作台依赖清单位于该目录下的 `echomemo/static/licenses.md`。本目录补充上游安装包中缺少的许可。

## jieba

Windows 发行包附带的 jieba 0.42.1 来自 `uv.lock` 固定的 PyPI 源码包。该源码包未附许可原文。随包的 [jieba-0.42.1.LICENSE](jieba-0.42.1.LICENSE) 按上游 v0.42.1 发布提交保留原始字节，SHA-256 为 `18ba0984839f85853b29fadaf992f7dba8fd0ca0fbeae34de2b8735222dc7a37`。[PyPI 发行记录](https://pypi.org/project/jieba/0.42.1/) · [上游许可原文](https://github.com/fxsjy/jieba/blob/1e20c89b66f56c9301b0feed211733ffaa1bd72a/LICENSE)

## CPython 运行时

运行时来自 Python Build Standalone 的 20260602 发布，CPython 3.12.13、Windows x64 MSVC，安装归档 SHA-256 为 `dbada31f91a4fff934dae85e7998d91f1e926135bd88ffed4921a337d5680f48`。CPython 自身的 `LICENSE.txt` 随运行时保留。补充许可位于本目录的 `cpython-3.12.13+20260602-x86_64-pc-windows-msvc/`。[Python Build Standalone 20260602 发布](https://github.com/astral-sh/python-build-standalone/releases/tag/20260602)

构建时排除上游附带的 `vcruntime140.dll` 和 `vcruntime140_1.dll`。EchoMemo 使用 Windows 系统中安装的 Microsoft Visual C++ v14 x64 运行库，安装方法见[部署指南](../DEPLOY.md#系统要求)。

- bzip2、libffi、liblzma、libuuid、OpenSSL、SQLite、Tcl/Tk、Tix 和 zlib 的许可原文来自同一发布的 Windows x64 PGO 完整归档 `python/licenses/`。完整归档 SHA-256 为 `08415afccf363e8e1bb648dc09b104edeed007e83ec2088fbf265520aaf59f19`。[完整归档](https://github.com/astral-sh/python-build-standalone/releases/download/20260602/cpython-3.12.13%2B20260602-x86_64-pc-windows-msvc-pgo-full.tar.zst)
- Expat 的许可采用 CPython 3.12.13 随该版本内置源码发布的原文。[CPython v3.12.13 中的 Expat 许可](https://github.com/python/cpython/blob/v3.12.13/Modules/expat/COPYING)
- mpdecimal 2.5.1 的许可取自 CPython 3.12.13 内置头文件中的完整许可声明。[CPython v3.12.13 中的 mpdecimal 许可](https://github.com/python/cpython/blob/v3.12.13/Modules/_decimal/libmpdec/mpdecimal.h)
- HACL* 的 MD5、SHA-1、SHA-2 和 SHA-3 四个编译单元含同一份许可声明，保留一次。[Windows 编译清单](https://github.com/python/cpython/blob/v3.12.13/PCbuild/pythoncore.vcxproj) · [CPython v3.12.13 中的 HACL* 许可](https://github.com/python/cpython/blob/v3.12.13/Modules/_hacl/Hacl_Hash_SHA2.c)
