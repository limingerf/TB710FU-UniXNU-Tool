"""Build and smoke-test the Windows x64 portable ZIP from an explicit list of inputs."""
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zipfile

import bootchain
import edl
import firmware
import companion
import release
import tablet
import twrp
from rootfs import Root, ZST_NAME
from layout import MIB, ROOT_BYTES, ROOT_SHA, digest, require
from personalize import PIN, template

BASE = Path(__file__).resolve().parent
LABEL = f'TB710FU-ESP-Toolbox-{firmware.TOOL_VERSION}-Windows-x64'
LZ4_WHEEL = BASE/'.work/wheels/lz4-4.4.5-cp313-cp313-win_amd64.whl'
LZ4_SHA = 'da68497f78953017deb20edff0dba95641cc86e7423dfadf7c0264e1ac60dc22'
ROOT_FILE = 'root_image/'+ZST_NAME
CMD = '启动TB710FU工具箱.cmd'
FILES = (
    'bootchain.py','companion.py','release.py','desktop.py','espfs.py','firmware.py','gpt.py','hardware_profile.py',
    'edl.py','fastboot_esp.py','jobs.py','layout.py','offline.py','personalize.py','rootfs.py','tb710fu_tool.py','精简包使用说明.txt','工具箱简易教程.html','transport.py','workflow.py',
    'enrollment.py','tablet.py','macOS/LICENSE.OPPO','macOS/BUILD.md','template.json','README.md','VALIDATION.md','TWRP.md','twrp.py',CMD,
    'uefi/__init__.py','uefi/boot_profile.py','uefi/check_profile.py','uefi/ram_profile.py',
    'uefi/prepare_esp.py','uefi/tb710fu_android.py','uefi/tb710fu_memory.py','uefi/MemoryMapLib.c','uefi/Mid12.inc','uefi/NOTICE.md',
    'bin/windows/adb.exe','bin/windows/fastboot.exe','bin/windows/AdbWinApi.dll','bin/windows/AdbWinUsbApi.dll',
    'bin/windows/libwinpthread-1.dll','bin/windows/NOTICE.txt',
    'tools/avbtool.py','tools/libzstd.dll','tools/zstd.LICENSE','tools/openssl.LICENSE',
    'tools/openssl/openssl.exe','tools/openssl/libcrypto-3-x64.dll','tools/openssl/libssl-3-x64.dll',
    'tools/openssl/libwinpthread-1.dll',
)
START = """TB710FU 双系统工具箱 {version} · ARM64 内核兼容版   ·   Windows x64

完整解压后双击「启动TB710FU工具箱.cmd」。第一次使用请先打开「工具箱简易教程.html」。
{root}
仅支持已经解锁 Bootloader 的 TB710FU A 槽。锁定或状态不明时停止。工具箱不会自动解锁。
有 root 时请在 Android 中开启 USB 调试，允许电脑并向 ADB Shell 授予 root，选「Android root」检测设备。
无 root 且尚未安装单槽 ESP 时，可以选「无 root 安装 TWRP」。已在 TWRP 主界面可直接选「TWRP」检测。
准备 TWRP 是独立操作，需要确认覆盖 recovery_a。无法自动备份时请先自备同版原件，详见 TWRP.md。
安装单槽 UEFI 后 recovery_a 不能独立启动，日常维护请使用 Android root。
两种方式都须从 /sys/firmware/fdt 读到有效的 6 核表。读取失败将停止一键安装、迁移与更新。
新装会初始化 macOS。仅「清空并重建 Android」使用 9008，会清空照片、应用和内部存储。
选择重建前备份数据并安装 Qualcomm 9008 驱动，离线驱动包在 firmware/edl。重建后使用原连接方式继续。
重建时没有确认 9008 写入结果，请保持当前模式并保留 backups，不要重复清空。
首次安装将自动匹配本机 AVB 委派与预签名记录。原厂公钥需另备匹配签名，包内没有私钥。
已有单槽 ESP 如要保留自定义菜单，请选择「更新 macOS 内核」。先做只读预检。
新装时可自定用户名、密码和数字 PIN。默认启用 OPD，首次进入桌面按提示允许辅助功能。
本版按 ARM64 镜像结构和跳转目标检查内核。已有单槽 ESP 请选择「更新 ESP 引导」，不需要根镜像。
原一级引导支持 +4 入口。+0 需要新版一级引导，仅更新 ESP 不会替换 boot_a。
安卓双启动未充分实测，请自行测试。
详细步骤和中断恢复方法见 README.md。
"""
HINT = """要新装 macOS，把 unixnu_minimal.apfs.zst.001 至 .007 共 7 个文件直接放在这里。
不用解压或合并分卷，不要在这里再建一层 root_image。也可只放完整的 unixnu_minimal.apfs.zst。
回到上一级双击「启动TB710FU工具箱.cmd」，安装页的「根镜像」留空，点「只读预检」。
只更新菜单、内核或保留原 Data 迁移时无须放置。
"""


