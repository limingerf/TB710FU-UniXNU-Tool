"""Package TB710FU-UniXNU-27.3-bf0838d-AllInOne-NoRoot.zip (without 12.4 GB root image)."""
from pathlib import Path
import hashlib, os, subprocess, tempfile, zipfile

BASE = Path(__file__).resolve().parent
LABEL = 'TB710FU-UniXNU-27.3-bf0838d-AllInOne-8G12G-NoRoot'
OUT = BASE / 'dist' / (LABEL + '.zip')

README = """TB710FU UniXNU 27.3 (bf0838d) | Windows x64 一体化工具箱 (8G/12G 双版本 + 自动屏蔽核适配)

【内置固件与硬件自适应】
- 内核/驱动模板：bf0838d（8G/12G 共用同一内核，自动读取设备 FDT 识别 6 核 MPIDR 并原位修补 ADT，
  同时按所选 8G/12G 内存版本自动切换 ADT 内存窗口与 DarwinBoot 启动参数）
- UEFI（unixnu-tb710uefi@d4a545c 48 行安全内存表基线，32 MiB 16K DarwinBoot + LZMA 直启）：
  * 8G 版本：uefi-build/boot-8g.img（Bank 0 安全布局 + Bank 1 8G 窗口，实测稳定）
  * 12G 版本：uefi-build/boot-12g.img（与 8G 同款 Bank 0 安全布局 + Bank 1 12G 窗口，配合 outside-bs=0 outside-splash-tail=0 实测 10.76 GiB 可用）

【根镜像放置位置】
- 本包不含 12.4 GB 根卷，请将原 RC1 中的 unixnu_minimal.apfs.zst（或未压缩 .img）
  放入本目录下的 root_image 文件夹即可（无需重新下载/上传根卷）。

【使用方法】
1. 解压到不含特殊字符的本地目录，平板进入 A 槽 TWRP 并连接 USB。
2. 双击「启动TB710FU工具箱.cmd」，按菜单编号选择：
   1) 全新安装 macOS：支持新建或重新划分 unixnu 分区 + 256 MiB 分块刷入根卷（支持断链自动重试与断点续刷，不再卡死在 30%）。
   2) 仅调整 / 创建 unixnu 分区（保留 Android 或清空重建）。
   3) 独立更新 UEFI (boot_b + 自动重签 vbmeta_b，保留 macOS 数据，不限制原机固件哈希)。
   4) 独立更新内核/驱动 vendor_boot_b（自动继承原机 Data 种子与序列号，保留 macOS 数据）。
   5) 同时更新 UEFI + vendor_boot_b（保留 macOS 数据）。
   6) 刷入自定义 boot.img / vendor_boot.img。
   7) 只读检查设备与分区状态。

【注意事项】
- 仅适用于已解锁、已有 A 槽 TWRP 的 Lenovo TB710FU。
- 所有写操作前均会自动备份到 backups 目录（请勿分享备份目录）。
- 启动脚本已内置 Python 路径自动探测，可绕过系统 PATH 异常导致的无法启动问题。
"""

ROOT_FOLDER_HINT = """请将根镜像文件（例如 unixnu_minimal.apfs.zst，约 12.4 GB）放到本文件夹中。
工具在执行「全新安装 macOS」时会自动识别本目录内的 .apfs.zst / .zst / .img 根镜像文件。
"""


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open('rb') as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def build():
    entries: dict[str, Path | bytes] = {
        'tb710fu_tool.py': BASE / 'tb710fu_tool.py',
        'layout.py': BASE / 'layout.py',
        'hardware_profile.py': BASE / 'hardware_profile.py',
        'personalize.py': BASE / 'personalize.py',
        'gpt.py': BASE / 'gpt.py',
        '启动TB710FU工具箱.cmd': BASE / '启动TB710FU工具箱.cmd',
        'README.txt': README.encode('utf-8-sig'),
        'root_image/把根卷放这里.txt': ROOT_FOLDER_HINT.encode('utf-8-sig'),
        'template.json': BASE / 'template.json',
        'images/vendor.template': BASE / 'images/vendor.template',
        'uefi-build/boot.img': BASE / 'uefi-build/boot.img',
        'uefi-build/boot-8g.img': BASE / 'uefi-build/boot-8g.img',
        'uefi-build/boot-12g.img': BASE / 'uefi-build/boot-12g.img',
    }
    for rel in (
        'bin/windows/adb.exe',
        'bin/windows/AdbWinApi.dll',
        'bin/windows/AdbWinUsbApi.dll',
        'bin/windows/libwinpthread-1.dll',
        'bin/windows/NOTICE.txt',
        'tools/avbtool.py',
        'tools/testkey_rsa4096.pem',
        'tools/libzstd.dll',
        'tools/zstd.LICENSE',
        'tools/openssl.LICENSE',
        'tools/openssl/openssl.exe',
        'tools/openssl/libcrypto-3-x64.dll',
        'tools/openssl/libssl-3-x64.dll',
        'tools/openssl/libwinpthread-1.dll',
    ):
        entries[rel] = BASE / rel

    # Safety check: no private serial / IP / personal private keys leaked
    # (tools/testkey_rsa4096.pem is the public AOSP AVB test key, pubkey sha1 2597c218...)
    blocked_literals = [
        b'-----BEGIN PRIVATE KEY-----',
        b'-----BEGIN RSA PRIVATE KEY-----',
    ]
    extra_blocked = [s.encode('utf-8') for s in os.environ.get('UX_FORBIDDEN_STRINGS', '').split(',') if s.strip()]
    for name, src in entries.items():
        data = src if isinstance(src, bytes) else src.read_bytes()
        for bad in blocked_literals + extra_blocked:
            if name == 'tools/testkey_rsa4096.pem' and b'PRIVATE KEY' in bad:
                continue
            assert bad not in data, f'Sensitive data found in {name}'

    tmp_zip = OUT.with_suffix('.partial')
    with zipfile.ZipFile(tmp_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
        for name, src in entries.items():
            arc = f'{LABEL}/{name}'
            if isinstance(src, bytes):
                z.writestr(arc, src)
            else:
                z.write(src, arc)

    with zipfile.ZipFile(tmp_zip) as z, tempfile.TemporaryDirectory() as td:
        assert z.testzip() is None
        assert len(z.namelist()) == len(entries)
        assert not any(n.endswith('.zst') for n in z.namelist())
        z.extractall(td)
        extracted = Path(td) / LABEL
        assert (extracted / 'root_image/把根卷放这里.txt').is_file()
        # End-to-end test of the extracted CMD launcher
        res = subprocess.run(
            ['cmd', '/c', 'echo. | 启动TB710FU工具箱.cmd -h'],
            cwd=extracted,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            check=True,
        )
        assert 'tb710fu_tool.py' in res.stdout, res.stdout + res.stderr

    tmp_zip.replace(OUT)
    digest = sha_file(OUT)
    OUT.with_suffix('.zip.sha256').write_text(f'{digest}  {OUT.name}\n', encoding='ascii')
    print(f'OK: {OUT} ({OUT.stat().st_size / (1 << 20):.2f} MiB) SHA256={digest}')


if __name__ == '__main__':
    build()
