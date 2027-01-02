# TB710FU UEFI 来源

本目录的打包规则与结构检查取自 [limingerf/unixnu-tb710uefi 主线 469ee3a6](https://github.com/limingerf/unixnu-tb710uefi/tree/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06)，对应 Git 树 `db65e099845076db3a8f80d8a7d56977b6478e5a`。项目保留原作者与原文件中的许可声明。

| 本地文件 | 上游路径 |
| --- | --- |
| prepare_esp.py、tb710fu_memory.py、check_profile.py | Scripts/ |
| boot_profile.py、ram_profile.py | Platform/Lenovo/tb710fuPkg/Tools/ |
| MemoryMapLib.c、Mid12.inc | Platform/Lenovo/tb710fuPkg/Library/MemoryMapLib/ |

为便于随工具箱离线运行，本地使用 Python 相对导入，在本目录读取两份内存映射表。它们仅作为校验输入。MemoryMapLib.c 标记为 BSD-2-Clause，Mid12.inc 标记为 BSD-2-Clause-Patent。引用脚本保留原有构建规则和结构校验。

工具仓库基于 [TB710FU-UniXNU-Tool 78b19c2d](https://github.com/limingerf/TB710FU-UniXNU-Tool/tree/78b19c2d03f1fa896d3ecf3cc009abaf20f7e7bc)。Android Platform Tools 的说明见 `bin/windows/NOTICE.txt`，AOSP avbtool 的声明在 `tools/avbtool.py`，OpenSSL 和 zstd 的许可见 `tools/*.LICENSE`。Windows 便携包保留 CPython 的 `runtime/LICENSE.txt` 和 Tcl/Tk 许可文件。OPD 组件保留原应用包内的说明。

## 1.3.1 / 1.3.2 的菜单与内核检查

[UEFI #18](https://github.com/limingerf/unixnu-tb710uefi/pull/18) 的 [bc33f33f](https://github.com/imisslc2016/unixnu-tb710uefi/tree/bc33f33f5a492dfb945ed540333d0aecacc68021) 提供 `Scripts/tb710fu_android.py`、`Scripts/prepare_esp.py`、对应的 Android Image 测试与两档菜单源码。1.3.2 同步了已合入的 [UEFI #19](https://github.com/limingerf/unixnu-tb710uefi/pull/19) 与 [#20](https://github.com/limingerf/unixnu-tb710uefi/pull/20)（提交 `e0eb2aa7`，新增持久化关机充电开关 `EFI/TB710FU/STATE/MENU.CFG`，修复非充电开机误进关机充电及 EDL/复位前 USB 停机，并更新 `Scripts/check_profile.py` 与 `Scripts/prepare_esp.py`）。工具箱改用包内导入，额外排除已知 Mu BootShim，压缩数据异常转为预检错误。签名输入和一级载体保持原版。

便携运行时随附 lz4 4.4.5 的 Windows CPython 3.13 x64 扩展和 `runtime/lz4/LICENSE`。构建脚本核对 wheel SHA-256 后只复制解压所需模块及许可。
