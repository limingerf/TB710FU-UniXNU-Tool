# 单槽工具箱验证记录

## 1.3.1 精简包

- 在[工具箱 #4 合并提交](https://github.com/limingerf/TB710FU-UniXNU-Tool/commit/c75ffd453599a18f9e6df37692ee72cc5c6fa30d)上同步 [UEFI #18](https://github.com/limingerf/unixnu-tb710uefi/pull/18)。固件源自 `e2c817d8`，与 `bc33f33f` 的 Platform 和 Patches 一致。两档各核对 155 项输入。8 / 12 GiB 的菜单原件 SHA-256 前缀为 `48e45dfa` 和 `18dc2c1b`，移除 CodeView 绝对路径后为 `7b8074e2` 和 `966014d1`。
- 12 GiB 旧 ESP 副本 `401e91d6` 离线更新至 `97185b26`，13 个文件中只有 `EFI/TB710FU/MENU.EFI` 变化。重复更新无差异。原有签名记录、一级载体、TBMEM、macOS 内核和七卷根镜像不变。
- 仅验证主机文件与工具箱。新菜单可以识别 `+0` 和 `+4` 两类入口，使用原一级载体时只支持 `+4`。未在平板上启动自定义内核。**安卓双启动未充分实测，请自行测试。**

## 1.3 及以前的验证记录

1.3 的设备操作全部使用模拟传输和文件磁盘验证。没有连接、重启或刷写实机。1.2 的 Android 读取记录和更早的内核、OPD 实测仅作为历史依据。**安卓双启动未充分实测，请自行测试。**

## 1.3 的 TWRP 和解锁检查

- 工具箱以 [#2 的合并提交 `8b7ca5ef`](https://github.com/limingerf/TB710FU-UniXNU-Tool/commit/8b7ca5efb4e57bb5958abd225691061ff15b8ec0) 为基线。[UEFI PR #15](https://github.com/limingerf/unixnu-tb710uefi/pull/15) 的[修复提交 `cdb24c22`](https://github.com/imisslc2016/unixnu-tb710uefi/commit/cdb24c22695bb7abe3a8ddc663c53ec4717a076f)直接基于 `491fc4ac`，其 Git 树与 GitHub 试合并 `844be861` 一致，均为 `58c81b614eb71107d395c5492447f3a72077b5e3`。
- [TWRP v1.0.0](TWRP.md) 发布包 SHA-256、镜像 SHA-256、Android v4 头、100 MiB 容量、Recovery 哈希描述符和 AVB 签名均通过。解析出 1,342 个 ramdisk 条目。用原平台二进制、原始元数据及设备仓库 490 个文件和 `recovery.fstab` 重建，LZ4 和 76,873,728 字节的签名覆盖区匹配。组装后的镜像与发布件逐字节一致。
- 确认 ramdisk 有 `adbd`、`twrp`、`sh`、`bootctl`、`blockdev`、`dd` 和 `sha256sum`。镜像不含内核。未实测 Recovery 能否启动、ADB 是否直接提供 UID 0，或所配内核是否导出有效 FDT。
- 模拟已锁定、无法确定解锁状态、错误槽位、存在 ESP、取消、确认时设备或分区变化、回读不完整、写入确认异常、同版跳过、支持和不支持回读，以及重启后缺少 FDT。Android root 和 TWRP 各自模拟 8 个写入入口，锁定和缺失 FDT 共 32 种拦截用例。准备 TWRP 只能操作 `recovery_a`，双系统任务不会在读取核心表失败后调用它。
- `fdt --twrp` 在模拟环境中直接输出内存、六个可用核心、两个屏蔽核心和当次 FDT 摘要。验证未访问块设备，不接受离线列表或执行参数。重建后模拟 TWRP 等候 `/data` 挂载，不重复重启。
- 445、447、454、470、495 的样本 `vendor_boot_a` 解出相同的 `first_stage_ramdisk/fstab.qcom`（`d7259425`），均含 `/data` 和 `/metadata` 的 F2FS 自动重建标志。TWRP 进入 9008 前对照整件摘要。仅检测核心表不要求挂载用户数据。

## 版本依据

| 对象 | 核对结果 |
| --- | --- |
| 上游工具 | [78b19c2d](https://github.com/limingerf/TB710FU-UniXNU-Tool/commit/78b19c2d03f1fa896d3ecf3cc009abaf20f7e7bc) |
| UEFI | [主线 469ee3a6](https://github.com/limingerf/unixnu-tb710uefi/commit/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06) 的树与已合入的 `0eb37e75` 相同，均为 `db65e099845076db3a8f80d8a7d56977b6478e5a`。单槽载体沿用主线，菜单单独按下行的版本匹配 |
| USB8 修复版菜单 | 8 / 12 GiB 各核对 155 个构建输入。与 USB7 相比，仅 `Tb710fuMenu.c` 变化。两档原件 SHA-256 前缀依次为 `a764829e` / `e1d52ca8`，仅移除 CodeView 绝对路径后为 `b918de5d` / `aa2e8a5e` |
| 固件构建 | EDK2 `cfb93724`、Mu `66421cb7`、DarwinBoot `65b337aa`、UniXNU `0c1bac3d`。CLANGPDB 的生成配置加 `/PDBALTPATH:$(BASE_NAME).pdb`，不含本机调试目录。主线校验器复核两套固件，各 48 行内存表、55 个模块 |
| EFI 应用 | 用 12 GiB USB7 留存副本 `6a618b04` 离线更新，13 个文件中仅 `MENU.EFI` 变化，输出为 `6681970e`。重复更新它和已匹配 USB8 的原构建副本 `401e91d6`，两份整件均逐字节不变。仅更新内核保留旧菜单，选错内存档位会停止 |
| 内核 | `78ba3cdecce0c530e95e9b9d9d9c64853533768e`，预链接 SHA-256 `df5a7e9224064d01ab6090fa079b20772227c18c73786fa3ca6757d6e384184d`，与独立的预链接文件和 pl585b ESP 解压内容一致 |
| OPD | `0b148075d6b8469d8d907352f48ca58a08876c90`，主程序 `d94c328f19b355d3a99af40a29dd3924b1a6fce434be3cf7ecd3bab1d8d7c642`。与 ui584c 安装回执一致。使用该源码树的标准安装脚本和启动项，应用 ZIP 原样保留 |
| Android | 6 份本地联想备份均按上游 Android v4 规则解析。445 / 447 / 454 / 470 的 Image 长度 `0x21C9A00`，495 / 519 为 `0x21FBA00`。本机 470 原件、pl582 与 pl585b 的 Image 均为 `c15f065a81209c0e792f64805565a0817fc468d5c065c5cab15d48711ef87476`。一致性只覆盖内核，不代表不同版本的整套分区可混刷 |
| 根镜像 | 未压缩 v1 输入只读，按模板 VROOT 策略补齐校验表，生成 17,603,493,888 字节 v2 输出，SHA-256 `35b1c581c7074c626b4b3750af93901a988425e42671f1aaeafd7fd6e13de199`。完整离线版内置 13,362,234,305 字节的 zstd 文件，SHA-256 `4b44180e00052df25a036b97570cfda0fe4a7026e4ab42b35402791e2f2f684e`。小型包另需根镜像 |

[驱动与 OPD 的公开 PR #142](https://github.com/limingerf/UniXNU-tb710fu/pull/142) 对应 `c73016dd`。对公开版相对 `fc91a667` 的改动、A 槽内核相对 `b0d33290` 的改动、控制板相对 `52f72d22` 的改动，已分别逐行核对。15 个相关文件的 1,219 条增删行均一致。压缩包采用本机 A 槽集成构建。公开分支另含文档和外接显示合并基础，不能据此推定两棵源码树完全相同。

- 另用 Android root 模拟从 7 个根镜像分卷直接新装。前六卷各 1,992,294,400 字节，末卷 1,408,467,905 字节。连续解压后比对全部 263 块和完整根区，模拟中断、续传、触控 PIN 和菜单回退。另测跨帧读取、缺卷、短卷、同长度损坏、同时存在单文件与分卷的选择。
- 本版重跑下述 12 GiB 新装与 8 GiB 迁移，使用 TWRP 任务类型。单槽部署完成后，以 Android root 模拟菜单维护、中断续写和整件回退。

## 1.2 的 Android 和 9008 验证

- 12 GiB 原机的 Android 已完成开机，普通 Shell 读取 `/sys/firmware/fdt` 无权限。授权 Shell 通过 `su` 读到 981,272 字节，解析出 6 个可用 MPIDR。移植 ROM 仍通过 `ro.product.device` 识别 TB710FU。确认 `/data` 由 F2FS 的设备映射挂载。仅验证读取条件，没有用新工具在原机执行安装或维护。
- 用模拟 ADB 检查 root 拒绝、超时、恢复模式、错误槽位、FDT 缺失或截断、错误状态、核心数或内存冲突、检测后和传输期间的变化。Android 通过无终端的 root shell 传输二进制数据。每块写入前检查暂存件和本次 FDT 的 SHA-256。旧回执、离线镜像及手填 MPIDR 不能绕过检测。两种便携包均使用隔离运行时模拟 FDT 缺失，覆盖 8 个写入入口。
- 本地启动链样本与 9008 教程引导文件一致，摘要前缀 `ad4689b1`。离线驱动 `qcser.inf` 的 NTamd64 项包含 `USB\VID_05C6&PID_9008`。对 470 本地备份与固件样本中 `vendor_boot` 的 `fstab.qcom` 检查了 `/data` 和 `/metadata` 的 F2FS、`formattable` 设置。实际重建前会重查目标 ROM。参考 [Android fs_mgr 对清空分区的处理](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/fs_mgr.cpp)。
- 在原厂 GPT 和出厂记录的本地备份中，序列号可与原回执摘要核对。9008 仅在重建流程读取标识块、主备 GPT 和目标回读区，写入限制为 `userdata` 起始 64 MiB、`metadata` 与四段 GPT。模拟串口验证了程序生成的 XML、读回、顺序、切换和出错停止。另测多端口、设备串换、回读失败、工具错误及清空响应丢失。未测试真实 9008 握手、写入、Android 自动重建或重建后重新授权。
- 使用留存的 511 MiB ESP 和模拟 Android、Fastboot，分别模拟支持与不支持 `fetch`。两次只更新 `MENU.EFI`，新件摘要前缀均为 `d21ce1bf7263`，Android 与原机内存组件保持一致。未从真实设备执行 Fastboot 测试。

## 验证方式

- 源码的 85 项单元和故障测试已通过。容量矩阵含四种模拟盘容量、两种 GPT 表项数、七种 ESP 大小和三种 macOS 容量，共 168 组。另测超限、分区重叠、主备 CRC、保留原分区、FAT 长文件名、无关文件保留、映射和写入范围。
- 预签名只包含 AVB 公开元数据和摘要。445、447、454、470、495 五份 `WITHOUT_UBL` 样本各生成 8 / 12 GiB 两种载体，重新组装并按原始委派验签。使用解压后的内置运行时、无私钥环境验证全部 10 组。原厂 470 `boot_a` 的摘要前缀为 `e690cd0c`，对应的 `WITHOUT_UBL` 样本为 `73de14ad`。两者公钥不同，原厂样本已验证在缺少匹配签名时停止。
- 12 GiB + 470 用真实备份的 GPT、已有匹配签名委派的本地启动链样本、真实根镜像与模拟块设备，64 GiB macOS、512 MiB ESP。模拟 9008 回读完成后 Android 重建响应丢失及写完 Data 位图后中断。续跑只重建一次，自定义账户、PIN 配置、位图和标头回读通过，临时 DPAPI 文件已移除。根镜像分为 263 块，Android、macOS Data、ESP、引导和槽位均在模拟盘复核。
- 8 GiB + 495 使用旧版模板、模拟容量与种子头、真实根镜像和匹配签名委派的启动链样本。迁移不经过 9008，释放 512 MiB 日志预留，得到 511 MiB ESP。核对 Data 的两端和样本内容完全不变。模拟 GPT 写完后、boot_a 写完后分别断线，确认无重复格式化或重写引导。未错配 470 的 ADSP。
- 脱敏平板模板共 29,602,240 字节，SHA-256 `dcb79aaf4466f5a6d7b54a6f83debd5a198f8b25a5387990cc49f053e7bea016`。检查 966 个 APFS 目录节点和 57 个文件及目录的属性。单字符、31 字符、不同目录索引区、带下划线和连字符、原用户名共五组，在隔离的 Mac 临时卷上通过 `fsck_apfs -n`、签名检查及只读挂载。测试机的检查工具比模板格式化版本旧，出现版本提示，卷和容器均通过检查。
- 在 Mac 上用原始 OPDUnlockCore 读取 Windows 生成的六位前导零 PIN 和 UTF-8 虚构密码。合并模拟持久化页后检查用户目录、四个启动项和九组权限，签名及文件系统复核通过。另以替身模拟关闭 PIN、平台不匹配、签名失败、无法备份、已有配置和成功后再次运行。未改构建机登录设置。
- 实机仍需验证首次开机时登录界面与服务的先后顺序、屏幕键盘、权限确认、睡眠后解锁和外接键盘收起。离线模拟不等于冷启动验收。
- 本机 pl582 旧 ESP 离线升级只替换内核，独立 FAT 读取器逐项比对，13 个文件与 pl585b 留存件相同。文件分配可能不同。对已更新的 pl585b 重新生成时，全 535,822,336 字节和原件一致。错选 8 GiB 被拒绝。
- 在不同菜单的更新中模拟 USB 中断，按已写入块续跑。另测部分块写入、写入顺序反转和外部改动的拒绝路径。使用上次备份恢复后整张 ESP 与更新前逐字节一致。
- Fastboot 只做模拟。校验 Bootloader 变量、维护模式下仅写 ESP、同机回执和断线时的错误处理。已覆盖支持整分区回读和明确不支持回读的两种分支。设备发送成功不等价于读回成功。
- Windows 打包采用文件清单，排除旧 B 槽镜像、私钥、个人数据、设备日志及备份。在中文和空格路径解压，移除外部 Python 搜索路径后测试命令行和 11 个图形界面入口。压缩包中 `manifest.json` 列出工具箱本地提交、组件提交与文件 SHA-256。核对内置运行时创建和恢复虚构账户配置，另检查两个首启脚本语法并编译两段授权提示。两个包都不含个人平板的 FDT、出厂记录或签名密钥。

## 离线复验

源码树中可运行以下命令。完整回放需要约 24 GiB 电脑临时空间，输入为具有已匹配签名委派的本地启动链 ZIP、原版根镜像。仅在临时目录创建模拟块设备，无须连接平板。

```powershell
python -B -m unittest discover -v
python -B -m tests.gui_smoke
python -B -m tests.replay install --twrp --stock-zip D:\test\470.zip --root D:\test\userdata-root.img --gpt D:\test\stock --require-charger
python -B -m tests.replay migrate --twrp --stock-zip D:\test\495.zip --root D:\test\userdata-root.img --no-charger
```

回放使用文件磁盘，`--twrp` 选择 TWRP 任务记录，去掉该参数可验证 Android root 任务。模拟完成单槽部署后的维护使用 Android root 记录。如有另一份菜单不同的同规格主线构建，可加 `--previous D:\test\previous` 复验 ESP 更新中断和完整回退。发行版只提供 `assets` 和 `verify-package` 等本地检查，不附带设备级回放材料。
