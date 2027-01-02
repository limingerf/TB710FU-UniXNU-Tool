# 没有 Android root 时使用 TWRP

**只支持 Bootloader 已解锁、A 槽已确认启动成功的 TB710FU。** 不用 Android root 也能通过 TWRP 的 ADB Shell 读取核心表。锁定、解锁状态不明、设备或槽位不符都会停止。工具箱没有解锁或修改信任链的步骤。

| 目前的情况 | 操作 |
| --- | --- |
| Android 已为 ADB Shell 授予 root | 右上角选「Android root」并检测设备，无需安装 TWRP |
| 已经在 TWRP 主界面 | 退出 Sideload 和 Fastbootd，在右上角选「TWRP」并检测设备，无需再次刷入 |
| Android 没有 root，A 槽仍为 Android 内核，尚无 ESP | 可以选左侧「无 root 安装 TWRP」 |
| 已经安装单槽 UEFI 或已有 ESP | 工具箱不再覆盖 Recovery。日常更新请用 Android root |

[上游的单槽说明](https://github.com/limingerf/unixnu-tb710uefi/blob/469ee3a671ba3ff91cfb29743c3aeb70a7b85d06/docs/SINGLE-SLOT-ESP-BOOT.md)和 [TWRP 的 BoardConfig](https://github.com/WASDDestroy/android_device_TB710FU_recovery/blob/75c482e88781cb4682365714340822ecd06d2e70/BoardConfig.mk)都涉及这一限制。这个 100 MiB 的 v4 Recovery 只有 ramdisk，启动要用活动槽的内核。安装单槽 UEFI 会替换 `boot_a`。仅写入 `recovery_a` 无法恢复独立的 Recovery 启动入口。即使只分过区、尚未写入 UEFI，工具箱也会保守地拦住已有 ESP 的设备。已能正常进入 TWRP 时可以直接检测。

## 首次准备

1. 先备好同版原始 Recovery。只连接目标平板，保持电量充足，暂缓系统更新。这个 TWRP 允许电脑直接使用 root ADB，只接可信的电脑。
2. 选择「无 root 安装 TWRP」。默认从已开启 USB 调试、已允许这台电脑的 A 槽 Android 开始。已在 Bootloader Fastboot 时取消勾选「从无 root 的 Android 开始」。Fastbootd 不是 Bootloader。
3. 「只读预检」停留在当前模式。从 Android 开始时只检查机型、槽位和解锁等状态。「准备安装 TWRP」会先请你确认重启到 Bootloader。进入后检查同机序列号、机型、解锁、A 槽状态、ESP 是否存在、分区容量、电量及下载上限。
4. **刷入会覆盖原来的 `recovery_a`**。电脑会单独请求确认。支持 Fastboot 回读时，先备份 `recovery-before.img` 并在确认后重读。内容已一致时跳过写入。明确不支持回读则提示无法自动备份，需自备同版原件和还原方法。传输故障或读不完整会中止。记录保存在 `backups/序列号/twrp-时间/`。这一步不写 `boot_a`、B 槽、GPT 或用户分区。
5. 刷入完成会请求重启到 Recovery。若未能自动进入，请在设备上手动进入，再选择「TWRP」检测。**不要因为超时重刷**。停在 TWRP 主界面，工具通过直接的 UID 0 Shell 读取 `/sys/firmware/fdt` 和 `/proc/meminfo`。正常自动返回时还会从同机回读整个 `recovery_a` 并核对 SHA-256。
6. 检测通过后选择安装或迁移，再核对容量、账户与写入范围。准备 TWRP 不会自动开始安装 macOS。首次部署的 `boot_a` 仍须符合本机的 AVB 委派和签名要求。

**准备 Recovery 是独立操作，允许在还没有 FDT 时执行。** 安装、分区、迁移、ESP 维护和断点续跑均需有效的当次核心表。缺失、损坏、核心数量或内存不匹配会停止。不会通过存储中的 DTB、备份或手工输入继续刷机。该版本不带内核，是否导出 FDT 取决于实际启动的 Android 内核。

## 分区和恢复

- 保留 Android 时无需 9008。新增分区的映射未生效时可重启回同机 TWRP 加载新表。
- 只有明确选择「清空并重建 Android」才使用 9008。所有 Android 用户数据会丢失。先备份，预装 9008 驱动。在 TWRP 解密并挂载 `/data`，再做预检。仅检测 CPU 无需解密。可在「无 root 安装 TWRP」页点「已经在 TWRP，只读核心表」。此项读取内存、启用和屏蔽核心，不保存设备树或打开分区。
- 重建要核对 Android 原始 F2FS 双超级块、UUID 和设备映射。TWRP 模式只接受已核对可自动重建的 `vendor_boot_a` 整件摘要，目前覆盖 445、447、454、470、495 的对应样本。相同版本号不能代替文件校验。
- 9008 回读成功并重启后，**先让 Android 正常启动、完成初始设置并重建数据区**，再手动进入同机 A 槽 TWRP，解密并挂载 `/data`。电脑等待约 5 分钟，超时后选「TWRP」和「继续中断任务」。工具核对新映射、F2FS、出厂标识和核心表后继续，不再重复清空。若 9008 写入结果未知，保持当前模式并保留备份，不要强制重启。
- 中断后使用原任务的连接方式。不要在 TWRP 中另外格式化、切换槽位、安装 root 或修改启动链。新装单槽 UEFI 完成后，首次回到 Android 建议准备好 ADB Shell root，供之后维护使用。

## 命令行

默认只读。准备操作用 `TWRP 本机序列号` 现场确认。加 `--from-android` 时先确认重启到 Fastboot，进入后再确认 Recovery 操作。已在 Bootloader 可省略该参数。`--twrp` 只选择连接方式，绝不会自动刷 Recovery。

```powershell
.\启动TB710FU工具箱.cmd twrp-install --from-android
.\启动TB710FU工具箱.cmd twrp-install --from-android --apply
.\启动TB710FU工具箱.cmd fdt --twrp --json
.\启动TB710FU工具箱.cmd check --twrp --json
.\启动TB710FU工具箱.cmd install --twrp --mode free --gib 64 --dry-run
.\启动TB710FU工具箱.cmd resume --twrp
```

## 版本与重建

两个 Windows 便携包都包含 [WASDDestroy v1.0.0 原始发布包](https://github.com/WASDDestroy/android_device_TB710FU_recovery/releases/tag/v1.0.0)。保持原签名和文件名，离线使用。工具箱只调用读取核心表和安装所需的 ADB 命令，不调用该 Recovery 中的其他高级功能。

| 内容 | 值 |
| --- | --- |
| 设备树 | [75c482e88781cb4682365714340822ecd06d2e70](https://github.com/WASDDestroy/android_device_TB710FU_recovery/tree/75c482e88781cb4682365714340822ecd06d2e70) |
| 包内路径 | `firmware/recovery/TWRP_topaz_20261103_e466e9.zip` |
| ZIP SHA-256 | `2a75c661266171f396d3436ba73866308e77c3a8822c8cee52bf8a0966e466e9` |
| 镜像 SHA-256 | `fdc56ae37f86d833239c547816bb15c888ebd2db95f2d80ea1fbe3ce8c0f5b14` |

源码目录不保存发布镜像。下载上表原包到指定位置，运行 `python -B tb710fu_tool.py assets` 可检查压缩包、镜像及 AVB 签名。

- 从源码编译请使用 Linux x86_64 的 [TWRP 16 构建环境](https://github.com/TWRP-Test/platform_manifest_twrp_aosp/tree/twrp-16.0) 和 repo，运行 `bash tools/build_twrp.sh /work/topaz-build`，目标目录须尚未创建。输出 `out/target/product/topaz/recovery.img` 和本次构建的 `platform-resolved.xml`。完整编译使用当时的各平台仓库版本，产物不自动替代便携包的固定镜像。
- 复现签名发布镜像可用 Python 的 lz4 库及 `tools/reproduce_twrp.py`。另备上述设备树和 [AOSP mkbootimg](https://android.googlesource.com/platform/system/tools/mkbootimg/+/808ecd09666ffe0ff5800f02af693abce56eb395)。运行 `python -B tools/reproduce_twrp.py <设备树目录> <mkbootimg目录> <新输出文件>`，用设备源码的 491 项文件、原发行版的平台二进制和文件元数据重建 ramdisk 与镜像。仅当完整签名覆盖区逐字节一致时才复用原版尾部。

TWRP 及设备代码归各自作者所有。平台源码和许可见 [TWRP-Test](https://github.com/TWRP-Test/android_bootable_recovery/tree/twrp-16.0)，设备文件和预编译组件来源见[设备仓库说明](https://github.com/WASDDestroy/android_device_TB710FU_recovery/blob/75c482e88781cb4682365714340822ecd06d2e70/README.md)。保留原件所附的许可和声明。