def record(z, name, data, compression=zipfile.ZIP_DEFLATED):
    entry = zipfile.ZipInfo(name,date_time=(2027,1,2,0,0,0))
    entry.create_system = 0
    entry.external_attr = 32
    z.writestr(entry,data,compress_type=compression,compresslevel=6 if compression else None)


def android_lz4():
    """Include the matching CPython wheel and license, without importing host site-packages."""
    require(LZ4_WHEEL.is_file(), '请按 README 下载 Windows x64 的 lz4 4.4.5 wheel 到 .work/wheels')
    data = LZ4_WHEEL.read_bytes()
    require(sha256(data).hexdigest()==LZ4_SHA, 'LZ4 组件与核对过的版本不符')
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = {p:z.read(p) for p in z.namelist() if p.startswith('lz4/') and p.endswith(('.py','.pyd'))}
        files['lz4/LICENSE'] = z.read('lz4-4.4.5.dist-info/licenses/LICENSE')
        return files


def runtime():
    """Use only the selected CPython install, without user modules, pip, keys or machine settings."""
    require(sys.platform=='win32' and sys.version_info[:2]==(3,13) and struct.calcsize('P')==8,
            '免安装包需要 64 位 Windows CPython 3.13 和 Tcl/Tk 8.6')
    prefix = Path(sys.base_prefix)
    require((prefix/'tcl/tcl8.6/init.tcl').is_file() and (prefix/'tcl/tk8.6/tk.tcl').is_file(),
            '未找到随 Python 安装的 Tcl/Tk')
    items = {}
    for name in ('python.exe','python3.dll','python313.dll','vcruntime140.dll','vcruntime140_1.dll','LICENSE.txt'):
        items[name] = prefix/name
    for name in ('_bz2.pyd','_ctypes.pyd','_decimal.pyd','_elementtree.pyd','_hashlib.pyd','_lzma.pyd','_queue.pyd',
                 '_socket.pyd','_ssl.pyd','_tkinter.pyd','_uuid.pyd','_wmi.pyd','_overlapped.pyd','select.pyd',
                 'pyexpat.pyd','unicodedata.pyd','libcrypto-3.dll','libssl-3.dll','libffi-8.dll','zlib1.dll',
                 'tcl86t.dll','tk86t.dll'):
        items['DLLs/'+name] = prefix/'DLLs'/name
    for folder in ('tcl8','tcl8.6','tk8.6'):
        for path in sorted((prefix/'tcl'/folder).rglob('*')):
            parts = path.relative_to(prefix).parts
            if path.is_file() and not {'demos','tests','__pycache__'}.intersection(parts):
                items['/'.join(parts)] = path
    lib = io.BytesIO()
    with zipfile.ZipFile(lib,'w') as z:
        for path in sorted((prefix/'Lib').rglob('*.py')):
            rel = path.relative_to(prefix/'Lib')
            top = rel.parts[0].removesuffix('.py')
            if top not in sys.stdlib_module_names or top in (
                    'idlelib','ensurepip','venv','turtledemo','turtle','test','unittest','pydoc_data'):
                continue
            if set(rel.parts)&{'tests','test','site-packages','__pycache__'}:
                continue
            require(not path.is_symlink(), '标准库存在符号链接 '+str(rel))
            record(z,rel.as_posix(),path.read_bytes(),zipfile.ZIP_STORED)
    items['python313.zip'] = lib.getvalue()
    items.update(android_lz4())
    # Ignore PYTHONPATH and the registry. The only application directory is one level up.
    items['python313._pth'] = b'python313.zip\nDLLs\n.\n..\n'
    return {'runtime/'+k:v for k,v in items.items()}


