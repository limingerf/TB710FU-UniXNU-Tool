# 单槽工具箱验证记录

本次验证使用本地文件和模拟磁盘。没有通过工具箱给真实平板分区、格式化、刷写或重启。原机此前运行的内核和控制板提供版本依据。8 GiB 是离线覆盖。

## 版本依据

| 对象 | 核对结果 |
| --- | --- |
| 上游工具 | [78b19c2d](https://github.com/limingerf/TB710FU-UniXNU-Tool/commit/78b19c2d03f1fa896d3ecf3cc009abaf20f7e7bc) |
| UEFI | [主线 469ee3a6](https://github.com/limingerf/unixnu-tb710uefi/commit/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06) 的树与已合入的 `0eb37e75` 相同，均为 `db65e099845076db3a8f80d8a7d56977b6478e5a`。排除后续的充电试验分支 |
| 固件构建 | EDK2 `cfb93724`、Mu `66421cb7`、DarwinBoot `65b337aa`、UniXNU `0c1bac3d`。CLANGPDB 的生成配置加 `/PDBALTPATH:$(BASE_NAME).pdb`，不含本机调试目录。主线校验器复核两套固件，各 48 行内存表、55 个模块 |
| EFI 应用 | 12 GiB 菜单与内存应用的 PE 可执行代码段均与此前原机使用版本一致。调试信息和相关布局会改变整件摘要。仅对已确认的该组合保留原件，以免无效更新 |
| 内核 | `78ba3cdecce0c530e95e9b9d9d9c64853533768e`，预链接 SHA-256 `df5a7e9224064d01ab6090fa079b20772227c18c73786fa3ca6757d6e384184d`，与独立的预链接文件和 pl585b ESP 解压内容一致 |
| OPD | `0b148075d6b8469d8d907352f48ca58a08876c90`，主程序 `d94c328f19b355d3a99af40a29dd3924b1a6fce434be3cf7ecd3bab1d8d7c642`。与 ui584c 安装回执一致。使用该源码树的标准安装脚本和启动项，应用 ZIP 原样保留 |
| Android | 6 份本地联想备份均按上游 Android v4 规则解析。445 / 447 / 454 / 470 的 Image 长度 `0x21C9A00`，495 / 519 为 `0x21FBA00`。本机 470 原件、pl582 与 pl585b 的 Image 均为 `c15f065a81209c0e792f64805565a0817fc468d5c065c5cab15d48711ef87476`。一致性只覆盖内核，不代表不同版本的整套分区可混刷 |
| 根镜像 | 未压缩 v1 输入只读，按模板 VROOT 策略补齐校验表，生成 17,603,493,888 字节 v2 输出，SHA-256 `35b1c581c7074c626b4b3750af93901a988425e42671f1aaeafd7fd6e13de199`。包内不含根镜像 |

[驱动与 OPD 的公开 PR #142](https://github.com/limingerf/UniXNU-tb710fu/pull/142) 对应 `c73016dd`。对公开版相对 `fc91a667` 的改动、A 槽内核相对 `b0d33290` 的改动、控制板相对 `52f72d22` 的改动，已分别逐行核对。15 个相关文件的 1,219 条增删行均一致。压缩包采用本机 A 槽集成构建。公开分支另含文档和外接显示合并基础，不能据此推定两棵源码树完全相同。

## 验证方式

- 源码的 33 项单元和故障测试已通过。容量矩阵含四种模拟盘容量、两种 GPT 表项数、七种 ESP 大小和三种 macOS 容量，共 168 组。另测超限、分区重叠、主备 CRC、保留原分区、FAT 长文件名、无关文件保留、映射和写入范围。
- 预签名只包含 AVB 公开元数据和摘要。445、447、454、470、495 五份 `WITHOUT_UBL` 样本各生成 8 / 12 GiB 两种载体，重新组装并按原始委派验签。使用解压后的内置运行时、无私钥环境验证全部 10 组。原厂 470 `boot_a` 的摘要前缀为 `e690cd0c`，对应的 `WITHOUT_UBL` 样本为 `73de14ad`。两者公钥不同，原厂样本已验证在缺少匹配签名时停止。
- 12 GiB + 470 用真实备份的 GPT、已有匹配签名委派的本地启动链样本、真实根镜像与模拟块设备，64 GiB macOS、512 MiB ESP。故意中断一次 Format Data 响应，续跑没有重复格式化。根镜像分为 263 块，Android、macOS Data、ESP、引导和槽位均在模拟盘复核。
- 8 GiB + 495 使用旧版模板、模拟容量与种子头、真实根镜像和匹配签名委派的启动链样本。迁移释放 512 MiB 日志预留，得到 511 MiB ESP。核对 Data 的两端和样本内容完全不变。模拟 GPT 写完后、boot_a 写完后分别断线，确认无重复格式化或重写引导。未错配 470 的 ADSP。
- 本机 pl582 旧 ESP 离线升级只替换内核，独立 FAT 读取器逐项比对，13 个文件与 pl585b 留存件相同。文件分配可能不同。对已更新的 pl585b 重新生成时，全 535,822,336 字节和原件一致。错选 8 GiB 被拒绝。
- 在不同菜单的更新中模拟 USB 中断，按已写入块续跑。另测部分块写入、写入顺序反转和外部改动的拒绝路径。使用上次备份恢复后整张 ESP 与更新前逐字节一致。
- Fastboot 只做模拟。校验 Bootloader 变量、ESP 唯一写入范围、同机回执和断线时的错误处理。已覆盖支持整分区回读和明确不支持回读的两种分支。设备发送成功不等价于读回成功。
- Windows 打包采用文件清单，排除旧 B 槽镜像、私钥、个人数据、设备日志及备份。在中文和空格路径解压，移除外部 Python 搜索路径后测试命令行和 10 个图形界面入口。压缩包中 `manifest.json` 列出工具箱本地提交、组件提交与文件 SHA-256。OPD 独立安装入口另做 Bash 语法检查，未在本次任务里运行安装。

## 离线复验

源码树中可运行以下命令。完整回放需要约 24 GiB 电脑临时空间，输入为具有已匹配签名委派的本地启动链 ZIP、原版根镜像。仅在临时目录创建模拟块设备，无须连接平板。

```powershell
python -B -m unittest discover -v
python -B -m tests.gui_smoke
python -B -m tests.replay install --stock-zip D:\test\470.zip --root D:\test\userdata-root.img --gpt D:\test\stock --require-charger
python -B -m tests.replay migrate --stock-zip D:\test\495.zip --root D:\test\userdata-root.img --no-charger
```

如有另一份菜单不同的同规格主线构建，可加 `--previous D:\test\previous` 复验 ESP 更新中断和完整回退。发行版只提供 `assets` 和 `verify-package` 等本地检查，不附带设备级回放材料。
