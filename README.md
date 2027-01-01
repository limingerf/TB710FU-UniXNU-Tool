# TB710FU macOS 27.3 分发实验

对外测试使用 dist 下的两个 RC1 ZIP 和对应 .sha256。开发目录 images 和 manifest.json 已更新至 PL202（33959fa），使用 RC2 UEFI 和原有 120 GiB Data 种子。此组合已通过 AVB 和种子校验，尚未实机安装，ready 为 false。dist 现有压缩包未更新。不要分发整个工作目录。private、backups、.work、validation 包含本机账户材料、日志或设备数据。

## RC1 发布记录

UEFI 更新包用于匹配的 PL200 引导链，不重装 Data。Windows 整机测试包要求现有 unixnu 和 A 槽 TWRP。安装时替换模板里的空密码记录与 ADT 序列号占位，按实际分区定容，由本机新生成的 RSA 密钥签名 vendor_boot 和 vbmeta。boot 使用已签名的新 UEFI 版本。密钥在生成过程结束时删除。安装者需要自行保留密码。包内不提供开发机私钥。RC1 未做空白设备端到端安装验证。

维护者构建顺序为 build_uefi.py、编译 stream.c、stage_release.py、zip_release.py。使用 WSL 的 aarch64-linux-gnu-gcc -O2 -static -s stream.c -o dist/stage/tools/stream，先创建输出目录。使用 python .work/checkzip.py 复核 Windows ZIP 的打包模板。只分发 dist 根目录下的 ZIP 和校验文件。切勿直接打包 stage、原始签名目录或其他临时目录。

## 已有 PL200 的本机重装

进入 A 槽 TWRP，保持 USB 连接。先用 `python flash_unixnu.py reseed --dry-run` 只读核对 GPT、根镜像和 B 槽。双击「重装macOS.cmd」或执行 `python flash_unixnu.py reseed` 会按现有 unixnu 总字节数定容，重置 Data，并写入 vendor_boot_b 和 vbmeta_b。只备份引导、GPT 和元数据，无法恢复用户文件。启动 B 槽会改变 A/B 启动状态。

当前重装路径使用 private 下的本机专用账户种子，绑定测试平板。需要本地 PL200 编译产物、WSL Debian、mtools、AVB 工具和测试密钥。未启用自动登录。首次测试的无账户种子在设置助理遇到“检测到手动重新格式化的磁盘”，禁止直接分发或点“抹掉并恢复”。

### 2026-12-17 实机结果

本机 unixnu 为 155384623104 字节。Windows 从 GPT 计算 Data 目标为 136699015168 字节（127.31088 GiB）。本次未改变原有分区边界。使用原版 PL200 的 boot_b、内核和根镜像，仅更新 Data 元数据、vendor_boot_b 和 vbmeta_b。进入 Recovery 和启动 B 槽涉及启动控制状态变化。

实测包位于 `private/sized/e87a5eb65b70/155384623104-bytes`。本机专用种子由平板生成，在 Windows 等长替换了独占数据页内的扩容脚本，并重新计算种子身份和签名。首次挂载为 4 GiB，启动服务首次检查失败，第二次成功，APFS 扩至 33373783 个 4096 字节块。系统检查和脚本均返回 0，标记中的 UUID 和容量正确。后续启动检测到标记即退出。原始日志在 validation/install-retry.txt 和 validation/clean-retry.log。复核命令如下。

```powershell
python -X utf8 verify_firstboot.py private/sized/e87a5eb65b70/155384623104-bytes validation/clean-retry.log
```

当前 private 包仅供本机调试，登录使用原测试账户。Wi-Fi 和远程登录需要重新配置。签名记录默认保留 hardware_tested=false，禁止将含本地账户的包作为通用发布版。

## 原版 PL200 定容（无账户旧样包，仅离线测试）

在 D:\macos27 使用 Windows Python 3.12。只生成种子和空白覆盖层头可执行 `python size_seed.py --gib 64`。构建签名包用 `python pack_pl200.py --gib 64`，它也会重新生成种子。参数表示 unixnu 总容量，单位 GiB，包含 SHNGROOT、4 MiB 隔离空间、覆盖层和 1 GiB 日志预留。64 GiB 对应约 46.60 GiB Data 虚拟磁盘，实际可用空间还要扣除文件系统开销。

定容只改 DBRDISK1 的逻辑长度，初始 APFS 仍为 4 GiB。种子逻辑长度参与 SHNGSEED2 哈希，因此每种容量需要独立的 SHNGDATA 元数据、vendor_boot 和 vbmeta。不得用于既有 Data 的原地改容量。sized 目录按容量分开，每次重新打包会更新对应目录。修改种子后应重新打包，单独运行 size_seed.py 不会重签已有镜像。

