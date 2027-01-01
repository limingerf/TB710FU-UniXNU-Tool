# TB710FU UEFI 来源

本目录的打包规则与结构检查取自 [limingerf/unixnu-tb710uefi 主线 469ee3a6](https://github.com/limingerf/unixnu-tb710uefi/tree/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06)，对应 Git 树 `db65e099845076db3a8f80d8a7d56977b6478e5a`。项目保留原作者与原文件中的许可声明。

| 本地文件 | 上游路径 |
| --- | --- |
| prepare_esp.py、tb710fu_memory.py、check_profile.py | Scripts/ |
| boot_profile.py、ram_profile.py | Platform/Lenovo/tb710fuPkg/Tools/ |
| MemoryMapLib.c、Mid12.inc | Platform/Lenovo/tb710fuPkg/Library/MemoryMapLib/ |

为便于随工具箱离线运行，本地使用 Python 相对导入，在本目录读取两份内存映射表。它们仅作为校验输入。MemoryMapLib.c 标记为 BSD-2-Clause，Mid12.inc 标记为 BSD-2-Clause-Patent。引用脚本保留原有构建规则和结构校验。

工具仓库基于 [TB710FU-UniXNU-Tool 78b19c2d](https://github.com/limingerf/TB710FU-UniXNU-Tool/tree/78b19c2d03f1fa896d3ecf3cc009abaf20f7e7bc)。Android Platform Tools 的说明见 `bin/windows/NOTICE.txt`，AOSP avbtool 的声明在 `tools/avbtool.py`，OpenSSL 和 zstd 的许可见 `tools/*.LICENSE`。Windows 便携包保留 CPython 的 `runtime/LICENSE.txt` 和 Tcl/Tk 许可文件。OPD 组件保留原应用包内的说明。
