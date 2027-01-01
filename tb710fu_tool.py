"""TB710FU UniXNU 27.3 一体化工具箱 (分区 / 分块安装 / 独立更新 UEFI & vendor_boot)."""
from datetime import datetime
from pathlib import Path
import argparse, ctypes as ct, getpass, hashlib, json, os, re, shutil, struct, subprocess, sys, tempfile, time

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from layout import BLOCK, GIB, digest, identity, metadata, plan, require
from personalize import ROOT_BYTES, generate, locate, putseed, readseed
from hardware_profile import (
    HardwareInfo,
    detect_hardware_from_blobs,
    format_mpidrs,
    parse_mpidrs_arg,
    patch_vendor_hardware,
)
if (BASE / 'partition_tool').is_dir() and str(BASE / 'partition_tool') not in sys.path:
    sys.path.append(str(BASE / 'partition_tool'))
import gpt as gpt_mod

DISK = '/dev/block/sda'
USER_DEV = DISK + '14'
MAC_DEV = DISK + '15'
TARGET = '/dev/block/by-name/unixnu'
ROOT_SHA = '35b1c581c7074c626b4b3750af93901a988425e42671f1aaeafd7fd6e13de199'
ROOT_MIB = ROOT_BYTES // (1 << 20)  # 16788 MiB
DEFAULT_CHUNK_MIB = 256
VERSION = '27.3-bf0838d-AllInOne'


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def adb_exe() -> str:
    for rel in ('bin/windows/adb.exe', 'bin/adb.exe'):
        p = BASE / rel
        if p.is_file():
            return str(p)
    return 'adb'


def run_cmd(*args, timeout=120) -> str:
    p = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    out = (p.stdout + p.stderr).decode(errors='replace').strip()
    require(p.returncode == 0, out[-1000:] or '命令执行失败')
    return out


def confirm(prompt: str, expected: str):
    ans = input(f'{prompt}\n请输入 {expected} 确认 > ').strip()
    require(ans == expected, '已取消操作')