当前签名脚本在维护者电脑上使用 WSL Debian、mtools、OpenSSL、.work/avb-verify.py 和本机 D:\avbtool 下的测试密钥。原仓库的 PL200 镜像只读。不要把私钥放入分发包。64 GiB 样包经 AVB 校验，boot、内核、ADT、vroot、trustcache、gpuaddon 和启动配置保持原样。运行 `python verify_local.py` 复核。

## 历史方案 A 共用签名包（未采用）

patches/board.patch 应用于独立的 TB710FU 开发副本，将 patches/ram.patch 和 patches/ufs.patch 放在副本的 patches/dynamic 下。构建脚本在临时目录对 ShengUfs 8f7ea0f2 加板级 0013、0014 后应用 ufs.patch，对 RamBlock 737f6dae 应用 ram.patch。原仓库无需修改。make_patches.py 可根据 .work 中的本地基线重新生成补丁。

此版本专用于 unixnu 单分区、默认日志预留、data-persist=2、大于 2 GiB 的种子。启动前必须正确初始化持久化窗口。无匹配头将拒绝发布 Data 盘。需重新编译、预链接、打包原始 images/data-4g.dbr 并签名。仅完成补丁应用检查和部分主机测试。上游 sparse.cpp 第 30 行在未打补丁时同样失败，测试把超过 2 GiB 的合法大小当作无效输入。

## 制种和验证

seedkit 基于固定版本 UniXNU 的 make-macos-data-seed.py、seed-data-grow.py 和 packed_ramdisk.py。在 macOS 26C5035r 独立临时目录中运行 `sudo sh build.sh`，从标准输入提供含 name 和 password 字段的 JSON。使用系统 Data 模板、预置本地管理员和完成设置标记，保留 Data UUID A7B710F0-8650-4D27-9A01-26C5035F0001。重新制种后哈希会变，需复核后更新 reseed.py 的 PRIVATE。启动任务核对挂载点、UUID、物理盘和根容器后扩容，成功才写 /var/db/.unixnu_apfs_resized。

已在平板独立磁盘镜像上测试 4 GiB 到 50036514816 字节，测试用独立 UUID。diskutil 重新挂载后改变了测试挂载点，重新定位后标记成功。根卷 UUID 84581E99-85BE-4957-AC53-2947E887B3E4 已与 ADT 对照。

旧系统 Data 曾在线缩至 116 GiB，再用扩容脚本恢复至 120 GiB。仅将标记路径改至测试目录。两次检查均返回 0，缩容前就有两个 inode 的压缩属性警告，未修复。记录见 validation/live-resize.log。A 槽 Android 正常开机未测试。

## 单独的 UEFI 工程

unixnu-tb710uefi 的 SEC 从引导器提供的 FDT 解析高地址内存，排除保留区，DXE 从资源 HOB 读取。低地址板级映射保持不变，FDT 无效时仅使用固定映射。已编译并用本机设备树和模拟增大内存、保留区的样本测试解析。新 FD 通过原 PL200 引导封装刷入 B 槽。串口 ram 命令实测高地址内存 6042 MiB，三段均与设备树吻合。macOS 重新启动后持久化 Data 挂载 33373783 个 4096 字节块。记录见 validation/ram-uefi.log 与 validation/newuefi.log。ADT 内存配置未修改，不能据此判定其他机型 macOS 实际可用内存上限。

## 分发前

- `python build_release.py --inspect` 复制并检查固定 120 GiB 种子的 PL200 基线，生成禁止安装的 manifest.json。该基线分区最少为 138 GiB。它不代表 sized/64。检查会更新 images 下的引导三件套。
- `python build_release.py --compress-only` 在压缩包不存在时执行 zstd -T0 -19，已有压缩包时解压校验。unixnu_minimal.apfs.zst 的内容格式为 SHNGROOT v2。
- `python build_release.py --signed <签名目录>` 使用 build-receipt.json。除 build、avb_verified、三件套哈希外，需要 root_sha256、seed_hash 和经过验证的 autoresize、hardware_tested。方案 A 使用 dynamic_data=true，PL200 定容包使用 partition_bytes。先补齐 bin/aarch64 的静态 busybox、sgdisk、zstd。BusyBox 需要支持 nc -s、ash pipefail、dd conv=fsync 等。清单哈希仅检查完整性。
- `python flash_unixnu.py install --dry-run --gib 64` 只读检查 A 槽 TWRP 和分区。正式安装先校验包，备份主备 GPT 和 B 槽三件套，需输入设备序列号确认。只支持已准备的空白 unixnu 或 userdata 之后足够的 GPT 空闲空间。不缩小 Android 文件系统，不恢复 GPT。GPT 备份不能恢复分区内容。写入中断后不要强行覆盖。
- `python flash_unixnu.py switch-android` 要求已进入 fastboot，核对型号并确认后切回 A 槽。尚未完成设备端整套流程验证。
