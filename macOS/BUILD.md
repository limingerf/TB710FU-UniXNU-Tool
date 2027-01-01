# 准备平板 Data 模板

普通用户使用 Windows 离线包即可。以下流程供打包维护者使用。源代码仓库不含账户数据、系统镜像、设备备份或本机签名材料。

## 生成未个性化的模板

在 Apple Silicon Mac 上使用普通构建账户、Xcode、Python 3.11+ 以及全新的工作目录。先准备 [TB710FU 触控套件](https://github.com/limingerf/UniXNU-tb710fu/pull/142) 对应的源代码和已核对的 ui584c 构建件。控制板、插件和伴随组件须来自同一版本。应用许可见 [LICENSE.OPPO](LICENSE.OPPO)。

```sh
# 在工具箱源码根目录操作。设置 SUITE 为 tools/tb710fu-touch-suite 的绝对路径。
mkdir -m 700 build
python3 -B -c "from personalize import SEED,template; from pathlib import Path; Path('build/stock.dbr').write_bytes(template()[SEED])"
bash "$SUITE/build-only.sh" "$PWD/build/control"
python3 -B macOS/build_tablet.py build/stock.dbr "$SUITE" build/control build/blank
python3 -B macOS/seal_tablet.py build/blank build/verified.dbr
python3 -B tests/opd_firstboot.py
```

`build_tablet.py` 要求上游原始脱敏 DBR，展开 4 GiB 的临时 APFS 容器。它只向这份临时镜像写文件，核对控制板主程序、签名和启动脚本，不运行登录插件、不启动服务、不修改构建机的偏好设置。卸载后按 4096 字节页重打包。普通挂载可能把新文件的磁盘所有者记为 99。第二步只根据本次生成的 inode 清单，把指定的服务和应用设为 root:wheel，把首个用户的文件设为 501:20。

新生成的 APFS 镜像包含本次文件时间和事务编号，整件散列可与已核对的便携版不同。请用只读 `fsck_apfs -n` 和挂载回读复核新镜像，再把它复制为 `firmware/opd-data.dbr`。正式打包时 `tablet.ASSET_SHA` 必须对应此次复核值。控制板主程序、应用 ZIP 或固件变更也需要独立核对后更新对应版本记录，不能直接混入本发行版。现有工具箱目录可直接取回同版本的通用 `firmware/opd-data.dbr`，不要从安装过的平板或已生成的 ESP 中提取账户。

## 数据与登录

- 新装只修改固定模板里已有的 APFS 记录。用户名涉及主目录和账户文件的目录项、文件名、数据长度、管理员和职员组。每次安装生成新账户 UUID。校验规则按 [Apple File System Reference](https://developer.apple.com/support/downloads/Apple-File-System-Reference.pdf) 中的目录键和文件记录实现。此工具不支持任意 APFS 卷。
- 账户的密码校验记录与加密 PIN 配置使用持久化 Data 页。ESP 上的种子保留空密码占位及无效的初始化请求。启用 PIN 时按 [XNU 的 ARM 平台标识生成逻辑](https://github.com/apple-oss-distributions/xnu/blob/main/iokit/Kernel/IOPlatformExpert.cpp#L2090-L2119) 计算 OPD 需要的 UUID。平台标识来自 ADT，不能代表每台平板都具备独立硬件密钥。
- Windows 使用 [OpenSSL EVP](https://docs.openssl.org/3.3/man3/EVP_EncryptInit/) 生成和 OPDUnlock v1 兼容的 AES-256-GCM 凭据。首启时校验平台标识、签名、用户、OPD 服务和原生登录备份，调用 OPD 自带的 `opd-unlock-ctl`。脚本不会启动自动登录，也不接收明文 PIN 或系统密码。未选择 PIN 时不更改登录方式。
- 首次成功登录后，OPD 提供自己的密码键盘。若插件尚未接管，登录窗口保留系统辅助键盘。在 OPD 的「电源与系统」可关闭触控登录。用户授权在桌面完成，不写入 TCC 数据库。旧版迁移不执行新装初始化。

## 独立回归

`tests/opd_firstboot.py` 在临时目录模拟服务调用并用系统编译器检查两段提示脚本。可用以下固定测试账户验证 OPD 读取 Windows 生成的配置，测试数据不用于安装。先在 Windows 工具箱源码目录生成虚构样本。

```powershell
New-Item -Path build -ItemType Directory -Force
python -B -X utf8 -c "from enrollment import envelope; from personalize import template,ADT; from pathlib import Path; Path('build/synthetic.json').write_bytes(envelope(template()[ADT],'qa_tablet','SYNTHETIC-测试-42','001247'))"
```

仅把该测试样本传入 Mac 的 `build` 目录，运行以下命令。

```sh
clang++ -std=c++17 -O2 -I"$SUITE/OPDUnlock" tests/opd_interop.cpp -o build/interop
build/interop < build/synthetic.json
```
