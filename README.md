# TB710FU 单槽 ESP 双系统工具箱 1.3.2

Windows x64 工具，适配联想 TB710FU 的 Android + macOS 27.3。双击 **启动TB710FU工具箱.cmd**。可先点状态栏的「读取 GPT 备份」离线试算。启动界面不会自动连接平板。

[精简包使用说明](精简包使用说明.txt) · [工具箱简易教程](工具箱简易教程.html)（解压后可直接用浏览器打开，或在工具箱顶栏点击「简易教程」）

**精简包新装**请先解压 `TB710FU-ESP-Toolbox-1.3.2-Windows-x64.zip`，将 `unixnu_minimal.apfs.zst.001` 至 `.007` 全部放到启动文件旁的 `root_image` 目录。保留 7 个原文件名，不解压、不合并、不再套一层目录。「根镜像」留空即可，或手动选择第一卷。只读预检会核对每卷和解压后的完整镜像。

**本次只更新精简包。** 已有 1.3 完整离线包可将其中的 `root_image/unixnu_minimal.apfs.zst` 复制到新版同名目录。也可直接使用原来的七卷。解压后在电脑端选择容量、设置账户和触控 PIN，核对本机序列号和清空范围后，工具自动执行分区、安装和回读。**只支持 Bootloader 已解锁的 A 槽设备。** 默认使用 Android root，无 root 时可在部署单槽 UEFI 前选用 [TWRP](TWRP.md)。首次部署 A 槽载体需要与本机匹配的已授权签名。源码构建所需文件见下文。

**已有单槽双系统要安装本次 UEFI 修复**，用精简包即可。在 Android root 下检测设备后会自动定位到「更新 ESP 引导」，先做只读预检即可。若已匹配上一版单槽配置，更新只改 `MENU.EFI`，无需重装、重新分区或刷入 TWRP。若只想单独换内核并保留旧菜单，可切到「更新 macOS 内核」。

**Android 内核默认沿用本机版本。** 已取消两组固定文件长度和入口指令的限制。菜单按文件长度和 `image_size` 分配内存。超过 36 MiB 的镜像仍需满足连续内存和 DTB、initrd 范围要求。现有一级 UEFI 走 `+4` 入口，`+0` 需要支持该入口的新版一级 UEFI。精简包的 ESP 更新不会改写 `boot_a`。本版新装也沿用已配套签名的 `+4` 载体。

首次部署或从旧双槽迁移时，在「更多选项」可指定与本机系统配套的「Android 内核」，命令行对应 `--android-kernel`。支持从 boot v0–v4、原始 Image、gzip 和 LZ4 提取。只取内核，继续使用本机 v4 启动头和已验证的签名链。仅修改了 init_boot 而内核未变时无需另选。已有单槽 ESP 的维护会保留原 Android 内核。