def entries(with_charging=True, *, offline=False):
    result = {name:BASE/name for name in FILES}
    result[twrp.ARCHIVE.relative_to(BASE).as_posix()] = twrp.ARCHIVE
    for name in edl.verify_files():
        result['firmware/edl/'+name] = edl.DIRECTORY/name
    message = '离线版已经包含校验过的 27.3 根镜像，不需要手动选择。' if offline else '新装请把 7 个根镜像分卷直接放进 root_image，无需合并。详见「精简包使用说明.txt」。'
    result['先读我.txt'] = START.format(root=message,version=firmware.TOOL_VERSION).encode('utf-8-sig')
    if not offline:
        result['root_image/放置根镜像.txt'] = HINT.encode('utf-8-sig')
    result[tablet.ASSET.relative_to(BASE).as_posix()] = tablet.ASSET
    for name, blob in template().items():
        require(sha256(blob).hexdigest()==PIN[name], '模板文件不符 '+name)
        result['images/template/'+name] = blob
    for ram in (8,12):
        firmware.Firmware.load(ram)
        for name in ('profile.json','BootShim.bin','MENU.EFI','TBMEM.EFI','SILICIUM_UEFI.fd'):
            rel = f'firmware/macos-esp-{ram}gb/'+name
            result[rel] = BASE/rel
    if bootchain.signature_catalog():
        result[bootchain.CATALOG.relative_to(BASE).as_posix()] = bootchain.CATALOG
    firmware.load_kernel()
    for name in ('kernel.json','kernel.macho.lzma'):
        result['firmware/'+name] = firmware.PROFILE/name
    if with_charging:
        for name, pin in firmware.CHARGE_470.items():
            rel = 'firmware/charging/'+firmware.ZUXOS_470+'/'+Path(name).name.lower()
            require(digest(BASE/rel)==pin, '缺少已核对的 470 充电套件，或加 --without-charging')
            result[rel] = BASE/rel
    companion.verify()
    result[companion.FILE.relative_to(BASE).as_posix()] = companion.FILE
    result.update(runtime())
    return result


def check_payload(name, data):
    require(not set(Path(name).parts)&{'backups','private','.git','qa-local','root_image_backup'}
            and not name.lower().endswith(('.pem','.key','.pfx','.zst','.pyc','.pdb'))
            and (not name.lower().endswith('.img') or name.startswith('images/template/')),
            '不允许打包 '+name)
    for token in [b'-----BEGIN PRIVATE KEY-----',b'-----BEGIN RSA PRIVATE KEY-----',
                  *[v.encode() for v in os.environ.get('UX_FORBIDDEN_STRINGS','').split(',') if v.strip()]]:
        require(token not in data, '疑似敏感内容 '+name)
    if name.startswith('firmware/'):
        require(b'c:\\users\\' not in data.lower() and b'C\0:\0\\\0U\0s\0e\0r\0s\0\\\0' not in data,
                '固件含有个人构建路径，请在链接时设置 /PDBALTPATH:$(BASE_NAME).pdb')


def smoke(bundle, keep=None):
    extraction = keep.parent if keep else bundle.parent
    with zipfile.ZipFile(bundle) as z, tempfile.TemporaryDirectory(dir=extraction,prefix='中文 空格 ') as td:
        require(z.testzip() is None and len(set(n.lower() for n in z.namelist()))==len(z.namelist()),
                '压缩包回读或路径唯一性检查失败')
        z.extractall(td)
        base = Path(td)/LABEL
        manifest = json.loads((base/'manifest.json').read_bytes())
        require(len(manifest['files'])+1 == len(z.infolist()),'压缩包清单条数不一致')
        paths = dict(os.environ)
        paths.update(PATH=str(Path(os.environ['SystemRoot'])/'System32'),PYTHONPATH='Z:/not-installed',
                     TCL_LIBRARY=str(base/'runtime/tcl/tcl8.6'),TK_LIBRARY=str(base/'runtime/tcl/tk8.6'))
        def probe(args, word):
            proc = subprocess.run(args,cwd=base,capture_output=True,text=True,encoding='utf-8',errors='replace',
                                  env=paths,timeout=600,creationflags=subprocess.CREATE_NO_WINDOW)
            require(not proc.returncode and word in proc.stdout,proc.stdout[-300:]+proc.stderr[-1200:])
        probe(['cmd.exe','/d','/c',CMD,'-h'],'tb710fu_tool.py')
        probe(['cmd.exe','/d','/c',CMD,'assets'],'12 GiB')
        probe(['cmd.exe','/d','/c',CMD,'verify-package'],'校验通过')
        # Smoke-test the hidden window with no connected hardware and no ADB calls.
        smoke_test = (BASE/'tests/gui_smoke.py').read_text(encoding='utf8')
        probe([str(base/'runtime/python.exe'),'-B','-X','utf8','-c',smoke_test],'UI OK')
        probe([str(base/'tools/openssl/openssl.exe'),'version'],'OpenSSL')
        # Exercise the actual packaged gate without starting adb, switching modes or using any attached tablet.
        gate_test = (BASE/'tests/portable_gate.py').read_text(encoding='utf8')
        probe([str(base/'runtime/python.exe'),'-B','-X','utf8','-c',gate_test],'FDT GATE OK')
        synthetic = ("from enrollment import envelope,prepare_pages,open_pages; "
                     "from personalize import ADT,template; from layout import metadata; "
                     "doc=envelope(template()[ADT],'qa_user','portable-synthetic','001247'); "
                     "meta,enc=prepare_pages(metadata(1<<20,'00'*32),{4891:doc}); "
                     "assert open_pages(meta,enc)[4891]==doc; print('PASS')")
        probe([str(base/'runtime/python.exe'),'-B','-X','utf8','-c',synthetic],'PASS')
        if keep:
            require(not keep.exists(),'解压目录已存在')
            base.rename(keep)


