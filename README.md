# TB710FU 单槽 ESP 双系统工具箱 1.1

Windows x64 工具，适配联想 TB710FU 的 Android + macOS 27.3。双击 **启动TB710FU工具箱.cmd**。可先选「读取 GPT 备份」离线试算。检测设备前不会连接平板。

**Offline 完整包**已包含 27.3 根镜像、预装 OPD 的 Data 模板和运行环境。解压后在电脑端选择容量、设置账户和触控 PIN，核对本机序列号和清空范围后，工具自动执行分区、安装和回读。请使用本机匹配的 A 槽 TWRP 和已授权的启动签名。源码与小型便携包所需文件见下文。

**已有双系统**请选「更新 ESP 引导」或「更新 macOS 内核」。只有全新安装会创建账户、配置 PIN 和初始化 Data。

| 随包组件 | 版本与用途 |
| --- | --- |
| [原工具](https://github.com/limingerf/TB710FU-UniXNU-Tool/tree/78b19c2d03f1fa896d3ecf3cc009abaf20f7e7bc) | 基于 `78b19c2d` 改造，保留原版脱敏账户、设备树、根策略等 7 份模板文件 |
| [主线 UEFI](https://github.com/limingerf/unixnu-tb710uefi/tree/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06) | `469ee3a6`，8 / 12 GiB，单槽 A，TBMEM 动态内存、Android 回引 |
| [USB7 菜单](https://github.com/limingerf/unixnu-tb710uefi/pull/14) | 开发提交 `7977ea64`。充电页原地返回、实时电量、菜单就绪后计时 3 秒、交接前清理 USB 和 ADSP |
| macOS 内核 | A 槽 `pl585b`，`78ba3cde`，内层 UUID `D9BE5398-A968-39F8-926D-61F03C6E95C0`，16 KiB 页、32 MiB 对齐 |
| [OPD 控制板](https://github.com/limingerf/UniXNU-tb710fu/pull/142) | 14 版 `ui584c`，`0b148075`，主程序摘要前缀 `d94c328f`。新装预置控制板、OPDUnlock、桌面键盘与小屏优化，另带旧桌面升级包 |
| Android | [按上游规则](https://github.com/limingerf/unixnu-tb710uefi/blob/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06/Scripts/prepare_esp.py)提取本机的原厂内核。已有 ESP 时保留本机 Android。不会给其他机器套用 470 引导镜像 |

## 使用前

1. 将便携包完整解压至有写权限的 NTFS 目录。不要在压缩包里直接运行。它内置 Python、Tcl/Tk、ADB、Fastboot、OpenSSL 和 zstd。命令行 `verify-package` 可核对解压后的文件。
2. 首次安装、分区与迁移时，设备应能进入 **A 槽 TWRP**，已授权 USB 调试，恢复环境具有 root、`twrp`、`blockdev`、`dd`、`sha256sum`、内存盘 `/tmp`。只连接一台设备。关闭 MTP，重建 Android 前卸载 Data 和内部存储。若 A 槽尚未被标记为启动成功，先由 Android 正常开机确认。
3. **首次安装**先检测是否有匹配本机 AVB 委派的预签名。离线完整版直接使用内置根镜像，小型便携包另备原版 27.3 根镜像。根镜像可在界面手动指定，或放进 `root_image`，文件名以 `unixnu` 或 `userdata-root` 开头。项目目录下也会寻找上一级的 `userdata-root.img`。支持原版 v2 的 `.img`、`.apfs` 和 `.zst`，原版未压缩 v1 可自动补齐 VROOT 表，源文件不变。已存在且全量校验一致的根区会跳过写入。
4. 先备份需要保留的文件。**重建 Android 会清空应用、照片和内部存储。重新安装 macOS 会重置 macOS Data 和账户。** 电脑上的分区表或 ESP 备份不能代替个人数据备份。

## 选择操作

| 本机情况 | 在左侧选择 | 工具完成的工作 |
| --- | --- | --- |
| 仅 Android，或已单独划好空间 | 安装 macOS | 校验启动链、根镜像及 CPU，按容量分区，初始化 Data、账户和 ESP，最后才部署签过名的 A 槽载体 |
| 仅需分区 | 只划分双系统空间 | 准备 GPT 和空白 macOS 区域，新建 ESP 时创建 FAT32。不会安装系统或替换引导。再安装时选「复用现有布局」 |
| 旧版 B 槽工具装过 27.3，有 unixnu，尚无 ESP | 迁移旧版并保留 Data | 只读提取旧 `vendor_boot_b` 的种子、设备树和配套文件。核对根区、种子和 Data 绝对位置，换为 A 槽内核与菜单 |
| 已有兼容 A 槽 ESP | 更新 ESP 引导 | 合并更新 MENU、TBMEM、ADT 和 unixnu.toml，保留原厂 Android、内核、账户、Data 和其他 ESP 文件 |
| 已有 ESP，要升到当前内核 | 更新 macOS 内核 | 仅替换 `kernel.macho`，保留当前菜单、动态内存及其他文件。确认前会显示新旧内核摘要。旧版尚未完成内存适配时，先检查 ESP 引导 |
| 已有完整 ESP，设备在 Bootloader Fastboot | Fastboot 更新 ESP | 选择只更新内核、只更新 USB7 引导或两者。仅允许写 `esp`，不切槽或重启 |
| 最近一次纯 ESP 更新需要撤回 | 恢复上次 ESP | 选择对应的 `backups/序列号/esp-时间` 目录。必须是同一设备、相同 GPT 和引导，现有 ESP 与上次更新的结果一致 |
| USB 中断、电脑退出或映射未重载 | 继续中断任务 | 从同一份工具箱找回检查点，重新核对设备和文件，已完成的块跳过。已有 ESP 的写入进度与原件和目标不相符时停止。若根镜像移过位置，可重新指定 |
| 只想生成文件 | 导出待签名 boot_a / 离线更新 ESP | 第一项只向电脑导出本机签名请求。第二项无需连接设备，从完整 FAT32 副本生成 `esp.img` 和 `result.json`，不覆盖原件 |

### 首次安装与无键盘登录

1. 点「检测 TWRP 设备」，再选「安装 macOS」和所需容量。可先「只读预检」。直接点「准备执行」同样会做完整预检。
2. 在一个窗口设置管理员用户名和系统密码。用户名默认 `tb710fu`，可换成 1–31 位小写字母、数字、下划线或连字符，以小写字母开头。系统密码至少 10 个字符，建议选择屏幕键盘可以直接输入的字符。
3. 「用平板触控 PIN 登录和解锁」默认开启。选择开启时必须两次输入相同的 4–8 位数字，保留前导零。工具用 OPD 原有格式加密保存系统密码，仍可用系统密码登录。取消后不生成 PIN 配置，保留系统登录窗口与无障碍键盘。
4. 核对实际写入范围和序列号。安装完成后手动退出 TWRP。建议先确认 Android 正常启动，再从菜单进入 macOS。**安卓双启动未充分实测，请自行测试。**
5. 首次开机由平板上的一次性任务校验签名、平台标识、登录服务和系统原设置备份，再调用 OPD 的启用命令。系统先显示密码页时，直接用[登录窗口的无障碍键盘](https://support.apple.com/zh-cn/guide/mac-help/mchlaa57f797/mac)输入系统密码。进入桌面后可在 OPD「电源与系统」检查触控锁屏。启用失败会保留系统密码入口。更改系统密码后同步更新 OPD 的凭据。
6. 控制板随桌面启动。首次引导可直接打开「系统设置 → 隐私与安全性 → 辅助功能」。**请亲自允许 OPDTouchControl**，列表中没有时从「应用程序」添加。用手写笔时再确认蓝牙。个人设备需要用户确认[辅助功能权限](https://support.apple.com/zh-cn/guide/mac-help/mh43185/mac)，安装器不会改写隐私数据库。授权前可从屏幕边缘手动调出键盘。

桌面预设开启键盘边缘按钮、双击唤出、输入框自动弹出、窗口避让、外接键盘时收起、自动旋转、边缘防误触、轻点点击、大侧栏和 48 点 Dock。首次登录按内屏方向尝试 1024 × 640 或 640 × 1024 的同刷新率 HiDPI 模式。没有对应模式时保留当前显示。控制板与登录组件的移植许可见 [LICENSE.OPPO](macOS/LICENSE.OPPO)。

系统根区按 27.3 原始摘要验证。应用和账户安装在配套的可写 Data 卷，单独复制 `.zst` 不会完成这些配置。ESP 内的账户占位记录不含密码校验值和 PIN 凭据。首次安装时把系统随机盐密码记录和 OPD 加密配置写到持久化 Data，先验证数据页，再写位图和有效头。续传文件由当前 Windows 账户的 [DPAPI](https://learn.microsoft.com/zh-cn/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 保护，安装成功后删除。续传时请使用原电脑和同一 Windows 账户。

### 容量怎么算

- **仅使用未分配空间**是默认值。Android 文件系统内显示的空闲容量不能直接拿来建分区。旧 macOS 所占空间只有在明确允许清空旧系统时才可重新规划。
- **清空并重建 Android** 用于可用空间不足，或重新安排已有双系统的边界。根据实际 GPT 计算新边界，保留至少 32 GiB Android 数据区。通过 TWRP 执行 Format Data，校验新 F2FS 双超级块和标识。工具不做加密 F2FS 原地无损缩容。
- **复用现有布局**保留分区大小。已有 ESP 会先备份再合并文件，不重新格式化。macOS 重装仍会重置其 Data。
- macOS 总量是 `unixnu` 的整 GiB 容量，可用预设或手输，至少 22 GiB，另算新 ESP 的 260–2048 MiB，默认 512 MiB。新装的 Data 需要再扣除根区、4 MiB 间隔、头和位图、1024 MiB 日志预留。最大值以本机 GPT 计算结果为准。
- 以一份 256 GB 机器的原厂 GPT 为例，64 GiB 给 macOS 时，Android 数据区约 150.21 GiB，macOS Data 约 46.60 GiB。改为 96 GiB 时，分别约 118.21 和 78.60 GiB。两例都需要重建 Android。
- **迁移**优先使用已有连续空闲区。尾部不足时，只从已验证的 1024 MiB 日志预留中释放空间，保留至少 512 MiB，并备份被释放的旧尾部。典型 256 GB 布局会释放 512 MiB，对齐后得到 511 MiB ESP。迁移保留原 Data，无法同时自选新的 Data 容量。详见[主线分区说明](https://github.com/limingerf/unixnu-tb710uefi/blob/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06/docs/ESP_PARTITIONING.md)。

### Android 回引与签名

首次安装从本机 96 MiB、带 AVB 尾部的 Android v4 `boot_a` 中提取 ARM64 Image。检查当前已签名的 `vbmeta_a` 对 boot 的公钥委派，以及同机 `vendor_boot_a`、`init_boot_a`、`dtbo_a` 的描述符。支持主线列出的两种入口指令和长度。已经部署兼容载体时不再重签。

随包有 445、447、454、470、495 的 `WITHOUT_UBL` 样本对应的 8 / 12 GiB 公开签名记录，共 10 组。只有本机原始 boot_a 整件、内存规格和待签名内容都命中时才自动采用，随后仍须核对本机的 AVB 委派、签名、属性、回滚索引和解压后的固件。工具不会更换签名委派。原厂 470 和该样本的内核相同，签名公钥不同，不能通用。已有兼容单槽 ESP 的用户无需提供这些文件。

如未匹配且没有已授权的匹配密钥，请先「导出待签名 boot_a」。把 `boot_a.unsigned.img` 和 `signing-request.json` 交给现有签名流程。取得与请求一致的完整 96 MiB 镜像后，在「更多选项」中指定。也可选已有的匹配密钥或放在 `private/boot_a.pem`，工具会自动核对公钥。源码树的上游公开测试密钥也仅在现有委派已匹配时使用。便携包不带私钥。**只有原厂公钥、没有对应签名时，首次安装会在写盘前停下。** 不会修改 vbmeta、切槽、写入 B 槽或代替 Android 确认启动成功。

470 的自动充电套件同时核对 `ZUXOS_1.5.04.470_260625_PRC` 和内核摘要。445、447、454 与 470 可有相同内核，不能只按内核判断固件版本。其他版本可在「更多选项」指定同版 `adsp.mbn` 和 `adsp_dtb.mbn` 所在目录。没有同版文件时首次安装跳过关机充电组件，日常纯 ESP 更新保留原件。

### 已有双系统的 Fastboot 维护

在平板启动菜单进入 **Bootloader Fastboot**，打开左侧「Fastboot 更新 ESP」，选择更新范围后直接预检。不需要 ADB。该入口检查 `topaz_prc_wifi`、已解锁、A 槽活动且已确认、非 fastbootd、供电状态、4 KiB 逻辑块、分区大小与传输上限。不能用来首次安装、改 GPT 或替换 boot_a。

- 支持 `fetch esp` 时读取当前分区，确认后再次读取，写后验证整张 ESP。出现 USB 错误、短读或回读不符会停止。
- 不支持读取时，必须选择**同一台设备上一次成功写入**的回执目录，并确认之后未再更改 ESP。可用本工具的已完成 TWRP 或 Fastboot 任务目录，工具会自动找出原件。外部记录需含 `flash-request.json` 和 `flash-result.json`，并指定对应的完整 ESP 原件。工具会核对序列号摘要、容量和镜像摘要，检查本机备份目录和所选 `live*` 回执集合内的较新写入。它无法检测另一台电脑未记录的更新。不确定时改用 TWRP 回读。
- TWRP 检测到已有单槽双系统、或切换到 Fastboot 维护页时，界面默认只更新 macOS 内核，保留自定义菜单。选择 USB7 引导会按需替换原菜单。确认窗口列出变更文件，无变化时不写。新的回执、底稿和镜像保留在 `backups/序列号/fastboot-时间`。无回读设备仅报告 Fastboot 返回的发送和写入结果。中断或结果未知时保留当前模式和原件，不自动重复写入。

### 完成与恢复

- TWRP 模式按需重读分区表。若系统未更新映射，首次安装可重进一次 A 槽 TWRP。CLI 可加 `--no-recovery-reboot` 改为手动重进。程序结束时留在恢复环境，不自动重启到系统。首次进入启动菜单时建议先验证 Android，再从菜单选 macOS。
- 中断时保留原目录的 `backups`，回到同一设备 A 槽 TWRP，直接进入「继续中断任务」。只允许原方案的精确 GPT 写入顺序。若 Format Data 已发出但响应丢失，先验证新文件系统，绝不自动二次格式化。若无法确认新文件系统，需在恢复环境核实结果。未知表损坏、签名或备份不符时禁止强制续写。
- `backups` 会包含本机 GPT 前后副本、相关引导原件、新镜像和检查点，部分操作还包括账户种子或日志。放在本机妥善保存。纯 ESP 回退不适用于撤销分区、格式化或旧 B 槽迁移。
- **已有桌面单独升级 OPD**　新装无需此步。保留原 Data 的迁移或升级可使用「旧版更新 OPD 14」打开的 `macOS/OPD-14-ui584c.zip`。在平板上解压，双击 `Install-OPD.command`。旧版已启用锁屏音频省电时，先在旧版的音频页关闭，完成后按需重开。脚本以当前桌面用户核对签名、创建回退件、安装并检查服务。自然空闲提前熄屏后最初约 5 秒可能仍在已解锁会话，需要立即锁定请主动锁屏。

## 命令行

在解压目录运行。安装、分区、迁移、更新、恢复默认只读，只有 `--apply` 加现场输入 `APPLY 本机序列号` 才会写设备。Fastboot 对应的确认词为 `ESP 本机序列号`。导出签名请求的 `--apply` 只保存电脑文件。`patch-esp` 总是写入新的本地目录。

```powershell
.\启动TB710FU工具箱.cmd assets
.\启动TB710FU工具箱.cmd verify-package
.\启动TB710FU工具箱.cmd plan --offline D:\TB710FU_backup --mode rebuild --gib 96 --json
.\启动TB710FU工具箱.cmd check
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

源码目录需 64 位 Python 3.11+ 和 Tk，构建 Windows 便携包使用带 Tcl/Tk 8.6 的 CPython 3.13。构建物、个人 ESP 和签名文件不进入版本库。导入前准备同次构建的 `verification.json`、`esp.img`、两套 `macos-esp-*gb` 固件和通过验证的 OPD 包。内置版本固定，其他构建可用 CLI 的 `--firmware` 显式选择独立目录。打包过程禁止混用其他构建。要重建预签名清单，在打包前运行 `python -B prepare_signatures.py --stock-zip <五份匹配的启动链 ZIP 路径>`。它仅处理原有委派与密钥一致的样本。可不生成清单，此时首次安装需要另配签名。

```powershell
python -B import_assets.py --reference D:\build\TB710FU-pl585b-16KiB --artifacts D:\build\firmware --menus D:\build\usb7 --charging
python -B companion.py --application D:\build\ui584c\OPDTouchControl.zip --source D:\src\tools\tb710fu-touch-suite\OPDTouchControl
python -B -m unittest discover -v
python -B -m tests.gui_smoke
python -B zip_allinone.py
```

打包前需先准备 [Data 模板](macOS/BUILD.md)。USB7 只覆盖对应内存规格的菜单，原签名输入保持不变。完整离线包另运行以下命令。目标根镜像与保留的解压目录须使用新路径。

```powershell
python -B build_root.py D:\images\userdata-root.img
python -B zip_allinone.py --offline --unpack
```

[验证记录和范围](VALIDATION.md) · [UEFI 代码来源](uefi/NOTICE.md)