| 随包组件 | 版本与用途 |
| --- | --- |
| [原工具](https://github.com/limingerf/TB710FU-UniXNU-Tool/tree/78b19c2d03f1fa896d3ecf3cc009abaf20f7e7bc) | 基于 `78b19c2d` 改造，保留原版脱敏账户、设备树、根策略等 7 份模板文件 |
| [TWRP v1.0.0](https://github.com/WASDDestroy/android_device_TB710FU_recovery/releases/tag/v1.0.0) | WASDDestroy 的 TB710FU 原签名 Recovery。精简和完整包都带有，无需另行下载。仅在主动选择并确认后刷入 `recovery_a` |
| [主线 UEFI](https://github.com/limingerf/unixnu-tb710uefi/tree/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06) | `469ee3a6`，8 / 12 GiB，单槽 A，TBMEM 动态内存、Android 回引 |
| [UEFI #20 菜单](https://github.com/limingerf/unixnu-tb710uefi/pull/20) | 已合入 [UEFI #18](https://github.com/limingerf/unixnu-tb710uefi/pull/18)、[#19](https://github.com/limingerf/unixnu-tb710uefi/pull/19) 与 [#20](https://github.com/limingerf/unixnu-tb710uefi/pull/20)（提交 `e0eb2aa7`）：新增持久化关机充电开关（高级工具页及串口 `charger on/off`），修复非充电开机（EDL/暖重启）误进关机充电及复位前 USB 停机，保留 ARM64 内核长度/跳转校验 |
| macOS 内核 | A 槽 `pl585b`，`78ba3cde`，内层 UUID `D9BE5398-A968-39F8-926D-61F03C6E95C0`，16 KiB 页、32 MiB 对齐 |
| [OPD 控制板](https://github.com/limingerf/UniXNU-tb710fu/pull/142) | 14 版 `ui584c`，`0b148075`，主程序摘要前缀 `d94c328f`。新装预置控制板、OPDUnlock、桌面键盘与小屏优化，另带旧桌面升级包 |
| Android | [按 UEFI #18 规则](https://github.com/imisslc2016/unixnu-tb710uefi/blob/bc33f33f5a492dfb945ed540333d0aecacc68021/Scripts/tb710fu_android.py)提取本机内核。已有 ESP 时保留本机 Android。不会给其他机器套用 470 引导镜像 |

## 使用前

1. 将便携包完整解压至有写权限的 NTFS 目录。不要在压缩包里直接运行。它内置 Python、Tcl/Tk、ADB、Fastboot、OpenSSL 和 zstd。命令行 `verify-package` 可核对解压后的文件。
2. **只连接一台已解锁的 TB710FU，确认 Android A 槽已正常启动并确认成功。** 工具会检查解锁状态，锁定、状态不明或相互矛盾时停止。不会自动解锁。离线试算和本地文件校验不需要设备。
3. **首次安装**先检测是否有匹配本机 AVB 委派的预签名。离线完整版直接使用内置根镜像，精简包可用上述 7 个分卷，或单独放入完整的原版 27.3 根镜像。根镜像可在界面手动指定，或放进 `root_image`，文件名以 `unixnu` 或 `userdata-root` 开头。项目目录下也会寻找上一级的 `userdata-root.img`。支持原版 v2 的 `.img`、`.apfs` 和 `.zst`，原版未压缩 v1 可自动补齐 VROOT 表，源文件不变。已存在且全量校验一致的根区会跳过写入。
4. 先备份需要保留的文件。**重建 Android 会清空应用、照片和内部存储。重新安装 macOS 会重置 macOS Data 和账户。** 电脑上的分区表或 ESP 备份不能代替个人数据备份。

### 选择检测方式

- **Android 有 root**。在 Android 中开启 USB 调试，允许这台电脑，在 root 管理器中给「Shell / ADB Shell」（UID 2000）授予超级用户权限。右上角选「Android root」，点击「检测设备」。
- **Android 无 root**。已有 TWRP 时直接进入主界面，右上角选「TWRP」并检测。没有时，在 A 槽仍是 Android 内核且尚无 ESP 的机器上，可以选择左侧「无 root 安装 TWRP」。先确认切换到 Bootloader Fastboot，再单独确认覆盖 `recovery_a`，进入 TWRP 后自动读取核心表。不会因 root 或 FDT 检测失败自动刷入。详见 [TWRP 准备与恢复](TWRP.md)。
- **已经安装单槽 UEFI**。此版本 TWRP 不含独立内核，不能靠覆盖 Recovery 启动。工具会拦截已有 ESP 的刷入请求。请用 Android root 维护。

### 实时核心表是双系统写入前提

工具在 Android 通过 `adb shell -T` 和 `su -c`，或在 TWRP 直接通过 UID 0 的 ADB Shell，读取本次启动的二进制 FDT，从 `/cpus` 解析启用核心的 MPIDR。内存由 FDT 和 `/proc/meminfo` 核对。写入及续传会再次检查同机序列号、内存和核心表。没有可读的核心表、FDT 长度或结构异常、核心数量不是 6、编号重复或与任务不符时，**停止一键刷机**。不会按 8 / 12 GiB 猜核心或用别的设备、上次任务、手填列表继续写入。已有 ESP 和迁移时还核对旧设备树。

只看本机核心表和内存可用 `fdt`，已进入 TWRP 加 `--twrp`。该命令不解析分区，不接受刷写或离线替代参数。在 Android 排查权限可先在解压目录运行以下只读命令。第一条应显示 `0`，第二条应返回非零字节数。完整解析以工具箱的「检测设备」为准。

```powershell
.\bin\windows\adb.exe shell -T "su -c 'id -u'"
.\bin\windows\adb.exe shell -T "su -c 'wc -c < /sys/firmware/fdt'"
.\启动TB710FU工具箱.cmd check --json
```

[Linux 的 FDT 接口](https://github.com/torvalds/linux/blob/master/Documentation/ABI/testing/sysfs-firmware-ofw)保留引导器传给内核的设备树，包含当次启动所做的改动。[9008 / Firehose](https://github.com/qualcomm/qdl) 能读取存储分区，不能直接读取 Android 的这个 sysfs 节点。仅有 9008、Fastboot、固件 DTB 或他人的核心表都无法独立发起双系统写入。GPT 离线试算和仅生成本地镜像不需要连接设备。

## 选择操作

| 本机情况 | 在左侧选择 | 工具完成的工作 |
| --- | --- | --- |
| 仅 Android，或已单独划好空间 | 安装 macOS | 校验启动链、根镜像及 CPU，按容量分区，初始化 Data、账户和 ESP，最后才部署签过名的 A 槽载体 |
| 仅需分区 | 仅划分双系统空间 | 准备 GPT 和空白 macOS 区域，新建 ESP 时创建 FAT32。不会安装系统或替换引导。再安装时选「复用现有布局」 |
| 旧版 B 槽工具装过 27.3，有 unixnu，尚无 ESP | 迁移旧版保留 Data | 只读提取旧 `vendor_boot_b` 的种子、设备树和配套文件。核对根区、种子和 Data 绝对位置，换为 A 槽内核与菜单 |
| 已有兼容 A 槽 ESP | 更新 ESP 引导 | 合并更新 MENU、TBMEM、ADT 和 unixnu.toml，保留 Android 和 macOS 内核、账户、Data 及其他 ESP 文件 |
| 已有 ESP，要升到当前内核 | 更新 macOS 内核 | 仅替换 `kernel.macho`，保留当前菜单、动态内存及其他文件。确认前会显示新旧内核摘要。旧版尚未完成内存适配时，先检查 ESP 引导 |
| 已有完整 ESP，需用 Bootloader Fastboot | Fastboot 维护 ESP | 选择只更新内核、只更新 ESP 引导或两者。从 ADB 验证核心表后手动切换，仅允许写 `esp`，不切槽 |
| 最近一次纯 ESP 更新需要撤回 | 恢复上次 ESP | 选择对应的 `backups/序列号/esp-时间` 目录。必须是同一设备、相同 GPT 和引导，现有 ESP 与上次更新的结果一致 |
| USB 中断、电脑退出或映射未重载 | 继续中断任务 | 从同一份工具箱找回检查点，重新核对设备和文件，已完成的块跳过。已有 ESP 的写入进度与原件和目标不相符时停止。若根镜像移过位置，可重新指定 |
| 只想生成文件 | 导出待签名 boot_a / 离线更新 ESP | 第一项只向电脑导出本机签名请求。第二项无需连接设备，从完整 FAT32 副本生成 `esp.img` 和 `result.json`，不覆盖原件 |

### 首次安装与无键盘登录

1. 点「检测设备」，再选「安装 macOS」和所需容量。可先「只读预检」。直接点「准备执行」同样会做完整预检。
2. 在一个窗口设置管理员用户名和系统密码。用户名默认 `tb710fu`，可换成 1–31 位小写字母、数字、下划线或连字符，以小写字母开头。系统密码至少 10 个字符，建议选择屏幕键盘可以直接输入的字符。
3. 「用平板触控 PIN 登录和解锁」默认开启。选择开启时必须两次输入相同的 4–8 位数字，保留前导零。工具用 OPD 原有格式加密保存系统密码，仍可用系统密码登录。取消后不生成 PIN 配置，保留系统登录窗口与无障碍键盘。
4. 核对实际写入范围和序列号。安装结束后保持在当前的 Android 或 TWRP 环境。下次重启建议先确认 Android 正常启动，再从菜单进入 macOS。**安卓双启动未充分实测，请自行测试。**
5. 首次开机由平板上的一次性任务校验签名、平台标识、登录服务和系统原设置备份，再调用 OPD 的启用命令。系统先显示密码页时，直接用[登录窗口的无障碍键盘](https://support.apple.com/zh-cn/guide/mac-help/mchlaa57f797/mac)输入系统密码。进入桌面后可在 OPD「电源与系统」检查触控锁屏。启用失败会保留系统密码入口。更改系统密码后同步更新 OPD 的凭据。
6. 控制板随桌面启动。首次引导可直接打开「系统设置 → 隐私与安全性 → 辅助功能」。**请亲自允许 OPDTouchControl**，列表中没有时从「应用程序」添加。用手写笔时再确认蓝牙。个人设备需要用户确认[辅助功能权限](https://support.apple.com/zh-cn/guide/mac-help/mh43185/mac)，安装器不会改写隐私数据库。授权前可从屏幕边缘手动调出键盘。

桌面预设开启键盘边缘按钮、双击唤出、输入框自动弹出、窗口避让、外接键盘时收起、自动旋转、边缘防误触、轻点点击、大侧栏和 48 点 Dock。首次登录按内屏方向尝试 1024 × 640 或 640 × 1024 的同刷新率 HiDPI 模式。没有对应模式时保留当前显示。控制板与登录组件的移植许可见 [LICENSE.OPPO](macOS/LICENSE.OPPO)。

系统根区按 27.3 原始摘要验证。应用和账户安装在配套的可写 Data 卷，单独复制 `.zst` 不会完成这些配置。ESP 内的账户占位记录不含密码校验值和 PIN 凭据。首次安装时把系统随机盐密码记录和 OPD 加密配置写到持久化 Data，先验证数据页，再写位图和有效头。续传文件由当前 Windows 账户的 [DPAPI](https://learn.microsoft.com/zh-cn/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 保护，安装成功后删除。续传时请使用原电脑和同一 Windows 账户。

### 容量怎么算

- **仅使用未分配空间**是默认值。Android 文件系统内显示的空闲容量不能直接拿来建分区。旧 macOS 所占空间只有在明确允许清空旧系统时才可重新规划。
- **清空并重建 Android** 用于可用空间不足，或重新安排已有双系统的边界。根据实际 GPT 计算新边界，保留至少 32 GiB Android 数据区。只在该模式中进入 9008，重建后从 Android 核对新 F2FS 双超级块和标识。工具不做加密 F2FS 原地无损缩容。
- **复用现有布局**保留分区大小。已有 ESP 会先备份再合并文件，不重新格式化。macOS 重装仍会重置其 Data。
- macOS 总量是 `unixnu` 的整 GiB 容量，可用预设或手输，至少 22 GiB，另算新 ESP 的 260–2048 MiB，默认 512 MiB。新装的 Data 需要再扣除根区、4 MiB 间隔、头和位图、1024 MiB 日志预留。最大值以本机 GPT 计算结果为准。
- 以一份 256 GB 机器的原厂 GPT 为例，64 GiB 给 macOS 时，Android 数据区约 150.21 GiB，macOS Data 约 46.60 GiB。改为 96 GiB 时，分别约 118.21 和 78.60 GiB。两例都需要重建 Android。
- **迁移**优先使用已有连续空闲区。尾部不足时，只从已验证的 1024 MiB 日志预留中释放空间，保留至少 512 MiB，并备份被释放的旧尾部。典型 256 GB 布局会释放 512 MiB，对齐后得到 511 MiB ESP。迁移保留原 Data，无法同时自选新的 Data 容量。详见[主线分区说明](https://github.com/limingerf/unixnu-tb710uefi/blob/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06/docs/ESP_PARTITIONING.md)。

### 分区和 9008 重建

**保留 Android** 时，工具只处理已核对的空闲区域或未挂载的第二系统分区。不会在线改变 `userdata` 边界、强制卸载 `/data` 或强制重载整盘分区表。仅新增 ESP、迁移或重新划分未使用空间时会更新 GPT。内核映射未更新时，可正常重启回原来的 Android 或 TWRP 再核对。已有可用 ESP 的菜单、内核更新和纯 ESP 回退全程不用 9008。

**只有「清空并重建 Android」使用 9008。** 全新安装如果没有连续未分配空间，也需要选择这个模式。只支持已识别的 TB710FU LUN0 布局，并要求当前 ROM 允许自动重建 F2FS。清空会丢失 Android 用户数据。先另存文件，确认清空后仍有办法进入原连接环境。Android 模式需能再次授权 root，TWRP 模式需能再次进入 TWRP。

1. 在电脑安装 Qualcomm HS-USB QDLoader 9008 驱动。两个 Windows 包都附带 `firmware/edl/QDLoader-9008.cab`，已装好驱动可跳过。需要离线安装时，完整解压 CAB，在设备管理器中用解压目录和其中的 `qcser.inf` 安装，保留子目录。工具箱不会改动主机驱动。
2. **先在 Android root 或 TWRP 检测**。TWRP 需解密并挂载 `/data`，仅支持已验证的 `vendor_boot_a`。确认核心表、A 槽、主备 GPT、F2FS 映射、系统支持自动格式化、出厂标识与 9008 文件。安装还要先验证本机启动签名、根镜像和账户配置。选择「只读预检」不会切换模式或写设备。
3. 输入序列号确认后，工具请求进入 9008。需系统和设备允许使用随包的引导程序。只允许一个匹配的串口，先用 ADB 已核对的序列号所在出厂记录和主备 GPT 比对设备。只读对照 `persist` 内的一个 4 KiB 块，任务中只存其位置和摘要。禁止混用其他平板的备份或外部刷机 XML。
4. 离线阶段清零 `userdata` 前 64 MiB 和 64 MiB 的 `metadata`，按备份表、备份头、主表、主头顺序写 GPT，逐项读回。不会写 LBA 0、`persist`、`misc`、`super`、启动链或切换槽位。清空用于触发 Android 重建，不能用作全盘安全擦除。
5. 回读通过后工具重启平板。由 Android 按新边界重建文件系统。请完成初始设置。Android 模式重新开启 USB 调试、允许电脑并向 ADB Shell 授予 root。TWRP 模式手动回同机 TWRP，解密并挂载 `/data`。工具等候约 5 分钟，超时可以「继续中断任务」。核对同机核心表、GPT、新映射与新 F2FS 标识后，才会继续安装 macOS。不会二次清空。

### Android 回引与签名

首次安装从本机 96 MiB、带 AVB 尾部的 Android v4 `boot_a` 中提取 ARM64 Image。检查当前已签名的 `vbmeta_a` 对 boot 的公钥委派，以及同机 `vendor_boot_a`、`init_boot_a`、`dtbo_a` 的描述符。支持主线列出的两种入口指令和长度。已经部署兼容载体时不再重签。

随包有 445、447、454、470、495 的 `WITHOUT_UBL` 样本对应的 8 / 12 GiB 公开签名记录，共 10 组。样本名称只表示文件来源。即使签名匹配，工具箱仍要求 Bootloader 已解锁。只有本机原始 boot_a 整件、内存规格和待签名内容都命中时才自动采用，随后仍须核对本机的 AVB 委派、签名、属性、回滚索引和解压后的固件。工具不会更换签名委派。原厂 470 和该样本的内核相同，签名公钥不同，不能通用。已有兼容单槽 ESP 的用户无需提供这些文件。

如未匹配且没有已授权的匹配密钥，请先「导出待签名 boot_a」。把 `boot_a.unsigned.img` 和 `signing-request.json` 交给现有签名流程。取得与请求一致的完整 96 MiB 镜像后，在「更多选项」中指定。也可选已有的匹配密钥或放在 `private/boot_a.pem`，工具会自动核对公钥。源码树的上游公开测试密钥也仅在现有委派已匹配时使用。便携包不提供个人签名密钥，Recovery 原件内的公开测试用文件不用于更换本机签名委派。**只有原厂公钥、没有对应签名时，首次安装会在写盘前停下。** 不会修改 vbmeta、切槽、写入 B 槽或代替 Android 确认启动成功。

470 的自动充电套件同时核对 `ZUXOS_1.5.04.470_260625_PRC` 和内核摘要。445、447、454 与 470 可有相同内核，不能只按内核判断固件版本。其他版本可在「更多选项」指定同版 `adsp.mbn` 和 `adsp_dtb.mbn` 所在目录。没有同版文件时首次安装跳过关机充电组件，日常纯 ESP 更新保留原件。

### 已有双系统的 Fastboot 维护

通常直接选「更新 ESP 引导」或「更新 macOS 内核」。需要用 Fastboot 维护时，可只换内核、更新 ESP 引导或两者一起更新。已有单槽双系统默认只更新内核，保留当前菜单。确认窗口会列出实际更改的文件，一致时不写入。

- **准备执行**从已授权 root 的 Android 或已正常启动的 TWRP 开始。程序实时读取 FDT 和 ESP，核对 Data 头、Android 载体及分区布局，提示后手动进入同机 Bootloader Fastboot。进入后再按提示继续。程序核对序列号、`topaz_prc_wifi`、已解锁、A 槽、非 fastbootd、电量、4 KiB 逻辑块、分区容量与下载上限，最后单独确认写入。不会自动重启、写 GPT、替换 `boot_a` 或切槽。
- 支持 `fetch esp` 时会与本次 ADB 回读结果比较，确认后再读一次，写后核对整张 ESP。明确不支持时只使用本次 ADB 读取的原件，完成后仅报告 Fastboot 确认的发送和写入结果。传输异常、设备变化或核对失败时停止，不自动重试。底稿与回执保存在 `backups/序列号/fastboot-时间`。
- **只读预检**可以直接在 Bootloader Fastboot 做。无法回读时，可选择同机最近一次成功写入的回执目录和对应的完整 ESP 原件。回执、离线 ESP、手动填写的参数均不能替代写入前的实时核心表。

### 完成与恢复

- 不重建 Android 时，如新分区映射未生效，程序会按确认窗口显示的方案正常重启一次或等待手动重启。已有常驻 A 槽载体时需要手动选择 Android。CLI 可用 `--no-android-reboot` 在保留 Android 的方案中改为手动重启。日常 ESP 维护完成后不重启。
- 普通中断请保留工具箱和 `backups`，在原电脑上按原来的 Android root 或 TWRP 方式连接同一台平板，选择「继续中断任务」。只接受已保存方案的已知写入顺序和内容。旧版尚未完成的写入任务不跨版本续写。已完成的同机 ESP 备份仍可核对。
- 如果 9008 写入已开始但回读未完成，保持当前模式并保留备份，不强制重启或重复清空。此时工具不会盲目重发。仅在已确认新 GPT、已进入 Android 且能核对新的 F2FS 时才能继续。根镜像移动后可在续传页重选。
- `backups` 会包含本机 GPT 前后副本、相关引导原件、新镜像和检查点，部分操作还包括账户种子或日志。放在本机妥善保存。纯 ESP 回退不适用于撤销分区、格式化或旧 B 槽迁移。
- **已有桌面单独升级 OPD**　新装无需此步。保留原 Data 的迁移或升级可使用左侧栏底部「更新 OPD 控制面板」打开的 `macOS/OPD-14-ui584c.zip`。在平板上解压，双击 `Install-OPD.command`。旧版已启用锁屏音频省电时，先在旧版的音频页关闭，完成后按需重开。脚本以当前桌面用户核对签名、创建回退件、安装并检查服务。自然空闲提前熄屏后最初约 5 秒可能仍在已解锁会话，需要立即锁定请主动锁屏。

## 命令行

在解压目录运行。安装、分区、迁移、更新、恢复默认只读，只有 `--apply` 加现场输入 `APPLY 本机序列号` 才会写设备。Fastboot 维护 ESP 对应的确认词为 `ESP 本机序列号`。准备 TWRP 的确认词为 `TWRP 本机序列号`。导出签名请求的 `--apply` 只保存电脑文件。`patch-esp` 总是写入新的本地目录。

```powershell
.\启动TB710FU工具箱.cmd assets
.\启动TB710FU工具箱.cmd verify-package
.\启动TB710FU工具箱.cmd plan --offline D:\TB710FU_backup --mode rebuild --gib 96 --json
.\启动TB710FU工具箱.cmd check
.\启动TB710FU工具箱.cmd twrp-install --from-android --dry-run
.\启动TB710FU工具箱.cmd fdt --twrp --json
.\启动TB710FU工具箱.cmd check --twrp
.\启动TB710FU工具箱.cmd install --mode free --gib 64 --esp-mib 512 --dry-run
.\启动TB710FU工具箱.cmd install --mode rebuild --gib 96 --signed-boot D:\signed\boot_a.img
.\启动TB710FU工具箱.cmd partition --mode rebuild --gib 96
.\启动TB710FU工具箱.cmd migrate
.\启动TB710FU工具箱.cmd update-uefi
.\启动TB710FU工具箱.cmd update-kernel
.\启动TB710FU工具箱.cmd fastboot-esp --kernel-only --backup D:\saved\last-task
.\启动TB710FU工具箱.cmd resume
.\启动TB710FU工具箱.cmd patch-esp --ram 12 --source-esp D:\saved\esp.img --output D:\new-esp --include-kernel
```

命令行 `install --apply` 会依次询问用户名、系统密码和是否启用 PIN。可用 `--username` 指定用户名或加 `--no-pin` 选择系统密码登录。系统密码和 PIN 仅从交互终端读取，预检会使用随机测试值。

## 从源码构建

源码目录需 64 位 Python 3.11+ 和 Tk，构建 Windows 便携包使用带 Tcl/Tk 8.6 的 CPython 3.13。构建物、个人 ESP 和签名文件不进入版本库。源码打包先按 [TWRP 来源与核验](TWRP.md) 放好指定 ZIP，并自行准备本机有权使用的 9008 组件。将匹配的 `xbl_s_devprg_ns.melf`、`QSaharaServer.exe`、`fh_loader.exe`、`xerces-c_3_1.dll` 和 `QDLoader-9008.cab` 放在 `firmware/edl`，文件名和摘要见 [edl.py](edl.py)。这五项只随本地打包产物提供。导入前准备同次构建的 `verification.json`、`esp.img`、两套 `macos-esp-*gb` 固件和通过验证的 OPD 包。内置版本固定，其他构建可用 CLI 的 `--firmware` 显式选择独立目录。打包过程禁止混用其他构建。要重建预签名清单，在打包前运行 `python -B prepare_signatures.py --stock-zip <五份匹配的启动链 ZIP 路径>`。它仅处理原有委派与密钥一致的样本。可不生成清单，此时首次安装需要另配签名。

```powershell
python -m pip download --only-binary=:all: --no-deps --dest .work/wheels lz4==4.4.5
python -B import_assets.py --reference D:\build\TB710FU-pl585b-16KiB --artifacts D:\build\firmware --menus D:\build\arm64-menu --charging
python -B companion.py --application D:\build\ui584c\OPDTouchControl.zip --source D:\src\tools\tb710fu-touch-suite\OPDTouchControl
python -B -m unittest discover -v
python -B -m tests.gui_smoke
python -B zip_allinone.py
```

打包前需先准备 [Data 模板](macOS/BUILD.md)。新菜单只覆盖对应内存规格的 `MENU.EFI`，原签名输入保持不变。完整离线包另运行以下命令。目标根镜像与保留的解压目录须使用新路径。需要分盘保存时可将 `--unpack` 换成 `--unpack-to D:\Tools`，两种方案都会把 ZIP 保存在 `dist`。

```powershell
python -B build_root.py D:\images\userdata-root.img
python -B zip_allinone.py --offline --unpack
```

[验证记录和范围](VALIDATION.md) · [UEFI 代码来源](uefi/NOTICE.md)