def source_commit():
    # A git-less checkout or local modifications cannot be attributed to a clean revision.
    try:
        def git(*args):
            return subprocess.check_output(['git','-C',str(BASE),*args],stderr=subprocess.DEVNULL,timeout=15)
        if Path(os.fsdecode(git('rev-parse','--show-toplevel').strip())).resolve()!=BASE:
            return None
        if git('status','--porcelain','--untracked-files=normal').strip():
            return None
        return git('rev-parse','HEAD').strip().decode('ascii')
    except (OSError,subprocess.SubprocessError):
        return None


def add_root(z, manifest):
    source = BASE/ROOT_FILE
    require(source.is_file() and not source.is_symlink(),'请先生成 root_image/unixnu_minimal.apfs.zst')
    Root(source,64).verify()
    before = source.stat()
    entry = zipfile.ZipInfo(LABEL+'/'+ROOT_FILE,date_time=(2027,1,2,0,0,0))
    entry.compress_type = zipfile.ZIP_STORED
    entry.create_system, entry.external_attr = 0, 32
    checksum, size = sha256(), 0
    with source.open('rb') as src,z.open(entry,'w',force_zip64=True) as target:
        while block := src.read(4*MIB):
            checksum.update(block)
            size += len(block)
            target.write(block)
    after = source.stat()
    require(before.st_mtime_ns==after.st_mtime_ns and before.st_size==after.st_size==size,
            '打包过程中根镜像发生变化')
    manifest['files'][ROOT_FILE] = checksum.hexdigest()
    manifest['root'] = dict(packed=size,bytes=ROOT_BYTES,sha256=ROOT_SHA)


def build(with_charging=True, *, offline=False, unpack=False, unpack_to=None):
    folder = BASE/'dist'
    folder.mkdir(exist_ok=True)
    title = LABEL+('-Offline' if offline else '')+('' if with_charging else '-NoADSP')
    out = folder/(title+'.zip')
    require(not (unpack and unpack_to is not None),'只能选择一个解压位置')
    keep = folder/title if unpack else None
    if unpack_to is not None:
        parent = Path(unpack_to).resolve()
        parent.mkdir(parents=True,exist_ok=True)
        keep = parent/title
    require(not keep or not keep.exists(), '解压目录已存在，请另存后再构建')
    objects = entries(with_charging,offline=offline)
    assets = release.inspect_assets()
    if not with_charging:
        assets.pop('charging',None)
    manifest = dict(tool=firmware.TOOL_VERSION,tool_commit=source_commit(),uefi=firmware.MAINLINE,menu_commit=firmware.MENU_COMMIT,
                    assets=assets,python=sys.version.split()[0],
                    adsp_470=with_charging,included_root=offline,files={})
    with tempfile.TemporaryDirectory(dir=folder) as td:
        tmp = Path(td)/out.name
        with zipfile.ZipFile(tmp,'w',allowZip64=True) as z:
            for name, src in sorted(objects.items()):
                if isinstance(src, Path):
                    require(src.is_file() and not src.is_symlink(),'无效的源文件 '+name)
                    data = src.read_bytes()
                else:
                    data = src
                check_payload(name,data)
                manifest['files'][name] = sha256(data).hexdigest()
                record(z, LABEL+'/'+name, data,zipfile.ZIP_STORED if name==twrp.ARCHIVE.relative_to(BASE).as_posix()
                       else zipfile.ZIP_DEFLATED)
            if offline:
                add_root(z,manifest)
            record(z,LABEL+'/manifest.json',(json.dumps(manifest,indent=2,ensure_ascii=False)+'\n').encode())
        smoke(tmp,keep)
        tmp.replace(out)
    value = digest(out)
    out.with_suffix('.zip.sha256').write_text(f'{value}  {out.name}\n',encoding='ascii')
    print(f'{len(manifest["files"])+1} files · {out.stat().st_size/MIB:.2f} MiB · SHA256 {value}\n{out}')


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--without-charging',action='store_true',help='不附带已核验的联想 470 充电固件')
    cli.add_argument('--offline',action='store_true',help='加入经完整校验的 27.3 根镜像')
    output = cli.add_mutually_exclusive_group()
    output.add_argument('--unpack',action='store_true',help='在 dist 保留通过测试的解压目录')
    output.add_argument('--unpack-to',type=Path,metavar='DIR',help='在指定目录下保留解压版，支持其他磁盘')
    args = cli.parse_args()
    build(not args.without_charging,offline=args.offline,unpack=args.unpack,unpack_to=args.unpack_to)