class Device:
    def __init__(self, expected_serial: str | None = None):
        tool = adb_exe()
        rows = [s.split() for s in run_cmd(tool, 'devices').splitlines()[1:] if s.strip()]
        ready = [r for r in rows if len(r) >= 2 and r[1] in ('recovery', 'device')]
        require(len(ready) == 1, '请仅连接一台处于 A 槽 TWRP 的 TB710FU 平板（当前检测到 %d 台）' % len(ready))
        self.serial = ready[0][0]
        if expected_serial:
            require(self.serial == expected_serial, f'设备序列号变化：{expected_serial} -> {self.serial}')
        self.adb = [tool, '-s', self.serial]
        self.verify()
        size = int(self.sh('blockdev --getsize64 ' + DISK))
        require(size % BLOCK == 0 and 68 < size // BLOCK <= 0xffffffff, '磁盘容量异常')
        self.total = size // BLOCK

    def verify(self):
        model = (self.sh('getprop ro.product.model') + ' ' + self.sh('getprop ro.product.device')).upper()
        require('TB710FU' in model, f'设备型号不匹配：{model.strip()}')
        require(self.sh('id -u') == '0', '需要 root 权限的 TWRP')
        slot = self.sh('bootctl get-current-slot')
        require(slot == '0' or self.sh('getprop ro.boot.slot_suffix') == '_a', '请先切换到 A 槽 TWRP')
        require(self.sh('cat /sys/block/sda/queue/logical_block_size') == '4096', '要求 4096 字节逻辑扇区')

    def sh(self, cmd: str, timeout=60) -> str:
        return run_cmd(*self.adb, 'shell', '-T', cmd, timeout=timeout)

    def push(self, local: Path, remote: str, timeout=600):
        run_cmd(*self.adb, 'push', str(local), remote, timeout=timeout)

    def read(self, pos: int, count: int, path: str = DISK) -> bytes:
        data = subprocess.check_output(
            [*self.adb, 'exec-out', f'dd if={path} bs=4096 skip={pos} count={count} 2>/dev/null'],
            timeout=300,
        )
        require(len(data) == count * BLOCK, f'设备读取不完整 ({len(data)} != {count * BLOCK})')
        return data

    def snapshot(self) -> gpt_mod.GPT:
        return gpt_mod.GPT(self.total, self.read(0, 34, DISK), self.read(self.total - 34, 34, DISK))

    def resolve_part(self, name: str, expected_size: int | None = None) -> tuple[str, int]:
        path = '/dev/block/by-name/' + name
        real = self.sh('readlink -f ' + path)
        require(real.startswith('/dev/block/'), f'找不到分区 {name}')
        block = Path(real).name
        sys_dir = '/sys/class/block/' + block
        uevent = self.sh('cat ' + sys_dir + '/uevent').splitlines()
        require('PARTNAME=' + name in uevent, f'{name} 映射异常 ({real})')
        holders = self.sh('ls -A ' + sys_dir + '/holders').strip()
        require(not holders, f'分区 {name} ({block}) 正被占用，请先卸载')
        size = int(self.sh('blockdev --getsize64 ' + path))
        if expected_size is not None:
            require(size == expected_size, f'分区 {name} 容量异常 ({size} != {expected_size})')
        return path, size

    def mapping(self, entry, name: str):
        block = 'sda' + str(entry.number)
        sys_dir = '/sys/class/block/' + block
        require(
            self.sh('readlink -f /dev/block/by-name/' + name) == '/dev/block/' + block
            and 'PARTNAME=' + name in self.sh('cat ' + sys_dir + '/uevent').splitlines()
            and int(self.sh('cat ' + sys_dir + '/start')) == entry.first * 8
            and int(self.sh('cat ' + sys_dir + '/size')) == entry.blocks * 8,
            name + ' 内核映射与 GPT 不符，请重新进入 A 槽 TWRP',
        )

    def idle(self, block: str):
        sys_dir = '/sys/class/block/' + block
        nodes = [block]
        holders = self.sh('ls -A ' + sys_dir + '/holders').split()
        for h in holders:
            require(
                block == 'sda14'
                and len(holders) == 1
                and re.fullmatch(r'dm-\d+', h)
                and self.sh('cat /sys/class/block/' + h + '/dm/name') == 'userdata'
                and not self.sh('ls -A /sys/class/block/' + h + '/holders'),
                f'分区 {block} 有活动映射，请先在 TWRP 卸载 Data 后重试',
            )
            nodes.append(h)
        mounts = {s.split()[2] for s in self.sh('cat /proc/self/mountinfo').splitlines() if len(s.split()) > 2}
        for n in nodes:
            require(
                self.sh('cat /sys/class/block/' + n + '/dev') not in mounts,
                '分区已挂载。请在 TWRP 取消挂载 Data、关闭 MTP 后重试',
            )

    def format_support(self):
        require(self.sh('command -v twrp'), 'TWRP 缺少 twrp 命令行工具')
        fstab = self.sh('cat /etc/recovery.fstab')
        rows = [s.split('#')[0].split() for s in fstab.splitlines() if '/data' in s.split('#')[0].split()]
        require(
            len(rows) == 1
            and 'f2fs' in rows[0][:3]
            and any(
                p in rows[0][:3] and self.sh('readlink -f ' + p) == USER_DEV
                for p in ('/dev/block/by-name/userdata', '/dev/block/bootdevice/by-name/userdata', USER_DEV)
            ),
            '无法确认 TWRP 的 /data 为 sda14 F2FS，不允许自动重建',
        )

    def safe_to_rebuild(self):
        self.format_support()
        self.idle('sda14')
        mounts = self.sh('cat /proc/self/mountinfo').splitlines()
        require(
            not any(len(s.split()) > 4 and s.split()[4] in ('/data', '/sdcard', '/data/media') for s in mounts),
            '请先在 TWRP 卸载 Data 和内部存储。',
        )

    def mktemp_dir(self) -> str:
        require(' /tmp tmpfs ' in self.sh('cat /proc/mounts'), 'TWRP /tmp 不是 tmpfs 内存目录')
        tmp = self.sh('mktemp -d /tmp/ux.XXXXXXXX')
        require(re.fullmatch(r'/tmp/ux\.[A-Za-z0-9]{8}', tmp), '临时目录创建异常')
        return tmp

    def tmp_free_mib(self) -> int:
        out = self.sh('df -k /tmp').splitlines()
        for line in reversed(out):
            parts = line.split()
            if len(parts) >= 4 and parts[3].isdigit():
                return int(parts[3]) // 1024
        return 512

    def write_blocks(self, remote: str, path: str, seek_4k: int, expected: bytes, timeout=240):
        self.sh(f'dd if={remote} of={path} bs=4096 seek={seek_4k} conv=notrunc,fsync', timeout=timeout)
        require(self.read(seek_4k, len(expected) // BLOCK, path) == expected, f'写入回读校验失败：{path}')

    def detect_hardware(self) -> HardwareInfo:
        fdt = subprocess.check_output(
            [*self.adb, 'exec-out', 'cat /sys/firmware/fdt'],
            timeout=30,
        )
        require(len(fdt) >= 40, '读取设备 /sys/firmware/fdt 失败')
        try:
            meminfo = self.sh('cat /proc/meminfo', timeout=15)
        except (ValueError, subprocess.SubprocessError):
            meminfo = None
        return detect_hardware_from_blobs(fdt, meminfo)


def report_hardware(hw: HardwareInfo | None):
    if hw is None:
        print('硬件探测：未能读取 /sys/firmware/fdt（将在需要时提示或使用默认配置）')
        return
    print(f'内存探测：{hw.ram_detail}')
    print(f'核心探测：启用 6 核 [{format_mpidrs(hw.mpidrs)}] | 屏蔽 2 核 [{format_mpidrs(hw.disabled_mpidrs)}]')


def choose_ram_profile(hw: HardwareInfo | None, cli_ram: int | None = None, interactive: bool = True) -> int:
    detected = hw.ram_gib if hw else None
    if cli_ram is not None:
        require(cli_ram in (8, 12), f'仅支持 8 或 12 GiB 内存版本（当前指定 {cli_ram}）')
        if detected is not None and cli_ram != detected:
            print(f'警告：指定了 {cli_ram} GiB 版本，但设备实测为 {detected} GiB！刷错内存版本可能导致无法开机或崩溃。')
            if interactive:
                confirm(f'确认强制使用 {cli_ram} GiB 配置？', f'FORCE {cli_ram}G')
        return cli_ram
    if not interactive:
        return detected or 8
    default_ram = detected or 8
    hint = f'检测到 {detected} GiB，直接回车默认 {detected}G' if detected else '未检测到内存容量，默认 8G'
    ans = input(f'请选择刷入内存版本 [8 / 12]（{hint}）> ').strip().lower().rstrip('gb')
    ram_gib = default_ram if not ans else int(ans) if ans in ('8', '12') else -1
    require(ram_gib in (8, 12), '无效的内存版本，请输入 8 或 12')
    if detected is not None and ram_gib != detected:
        print(f'警告：你选择了 {ram_gib} GiB，但当前平板实测为 {detected} GiB！')
        confirm(f'确认强制使用 {ram_gib} GiB 配置？', f'FORCE {ram_gib}G')
    return ram_gib


def resolve_boot_image(ram_gib: int, custom_boot: str | None = None, interactive: bool = True) -> Path:
    if custom_boot:
        p = Path(custom_boot).expanduser().resolve()
        require(p.is_file(), f'找不到 boot 镜像：{p}')
        return p
    specific = BASE / f'uefi-build/boot-{ram_gib}g.img'
    if specific.is_file():
        return specific
    if ram_gib == 8:
        fallback = BASE / 'uefi-build/boot.img'
        require(fallback.is_file(), f'找不到 8 GiB UEFI 镜像：{fallback}')
        return fallback
    require(interactive, f'未找到 12 GiB 专用 UEFI 镜像：{specific}（请通过 --boot 指定或将其放入 uefi-build/boot-12g.img）')
    print(f'\n未在 {specific} 找到 12 GiB 专用 UEFI (TB710FU_RAM_GIB=12)。')
    print('12 GiB 机型必须配合 12 GiB UEFI 才能启用 10.76 GiB 内存映射。')
    manual = input('请将 12 GiB boot.img 放入 uefi-build/boot-12g.img，或直接把文件拖入此窗口后回车 > ').strip().strip('"')
    p = Path(manual).expanduser().resolve()
    require(manual and p.is_file(), f'找不到 12 GiB UEFI 镜像：{manual}')
    return p


def resolve_target_mpidrs(hw: HardwareInfo | None, mpidrs_override: tuple[int, ...] | None = None, skip_cpu_patch: bool = False) -> tuple[int, ...] | None:
    if skip_cpu_patch:
        return None
    if mpidrs_override is not None:
        return mpidrs_override
    return hw.mpidrs if hw else None


# ------------------------- Root Image Discovery & Chunked Flasher -------------------------

def find_root_image(cli_path: str | None = None) -> Path:
    if cli_path:
        p = Path(cli_path).expanduser().resolve()
        require(p.is_file(), f'指定的根镜像不存在：{p}')
        return p
    candidates: list[Path] = []
    for folder in (BASE / 'root_image', BASE / 'images'):
        if folder.is_dir():
            for pat in ('unixnu_minimal.apfs.zst', '*.apfs.zst', '*.zst', 'unixnu*.img'):
                for p in sorted(folder.glob(pat)):
                    if p.is_file() and p not in candidates:
                        candidates.append(p)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        print('检测到多个根镜像候选文件：')
        for idx, p in enumerate(candidates, 1):
            print(f'  {idx}. {p} ({p.stat().st_size / GIB:.2f} GiB)')
        choice = input('请选择编号（默认 1）> ').strip() or '1'
        require(choice.isdigit() and 1 <= int(choice) <= len(candidates), '无效选择')
        return candidates[int(choice) - 1]
    print(f'\n未在 {BASE / "root_image"} 目录找到根镜像（如 unixnu_minimal.apfs.zst）。')
    manual = input('请将根镜像放入 root_image 文件夹，或直接把文件拖入此窗口后回车 > ').strip().strip('"')
    p = Path(manual).expanduser().resolve()
    require(manual and p.is_file(), f'找不到根镜像文件：{manual}')
    return p


def iter_root_chunks(path: Path, chunk_bytes: int):
    """Yield (offset_bytes, chunk_bytes_data) from either .zst or raw .img, verifying exact ROOT_BYTES."""
    is_zst = path.suffix.lower() == '.zst'
    if not is_zst:
        size = path.stat().st_size
        require(size == ROOT_BYTES, f'未压缩根镜像长度错误 ({size} != {ROOT_BYTES})')
        off = 0
        with path.open('rb') as f:
            while off < ROOT_BYTES:
                data = f.read(min(chunk_bytes, ROOT_BYTES - off))
                require(data, '根镜像读取提前结束')
                yield off, data
                off += len(data)
        return

    class Buf(ct.Structure):
        _fields_ = [('ptr', ct.c_void_p), ('size', ct.c_size_t), ('pos', ct.c_size_t)]

    z = ct.CDLL(str(BASE / 'tools/libzstd.dll'))
    z.ZSTD_createDStream.restype = ct.c_void_p
    ctx = ct.c_void_p(z.ZSTD_createDStream())
    require(ctx.value, '无法初始化 libzstd.dll')
    out = ct.create_string_buffer(4 << 20)
    buf = bytearray()
    total = 0
    emitted = 0
    result = 1
    try:
        require(z.ZSTD_initDStream(ctx) > 0, 'zstd 初始化失败')
        with path.open('rb') as stream:
            while block := stream.read(2 << 20):
                src = Buf(ct.cast(ct.c_char_p(block), ct.c_void_p), len(block), 0)
                while src.pos < src.size:
                    dest = Buf(ct.addressof(out), len(out), 0)
                    prev = src.pos
                    result = z.ZSTD_decompressStream(ctx, ct.byref(dest), ct.byref(src))
                    total += dest.pos
                    require(result >= 0 and total <= ROOT_BYTES and (src.pos > prev or dest.pos), 'zstd 根镜像数据异常')
                    if dest.pos:
                        buf.extend(out[:dest.pos])
                        while len(buf) >= chunk_bytes:
                            piece = bytes(buf[:chunk_bytes])
                            del buf[:chunk_bytes]
                            yield emitted, piece
                            emitted += len(piece)
        require(total == ROOT_BYTES and result == 0, f'根镜像解压长度错误 ({total} != {ROOT_BYTES})')
        if buf:
            piece = bytes(buf)
            yield emitted, piece
            emitted += len(piece)
        require(emitted == ROOT_BYTES, '根镜像分块总长度异常')
    finally:
        z.ZSTD_freeDStream(ctx)


def root_hash(d: Device) -> str:
    return d.sh(f'set -o pipefail; dd if={TARGET} bs=1048576 count={ROOT_MIB} status=none | sha256sum', 3600).split()[0]


def chunk_hash_on_device(d: Device, offset_mib: int, count_mib: int) -> str:
    return d.sh(
        f'set -o pipefail; dd if={TARGET} bs=1048576 skip={offset_mib} count={count_mib} status=none | sha256sum',
        300,
    ).split()[0]


def wait_reconnect(serial: str, attempts: int = 30) -> Device:
    last_err = ''
    for i in range(attempts):
        print(f'\r等待设备 {serial} 重连 A 槽 TWRP ({i + 1}/{attempts})...', end='', flush=True)
        time.sleep(2)
        try:
            d = Device(expected_serial=serial)
            print()
            return d
        except (ValueError, subprocess.SubprocessError) as exc:
            last_err = str(exc)
    print()
    raise ValueError(f'设备重连超时：{last_err}')


def flash_root_chunked(
    d: Device,
    root_path: Path,
    tmp_local: Path,
    chunk_mib: int = DEFAULT_CHUNK_MIB,
    resume_skip: bool = False,
    verify_full: bool = True,
) -> Device:
    """Decompress and flash root image in resumable MiB chunks via adb push + dd + fsync."""
    free_mib = d.tmp_free_mib()
    if free_mib < chunk_mib + 128:
        chunk_mib = max(64, min(chunk_mib, (free_mib - 64) // 64 * 64 or 64))
    chunk_bytes = chunk_mib << 20
    total_chunks = (ROOT_MIB + chunk_mib - 1) // chunk_mib
    print(f'开始分块刷入根镜像：{root_path.name}（每块 {chunk_mib} MiB，共 {total_chunks} 块，/tmp 可用 {free_mib} MiB）')
    if resume_skip:
        print('断点续刷模式：已校验一致的分块将自动跳过。')

    remote_chunk = '/tmp/ux_root_chunk.bin'
    local_chunk = tmp_local / 'chunk.bin'
    full_hasher = hashlib.sha256()
    still_skipping = resume_skip
    t0 = time.monotonic()

    for idx, (off_bytes, data) in enumerate(iter_root_chunks(root_path, chunk_bytes), 1):
        full_hasher.update(data)
        off_mib = off_bytes >> 20
        cnt_mib = len(data) >> 20
        c_sha = sha_bytes(data)
        pct = (off_bytes + len(data)) / ROOT_BYTES

        if still_skipping:
            try:
                if chunk_hash_on_device(d, off_mib, cnt_mib) == c_sha:
                    print(f'\r[{idx:02d}/{total_chunks}] {pct:5.1%}  跳过已匹配块 ({off_mib}+{cnt_mib} MiB)   ', end='', flush=True)
                    continue
            except (ValueError, subprocess.SubprocessError):
                pass
            still_skipping = False

        local_chunk.write_bytes(data)
        for attempt in range(1, 6):
            try:
                d.sh('rm -f ' + remote_chunk)
                d.push(local_chunk, remote_chunk, timeout=300)
                dev_sha = d.sh('sha256sum ' + remote_chunk, timeout=180).split()[0]
                require(dev_sha == c_sha, f'分块 {idx} 传输 SHA256 不一致')
                d.sh(
                    f'dd if={remote_chunk} of={TARGET} bs=1048576 seek={off_mib} conv=notrunc,fsync',
                    timeout=300,
                )
                d.sh('rm -f ' + remote_chunk)
                elapsed = max(1.0, time.monotonic() - t0)
                speed = ((off_bytes + len(data)) / (1 << 20)) / elapsed
                print(
                    f'\r[{idx:02d}/{total_chunks}] {pct:5.1%}  已写入 ({off_mib + cnt_mib}/{ROOT_MIB} MiB, {speed:.1f} MiB/s)   ',
                    end='',
                    flush=True,
                )
                break
            except (ValueError, subprocess.SubprocessError) as exc:
                print(f'\n分块 {idx}/{total_chunks} 第 {attempt}/5 次失败：{exc}')
                if attempt == 5:
                    raise ValueError(f'分块 {idx} 连续 5 次失败，已停止。重新运行工具可从当前进度断点续刷。')
                d = wait_reconnect(d.serial)
    print()
    actual_src = full_hasher.hexdigest()
    require(actual_src == ROOT_SHA, f'本地根镜像 SHA256 不符（实际 {actual_src}，期望 {ROOT_SHA}）')
    if verify_full:
        print('正在执行根镜像全文回读校验（约 1-2 分钟）...', flush=True)
        require(root_hash(d) == ROOT_SHA, '根镜像全文回读校验失败')
        print('根镜像全文回读通过！')
    return d


# ------------------------- Partitioning (Integrated) -------------------------

def report_gpt(g: gpt_mod.GPT):
    print(f'UFS sda {g.total / gpt_mod.G:.2f} GiB | userdata {g.user.blocks / gpt_mod.G:.2f} GiB')
    if g.mac:
        pages, _ = gpt_mod.capacity(g.mac.blocks)
        print(f'已有 unixnu (sda{g.mac.number})：{g.mac.blocks / gpt_mod.G:.3f} GiB，预计 Data {pages / gpt_mod.G:.3f} GiB')
        print(f'保留 Android 可调整至 {g.free} GiB，清空重建两边可分至 {g.maximum} GiB')
    else:
        print(f'尚未创建 unixnu。尾部空闲可用 {g.free} GiB，清空重建上限 {g.maximum} GiB（Android 至少保留 {gpt_mod.KEEP} GiB）')


def f2fs_uuid(d: Device, g: gpt_mod.GPT):
    data = d.read(0, 2, USER_DEV)
    sb = data[1024:1024 + 124]
    if sb != data[5120:5120 + 124] or struct.unpack_from('<I', sb)[0] != 0xF2F52010:
        return None
    size = struct.unpack_from('<Q', sb, 36)[0]
    if struct.unpack_from('<I', sb, 16)[0] != 12 or not g.user.blocks - gpt_mod.G < size <= g.user.blocks:
        return None
    return sb[108:124] if any(sb[108:124]) else None


def save_state(folder: Path, record: dict):
    tmp = folder / 'state.tmp'
    with tmp.open('w', encoding='utf8') as f:
        json.dump(record, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(folder / 'state.json')


def pending_partition_job(serial: str) -> Path | None:
    jobs = sorted((BASE / 'backups' / serial).glob('*/state.json'))
    for f in reversed(jobs):
        try:
            if json.loads(f.read_text(encoding='utf8')).get('phase') in ('writing', 'remap', 'formatting', 'init'):
                return f.parent
        except Exception:
            continue
    return None


def resume_partition(d: Device, g: gpt_mod.GPT, folder: Path) -> tuple[Device, gpt_mod.GPT]:
    r = json.loads((folder / 'state.json').read_text(encoding='utf8'))
    require(r['phase'] in ('writing', 'remap', 'formatting', 'init'), '该分区任务已完成或无效')
    require(r['serial'] == d.serial and r['total'] == g.total and g.mac and g.mac.number == 15, '备份与设备不匹配')

    def load_pair(prefix):
        blobs = []
        for side in ('front', 'back'):
            name = f'{prefix}-{side}.bin'
            data = (folder / name).read_bytes()
            require(sha_bytes(data) == r['hashes'][name], f'备份损坏：{name}')
            blobs.append(data)
        return gpt_mod.GPT(d.total, *blobs)

    after = load_pair('after')
    require(after.writes() == g.writes(), '当前 GPT 与待完成任务不一致')
    d.mapping(g.user, 'userdata')
    d.mapping(g.mac, 'unixnu')
    d.idle('sda15')

    if r['rebuild'] and r['phase'] != 'init':
        d.format_support()
        if r['phase'] == 'formatting':
            uid = f2fs_uuid(d, g)
            require(uid and uid.hex() != r['old_uuid'], '未验证到新 F2FS，请勿启动 Android，在 TWRP 确认 Format Data 后重试')
        else:
            confirm('已确认新分区边界，将调用 TWRP 格式化 Android Data（清空 userdata）。', 'FORMAT ' + d.serial)
            d.verify()
            d.mapping(g.user, 'userdata')
            r['old_uuid'] = (f2fs_uuid(d, g) or b'').hex()
            r['phase'] = 'formatting'
            save_state(folder, r)
            print(d.sh('twrp format data', 600)[-400:])
            uid = f2fs_uuid(d, g)
            require(uid and uid.hex() != r['old_uuid'], '未验证到新 F2FS，请保留 TWRP 并检查 Format Data 结果')
        print('新的 Android F2FS 超级块与容量核对通过。')

    r['phase'] = 'init'
    save_state(folder, r)
    off = gpt_mod.capacity(g.mac.blocks)[1]
    sectors = [0, off]
    needed = [(pos, bytes(BLOCK)) for pos in sectors if any(d.read(pos, 1, MAC_DEV))]
    if needed:
        tmp = d.mktemp_dir()
        zero_file = folder / 'zero-4k.bin'
        zero_file.write_bytes(bytes(BLOCK))
        remote_z = tmp + '/zero'
        d.push(zero_file, remote_z)
        require(d.sh('sha256sum ' + remote_z).split()[0] == sha_bytes(bytes(BLOCK)), '零块传输校验失败')
        for pos, blob in needed:
            d.write_blocks(remote_z, MAC_DEV, pos, blob)
    require(all(not any(d.read(pos, 1, MAC_DEV)) for pos in sectors), 'unixnu 首块/元数据头清零验证失败')
    r['phase'] = 'done'
    save_state(folder, r)
    print('分区准备与初始化完成！')
    return d, d.snapshot()


def run_partition(d: Device, g: gpt_mod.GPT, gib: int | None = None, mode: str | None = None) -> tuple[Device, gpt_mod.GPT]:
    report_gpt(g)
    if g.mac:
        menu = '1 仅重分 macOS（保留 Android，缩小后多余空间留空）\n2 重新分配两边（清空 Android 与 macOS，剩余归 Android）\n其他退出 > '
    else:
        menu = '1 保留 Android 数据，仅使用末尾未分配空间\n2 清空重建 Android userdata 并划出 unixnu（危险）\n其他退出 > '
    mode = mode or {'1': 'free', '2': 'rebuild'}.get(input(menu).strip())
    require(mode in ('free', 'rebuild'), '已取消分区')
    rebuild = mode == 'rebuild'
    lo = max(gpt_mod.MIN, g.free + 1) if rebuild and not g.mac else gpt_mod.MIN
    hi = g.maximum if rebuild else g.free
    require(hi >= lo, '可用空间不足，未改动任何分区')
    if gib is None:
        gib = int(input(f'请输入 unixnu 总容量 ({lo}–{hi} 整 GiB，建议 ≥ 32) > ').strip())
    new = (g.resize if g.mac else g.create)(gib, rebuild)
    print(f'规划：userdata {g.user.blocks / gpt_mod.G:.3f} → {new.user.blocks / gpt_mod.G:.3f} GiB')
    print(f'      unixnu {gib} GiB，预计 Data {gpt_mod.capacity(new.mac.blocks)[0] / gpt_mod.G:.3f} GiB')
    d.mapping(g.user, 'userdata')
    if g.mac:
        d.mapping(g.mac, 'unixnu')
        d.idle('sda15')
    require(
        not d.sh('ls -A /sys/class/block/sda/holders')
        and d.sh('blockdev --getro ' + DISK) == '0'
        and (g.mac or d.sh('test ! -e /sys/class/block/sda15 && echo ok') == 'ok'),
        '磁盘被占用、只读或存在未清理的 sda15 映射',
    )
    if rebuild:
        d.safe_to_rebuild()
    if g.mac or rebuild:
        loss = 'macOS 和 Android 全部用户数据' if rebuild and g.mac else ('macOS 全部数据' if g.mac else 'Android 全部用户数据')
        confirm(f'此操作将丢失 {loss}，请确认已完成备份。', 'BACKUP DONE')

    folder = BASE / 'backups' / d.serial / datetime.now().strftime('part-%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True)
    r = dict(serial=d.serial, total=g.total, rebuild=rebuild, repartition=bool(g.mac), phase='planned', hashes={})
    for label, pair in [('before', g.raw), ('after', new.raw)]:
        for side, data in zip(('front', 'back'), pair):
            name = f'{label}-{side}.bin'
            (folder / name).write_bytes(data)
            r['hashes'][name] = sha_bytes(data)
    save_state(folder, r)
    print('GPT 备份已保存：', folder)

    action = ('ERASE BOTH ' if rebuild else 'ERASE MACOS ') if g.mac else ('ERASE USERDATA ' if rebuild else 'CREATE ')
    confirm('即将写入主备 GPT，请保持供电与 USB 连接，完成前请勿启动系统。', f'{action}{d.serial} {gib}')

    tmp = d.mktemp_dir()
    staged = []
    for j, (pos, blob) in enumerate(new.writes()):
        lf = folder / f'stage-{pos}.bin'
        lf.write_bytes(blob)
        rf = f'{tmp}/{j}'
        d.push(lf, rf)
        require(d.sh('sha256sum ' + rf).split()[0] == sha_bytes(blob), 'GPT 数据传输校验失败')
        staged.append((pos, blob, rf))

    require(d.snapshot().raw == g.raw, '确认期间磁盘 GPT 发生变化')
    r['phase'] = 'writing'
    save_state(folder, r)
    for pos, blob, rf in staged:
        d.write_blocks(rf, DISK, pos, blob)
    require(d.snapshot().raw == new.raw, '写入后主备 GPT 回读不一致，请保持 TWRP 勿重启！')
    r['phase'] = 'remap'
    save_state(folder, r)
    print('主备 GPT 写入并回读通过！正在重启至 Recovery 使新分区映射生效（请勿关闭窗口）...')
    run_cmd(*d.adb, 'reboot', 'recovery')

    last_err = ''
    for i in range(60):
        print(f'\r等待设备回到 A 槽 TWRP ({i + 1}/60)...', end='', flush=True)
        time.sleep(3)
        try:
            nd = Device(expected_serial=d.serial)
            ng = nd.snapshot()
            nd.mapping(new.mac, 'unixnu')
            nd.mapping(new.user, 'userdata')
            print()
            return resume_partition(nd, ng, folder)
        except (ValueError, subprocess.SubprocessError) as exc:
            last_err = str(exc)
    print(f'\n等待超时（{last_err}）。请回到 A 槽 TWRP 后重新打开本工具继续。')
    raise SystemExit(1)


# ------------------------- AVB & Standalone Updates -------------------------

def make_vbmeta(folder: Path, boot_img: Path, vendor_img: Path) -> bytes:
    env = dict(os.environ, OPENSSL_CONF='NUL')
    exe = BASE / 'tools/openssl/openssl.exe'
    avbtool = BASE / 'tools/avbtool.py'
    key = folder / 'temp.pem'
    out = folder / 'vbmeta.img'

    def call(*args):
        subprocess.run(args, cwd=folder, env=env, check=True, stdin=subprocess.DEVNULL, capture_output=True)

    def has_avb(img: Path) -> bool:
        p = subprocess.run([sys.executable, '-B', str(avbtool), 'info_image', '--image', str(img)],
                           cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True)
        return p.returncode == 0

    key = BASE / 'tools/testkey_rsa4096.pem'
    temp_key = None
    try:
        if not key.is_file():
            temp_key = folder / 'temp.pem'
            call(str(exe), 'genrsa', '-out', str(temp_key), '4096')
            key = temp_key
        cmd = [sys.executable, '-B', str(avbtool), 'make_vbmeta_image',
               '--output', str(out), '--algorithm', 'SHA256_RSA4096', '--flags', '2', '--key', str(key)]
        if has_avb(boot_img):
            cmd += ['--include_descriptors_from_image', str(boot_img)]
        if has_avb(vendor_img):
            cmd += ['--include_descriptors_from_image', str(vendor_img)]
        call(*cmd)
        return out.read_bytes().ljust(65536, b'\0')
    finally:
        if temp_key is not None:
            temp_key.unlink(missing_ok=True)


def extract_seed_from_vendor(vendor_bytes: bytes) -> bytes | None:
    """Locate and read DBRDISK1 scratch-data.img from an existing vendor_boot image."""
    idx = vendor_bytes.find(b'DBRDISK1')
    if idx < 0:
        return None
    magic, ver, blk, size, count = struct.unpack_from('<8sIIQQ', vendor_bytes, idx)
    if (magic, ver, blk) != (b'DBRDISK1', 1, BLOCK) or not (0 < count <= 65536):
        return None
    # Walk the FAT32 cluster chain starting at idx until EOC (>= 0x0ffffff8)
    b = 4096
    if vendor_bytes[b + 82:b + 87] != b'FAT32' or vendor_bytes[b + 11:b + 17] != bytes.fromhex('000202200002'):
        return None
    fat = b + 32 * 512
    fat_size = struct.unpack_from('<I', vendor_bytes, b + 36)[0] * 512
    data_start = fat + fat_size * 2
    if (idx - data_start) % 1024 != 0:
        return None
    n = (idx - data_start) // 1024 + 2
    chunks = []
    seen = set()
    while n < 0x0FFFFFF8:
        if not (2 <= n < fat_size // 4) or n in seen:
            return None
        seen.add(n)
        pos = data_start + (n - 2) * 1024
        chunks.append(vendor_bytes[pos:pos + 1024])
        n = struct.unpack_from('<I', vendor_bytes, fat + n * 4)[0] & 0x0FFFFFFF
    raw = b''.join(chunks)
    header_len = 32 + 16 * count
    if len(raw) < header_len:
        return None
    total_data = sum(struct.unpack_from('<QQ', raw, 32 + i * 16)[1] for i in range(count))
    total_len = header_len + total_data
    if len(raw) < total_len:
        return None
    blob = raw[:total_len]
    identity(blob)
    return blob


def build_upgraded_vendor(
    folder: Path,
    old_vendor: bytes,
    serial: str,
    *,
    mpidrs: tuple[int, ...] | None = None,
    ram_gib: int = 8,
) -> bytes:
    """Inject device serial + existing scratch-data.img + hardware profile into latest vendor.template and sign AVB footer."""
    manifest = json.loads((BASE / 'template.json').read_text(encoding='utf8'))
    v = bytearray((BASE / 'images/vendor.template').read_bytes())
    s_idx = manifest['serial']
    if len(serial) == 8 and serial.isascii() and serial.isalnum():
        v[s_idx:s_idx + 8] = serial.encode('ascii')
    else:
        # Preserve existing serial from old_vendor if device serial is non-standard
        old_ser = old_vendor[s_idx:s_idx + 8] if len(old_vendor) >= s_idx + 8 else bytes(8)
        v[s_idx:s_idx + 8] = old_ser

    old_seed = extract_seed_from_vendor(old_vendor)
    require(
        old_seed is not None and len(old_seed) == manifest['packed'],
        '当前设备的 vendor_boot_b 种子格式与新版模板不一致，无法自动继承 Data 种子（可选择刷入自定义 vendor_boot.img 或执行全新安装）',
    )
    ix = locate(v, manifest['start'], manifest['packed'])
    putseed(v, ix, old_seed)
    require(readseed(v, ix, manifest['packed']) == old_seed, '种子写入回读失败')
    patch_vendor_hardware(v, mpidrs=mpidrs, ram_gib=ram_gib)

    out_path = folder / 'vendor_boot.img'
    out_path.write_bytes(v)
    env = dict(os.environ, OPENSSL_CONF='NUL')
    exe = BASE / 'tools/openssl/openssl.exe'
    avbtool = BASE / 'tools/avbtool.py'
    key = BASE / 'tools/testkey_rsa4096.pem'
    temp_key = None
    try:
        if not key.is_file():
            temp_key = folder / 'vendor.pem'
            subprocess.run([str(exe), 'genrsa', '-out', str(temp_key), '4096'], cwd=folder, env=env, check=True, capture_output=True)
            key = temp_key
        subprocess.run(
            [sys.executable, '-B', str(avbtool), 'add_hash_footer', '--image', str(out_path),
             '--partition_name', 'vendor_boot', '--algorithm', 'SHA256_RSA4096',
             '--partition_size', str(96 << 20), '--key', str(key), '--salt', os.urandom(32).hex()],
            cwd=folder, env=env, check=True, capture_output=True,
        )
        return out_path.read_bytes()
    finally:
        if temp_key is not None:
            temp_key.unlink(missing_ok=True)


def standalone_update(
    d: Device,
    mode: str,
    custom_boot: str | None = None,
    custom_vendor: str | None = None,
    dry_run: bool = False,
    *,
    hw: HardwareInfo | None = None,
    cli_ram: int | None = None,
    mpidrs_override: tuple[int, ...] | None = None,
    skip_cpu_patch: bool = False,
):
    """Independent update of UEFI (boot_b), vendor_boot_b, or both, with automatic vbmeta_b re-signing."""
    boot_path, boot_sz = d.resolve_part('boot_b', 96 << 20)
    vendor_path, vendor_sz = d.resolve_part('vendor_boot_b', 96 << 20)
    vbmeta_path, vbmeta_sz = d.resolve_part('vbmeta_b', 65536)

    print(f'设备 {d.serial} | 模式：{mode}（不修改 macOS Data 与 Android userdata）')
    report_hardware(hw)
    if dry_run:
        print('只读检查通过：B 槽分区映射正常。')
        return

    need_ram_choice = (mode in ('uefi', 'both') and not custom_boot) or (mode in ('vendor', 'both') and not custom_vendor)
    ram_gib = choose_ram_profile(hw, cli_ram=cli_ram, interactive=True) if need_ram_choice else (cli_ram or (hw.ram_gib if hw else 8))
    target_mpidrs = resolve_target_mpidrs(hw, mpidrs_override=mpidrs_override, skip_cpu_patch=skip_cpu_patch)
    boot_src = resolve_boot_image(ram_gib, custom_boot, interactive=True) if mode in ('uefi', 'both') else None

    with tempfile.TemporaryDirectory(dir=BASE) as td:
        tmp = Path(td)
        print('正在读取设备当前 B 槽分区用于备份与重签 vbmeta...')
        cur_boot = d.read(0, boot_sz // BLOCK, boot_path)
        cur_vendor = d.read(0, vendor_sz // BLOCK, vendor_path)
        cur_vbmeta = d.read(0, vbmeta_sz // BLOCK, vbmeta_path)

        backup = BASE / 'backups' / d.serial / datetime.now().strftime('update-%Y%m%d-%H%M%S-%f')
        backup.mkdir(parents=True)
        for name, blob in [('boot_b.img', cur_boot), ('vendor_boot_b.img', cur_vendor), ('vbmeta_b.img', cur_vbmeta)]:
            (backup / name).write_bytes(blob)
        print('已备份当前 B 槽三件套到：', backup)

        new_boot = cur_boot
        new_vendor = cur_vendor
        to_flash: list[tuple[str, str, bytes]] = []

        if mode in ('uefi', 'both'):
            assert boot_src is not None
            new_boot = boot_src.read_bytes()
            require(len(new_boot) == boot_sz, f'boot.img 大小需为 96 MiB（当前 {len(new_boot)}）')
            to_flash.append(('boot_b', boot_path, new_boot))
            print(f'待刷入 boot_b ({ram_gib} GiB)：{boot_src.name} (SHA256 {sha_bytes(new_boot)[:12]}...)')

        if mode in ('vendor', 'both'):
            if custom_vendor:
                src = Path(custom_vendor)
                require(src.is_file(), f'找不到 vendor_boot 镜像：{src}')
                new_vendor = src.read_bytes()
                require(len(new_vendor) == vendor_sz, f'vendor_boot.img 大小需为 96 MiB（当前 {len(new_vendor)}）')
                print(f'待刷入自定义 vendor_boot_b：{src.name} (SHA256 {sha_bytes(new_vendor)[:12]}...)')
            else:
                cpu_desc = format_mpidrs(target_mpidrs) if target_mpidrs else '保持模板默认'
                print(f'正在合成 vendor_boot_b（{ram_gib} GiB 内存配置 | CPU: [{cpu_desc}] | 自动继承原机 Data 种子与序列号）...')
                new_vendor = build_upgraded_vendor(tmp, cur_vendor, d.serial, mpidrs=target_mpidrs, ram_gib=ram_gib)
                print(f'已生成新版 vendor_boot_b (SHA256 {sha_bytes(new_vendor)[:12]}...)')
            to_flash.append(('vendor_boot_b', vendor_path, new_vendor))

        (tmp / 'boot.img').write_bytes(new_boot)
        (tmp / 'vendor_boot.img').write_bytes(new_vendor)
        new_vbmeta = make_vbmeta(tmp, tmp / 'boot.img', tmp / 'vendor_boot.img')
        to_flash.append(('vbmeta_b', vbmeta_path, new_vbmeta))

        names = '、'.join(n for n, _, _ in to_flash)
        confirm(f'即将更新 B 槽：{names}（保留 macOS Data 与 Android）。', 'UPDATE ' + d.serial)

        remote = d.mktemp_dir()
        for name, path, blob in to_flash:
            lf = tmp / f'out-{name}'
            lf.write_bytes(blob)
            rf = f'{remote}/{name}'
            d.push(lf, rf)
            require(d.sh('sha256sum ' + rf).split()[0] == sha_bytes(blob), f'{name} 传输校验失败')
            d.write_blocks(rf, path, 0, blob)
            print(f'{name} 写入并回读通过')

        if input('是否立即切换至 B 槽并重启进入 macOS？(y/N) > ').strip().lower() == 'y':
            d.sh('bootctl set-active-boot-slot 1')
            require(d.sh('bootctl get-active-boot-slot') == '1', '切换 B 槽失败')
            run_cmd(*d.adb, 'reboot')
            print('已切换至 B 槽并重启。')


# ------------------------- Fresh Install (With Optional Repartition + Chunked Root) -------------------------

def inspect_unixnu(d: Device, off: int) -> tuple[bool, bool, str | None]:
    """Return (need_root, can_resume, notice)."""
    head = d.read(0, 1, TARGET)
    data_head = d.read(off, 1, TARGET)
    if head == bytes(BLOCK):
        if data_head == bytes(BLOCK):
            return True, False, None
        return True, False, '首块为空，但 Data 元数据位置非空（将在安装时覆写元数据）'
    if head[:8] == b'SHNGROOT':
        print('检测到 unixnu 已有 SHNGROOT 头，正在校验是否已完整刷入本版根镜像（约 1-2 分钟）...', flush=True)
        if root_hash(d) == ROOT_SHA:
            return False, False, None
        return True, True, '检测到不完整或旧版根镜像（支持分块断点续刷 / 覆盖）'
    return True, False, 'unixnu 首块存在非零残留数据（覆盖写入即可，无需重新分区）'


def fresh_install(
    d: Device,
    g: gpt_mod.GPT,
    root_cli: str | None = None,
    dry_run: bool = False,
    *,
    hw: HardwareInfo | None = None,
    cli_ram: int | None = None,
    custom_boot: str | None = None,
    mpidrs_override: tuple[int, ...] | None = None,
    skip_cpu_patch: bool = False,
):
    report_gpt(g)
    report_hardware(hw)
    if not g.mac:
        if dry_run:
            print('提示：尚未创建 unixnu 分区，正式安装时将自动引导划分分区。')
            return
        print('\n尚未创建 unixnu 分区，先进入分区流程：')
        d, g = run_partition(d, g)
    elif not dry_run:
        ans = input('\n是否需要重新划分 unixnu 分区容量？(y 调整分区 / 直接回车保留当前容量) > ').strip().lower()
        if ans == 'y':
            d, g = run_partition(d, g)

    d.mapping(g.mac, 'unixnu')
    d.idle('sda15')
    total = g.mac.blocks * BLOCK
    off, pages = plan(total, ROOT_BYTES, 4 * GIB)
    print(f'\n设备 {d.serial} | unixnu {total / GIB:.3f} GiB | 预计 Data {pages * BLOCK / GIB:.3f} GiB')

    need_root, can_resume, notice = inspect_unixnu(d, off)
    boot_path, _ = d.resolve_part('boot_b', 96 << 20)
    vendor_path, _ = d.resolve_part('vendor_boot_b', 96 << 20)
    vbmeta_path, _ = d.resolve_part('vbmeta_b', 65536)

    if notice:
        print('状态：', notice)
    else:
        print('状态：', '空白分区，将分块写入根镜像' if need_root else '已有完整的本版根镜像，跳过根镜像写入')

    root_path = find_root_image(root_cli) if need_root else None
    if root_path:
        print('根镜像文件：', root_path)
    if dry_run:
        print('只读检查完成。')
        return

    ram_gib = choose_ram_profile(hw, cli_ram=cli_ram, interactive=True)
    boot_src = resolve_boot_image(ram_gib, custom_boot, interactive=True)
    target_mpidrs = resolve_target_mpidrs(hw, mpidrs_override=mpidrs_override, skip_cpu_patch=skip_cpu_patch)
    cpu_desc = format_mpidrs(target_mpidrs) if target_mpidrs else '保持模板默认'
    print(f'刷入配置：{ram_gib} GiB 内存 | UEFI: {boot_src.name} | CPU: [{cpu_desc}]')

    if notice:
        confirm(f'unixnu 非空白（{notice}），将覆盖写入本版根镜像并清空 macOS Data（不影响 Android）。', 'OVERWRITE ' + d.serial)

    pw = getpass.getpass('为本机管理员 tb710fu 设置新密码（至少 10 位）> ')
    require(len(pw) >= 10 and pw == getpass.getpass('请再次输入密码 > '), '密码长度不足 10 位或两次输入不一致')

    with tempfile.TemporaryDirectory(dir=BASE) as td:
        tmp = Path(td)
        backup = BASE / 'backups' / d.serial / datetime.now().strftime('install-%Y%m%d-%H%M%S-%f')
        backup.mkdir(parents=True)
        for name, blob in [
            ('front.bin', g.raw[0]),
            ('back.bin', g.raw[1]),
            ('boot_b.img', d.read(0, 24576, boot_path)),
            ('vendor_boot_b.img', d.read(0, 24576, vendor_path)),
            ('vbmeta_b.img', d.read(0, 16, vbmeta_path)),
        ]:
            (backup / name).write_bytes(blob)
        print('备份目录：', backup)

        offset, meta = generate(
            tmp,
            total,
            pw,
            json.loads((BASE / 'template.json').read_text(encoding='utf8')),
            d.serial,
            mpidrs=target_mpidrs,
            ram_gib=ram_gib,
            boot_src=boot_src,
        )
        require(off == offset, 'Data 窗口计算异常')
        confirm('将清空 macOS Data，刷写 unixnu 与 B 槽三件套（boot_b / vendor_boot_b / vbmeta_b）。', 'ERASE ' + d.serial)

        if need_root:
            d = flash_root_chunked(d, root_path, tmp, resume_skip=can_resume, verify_full=True)

        remote = d.mktemp_dir()
        writes = [
            ('bitmap', TARGET, off + 1, meta[BLOCK:]),
            ('header', TARGET, off, meta[:BLOCK]),
            ('boot_b', boot_path, 0, (tmp / 'boot.img').read_bytes()),
            ('vendor_boot_b', vendor_path, 0, (tmp / 'vendor_boot.img').read_bytes()),
            ('vbmeta_b', vbmeta_path, 0, (tmp / 'vbmeta.img').read_bytes().ljust(65536, b'\0')),
        ]
        for name, path, pos, blob in writes:
            lf = tmp / f'w-{name}'
            lf.write_bytes(blob)
            rf = f'{remote}/{name}'
            d.push(lf, rf)
            require(d.sh('sha256sum ' + rf).split()[0] == sha_bytes(blob), f'{name} 传输校验失败')
            d.write_blocks(rf, path, pos, blob)
            print(f'{name} 写入并回读通过')

        confirm('安装完成！是否切换至 B 槽并重启进入 macOS？', 'BOOT B')
        d.sh('bootctl set-active-boot-slot 1')
        require(d.sh('bootctl get-active-boot-slot') == '1', '切换 B 槽失败')
        run_cmd(*d.adb, 'reboot')
        print('已切换至 B 槽并重启，首次启动请等待约 3 分钟。')


# ------------------------- Main Menu -------------------------

def main():
    p = argparse.ArgumentParser(description=f'TB710FU UniXNU {VERSION} 一体化工具箱')
    p.add_argument('action', nargs='?', choices=['install', 'partition', 'update-uefi', 'update-vendor', 'update-both', 'check'])
    p.add_argument('--root', help='指定根镜像路径 (.apfs.zst 或 .img)')
    p.add_argument('--boot', help='指定自定义 boot.img 路径')
    p.add_argument('--vendor', help='指定自定义 vendor_boot.img 路径')
    p.add_argument('--ram', type=int, choices=(8, 12), help='指定内存版本（8 或 12 GiB，默认自动探测并交互确认）')
    p.add_argument('--mpidrs', help='手动覆盖 6 核 MPIDR 列表，如 0x0,0x200,0x300,0x400,0x600,0x700')
    p.add_argument('--skip-cpu-patch', action='store_true', help='跳过 ADT 屏蔽核心自动修补（保留模板默认核心表）')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()

    mpidrs_override = parse_mpidrs_arg(args.mpidrs) if args.mpidrs else None

    print(f'=== TB710FU UniXNU {VERSION} 一体化工具箱 ===')
    d = Device()
    g = d.snapshot()
    print(f'已连接设备：{d.serial}（A 槽 TWRP）')
    try:
        hw = d.detect_hardware()
    except (ValueError, subprocess.SubprocessError) as exc:
        hw = None
        print(f'警告：自动读取 FDT 硬件信息失败（{exc}）')
    report_hardware(hw)

    pending = pending_partition_job(d.serial)
    if pending:
        print(f'检测到未完成的分区任务：{pending}（请勿启动 Android）')
        if args.dry_run:
            return
        confirm('继续完成该设备的分区格式化与初始化任务。', 'RESUME')
        d, g = resume_partition(d, g, pending)

    action = args.action
    if not action:
        report_gpt(g)
        print(
            '\n请选择操作：\n'
            '  1. 全新安装 macOS（自动适配屏蔽核心 + 选择 8G/12G + 分区/分块续刷）\n'
            '  2. 仅调整 / 创建 unixnu 分区\n'
            '  3. 独立更新 UEFI (boot_b 支持 8G/12G + 自动重签 vbmeta_b，保留数据)\n'
            '  4. 独立更新内核/驱动 vendor_boot (自动适配屏蔽核心与 8G/12G，保留数据)\n'
            '  5. 同时更新 UEFI + vendor_boot (自动适配屏蔽核心与 8G/12G，保留数据)\n'
            '  6. 刷入自定义 boot.img / vendor_boot.img\n'
            '  7. 仅只读检查设备、屏蔽核心、内存与分区状态\n'
            '  0. 退出'
        )
        pick = input('请输入编号 > ').strip()
        if pick == '0' or not pick:
            return
        if pick == '6':
            cb = input('自定义 boot.img 路径（不更新请直接回车）> ').strip().strip('"') or None
            cv = input('自定义 vendor_boot.img 路径（不更新请直接回车）> ').strip().strip('"') or None
            require(cb or cv, '未指定任何镜像文件')
            m = 'both' if (cb and cv) else ('uefi' if cb else 'vendor')
            return standalone_update(
                d,
                m,
                custom_boot=cb,
                custom_vendor=cv,
                dry_run=args.dry_run,
                hw=hw,
                cli_ram=args.ram,
                mpidrs_override=mpidrs_override,
                skip_cpu_patch=args.skip_cpu_patch,
            )
        action = {'1': 'install', '2': 'partition', '3': 'update-uefi', '4': 'update-vendor', '5': 'update-both', '7': 'check'}.get(pick)
        require(action, '无效编号')

    if action == 'check':
        report_gpt(g)
        if g.mac:
            fresh_install(d, g, root_cli=args.root, dry_run=True, hw=hw)
    elif action == 'install':
        fresh_install(
            d,
            g,
            root_cli=args.root,
            dry_run=args.dry_run,
            hw=hw,
            cli_ram=args.ram,
            custom_boot=args.boot,
            mpidrs_override=mpidrs_override,
            skip_cpu_patch=args.skip_cpu_patch,
        )
    elif action == 'partition':
        run_partition(d, g)
    elif action == 'update-uefi':
        standalone_update(
            d,
            'uefi',
            custom_boot=args.boot,
            dry_run=args.dry_run,
            hw=hw,
            cli_ram=args.ram,
            mpidrs_override=mpidrs_override,
            skip_cpu_patch=args.skip_cpu_patch,
        )
    elif action == 'update-vendor':
        standalone_update(
            d,
            'vendor',
            custom_vendor=args.vendor,
            dry_run=args.dry_run,
            hw=hw,
            cli_ram=args.ram,
            mpidrs_override=mpidrs_override,
            skip_cpu_patch=args.skip_cpu_patch,
        )
    elif action == 'update-both':
        standalone_update(
            d,
            'both',
            custom_boot=args.boot,
            custom_vendor=args.vendor,
            dry_run=args.dry_run,
            hw=hw,
            cli_ram=args.ram,
            mpidrs_override=mpidrs_override,
            skip_cpu_patch=args.skip_cpu_patch,
        )


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        raise SystemExit(f'\n已停止：{exc}') from None
