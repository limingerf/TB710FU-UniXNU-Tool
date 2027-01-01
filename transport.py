"""ADB transport scoped to one verified A-slot TB710FU in recovery."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import os
import re
import struct
import subprocess
import sys
import time
import zlib

from bootchain import SIZES
from gpt import GPT, HEADER, ROW
from hardware_profile import detect_hardware_from_blobs
from layout import BLOCK, MIB, require
from rootfs import sha

BASE = Path(__file__).resolve().parent
DISK = '/dev/block/sda'
REMOTE = re.compile(r'/tmp/ux\.[A-Za-z0-9]{8}')
SERIAL = re.compile(r'[A-Za-z0-9_-]{1,64}')
PARTS = {**SIZES, 'vendor_boot_b':96*MIB}


def run(*argv, timeout=90, binary=False):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    require(p.returncode == 0, (p.stdout[-400:] + p.stderr[-600:]).decode('utf8','replace').strip()
            or f'设备命令失败，退出码 {p.returncode}')
    return p.stdout if binary else p.stdout.decode('utf8','replace').strip()


def adb_exe():
    return str(BASE/'bin/windows/adb.exe') if sys.platform == 'win32' else 'adb'


def slot_status(raw, number):
    """Read LUN4 boot_a flags only. This module never updates the slot attributes."""
    h = raw[BLOCK:2*BLOCK]
    magic, rev, length, crc, _, here, _, _, _, _, start, num, stride, expected = HEADER.unpack_from(h)
    require(magic == b'EFI PART' and rev == 65536 and length == 92 and here == 1
            and zlib.crc32(h[:16]+bytes(4)+h[20:92]) == crc and start == 2
            and 1 <= num <= 128 and stride == 128, 'LUN4 GPT 头无效')
    items = raw[2*BLOCK:2*BLOCK+num*stride]
    require(len(items) == num*stride and zlib.crc32(items)==expected, 'LUN4 表校验错误')
    slots = [(i+1, flags) for i,(_,_,_,_,flags,name) in enumerate(ROW.iter_unpack(items))
             if name.decode('utf-16le').rstrip('\0') == 'boot_a']
    require(len(slots) == 1 and slots[0][0] == number, 'boot_a 映射不唯一')
    flags = slots[0][1]
    return dict(active=bool(flags & 1<<50), successful=bool(flags & 1<<54),
                unbootable=bool(flags & 1<<55), retries=(flags >> 51) & 7)


class Device:
    def __init__(self, expected_serial=None):
        tool = adb_exe()
        rows = [s.split() for s in run(tool, 'devices').splitlines() if s.strip() and not s.startswith('List of')]
        require(len(rows) == 1 and len(rows[0]) >= 2 and rows[0][1] in ('recovery','device'),
                '请只连接一台已授权的 TB710FU，并进入 A 槽 TWRP')
        self.serial = rows[0][0]
        require(SERIAL.fullmatch(self.serial) and (not expected_serial or self.serial == expected_serial),
                '设备序列号无效或与任务不符')
        self.adb = (tool, '-s', self.serial)
        self.verify()
        size = int(self.sh('blockdev --getsize64 '+DISK))
        require(size % BLOCK == 0 and 68 < size//BLOCK <= 0xffffffff, 'LUN0 容量异常')
        self.total = size//BLOCK

    def sh(self, cmd, timeout=60):
        return run(*self.adb, 'shell', '-T', cmd, timeout=timeout)

    def verify(self):
        model = ' '.join(self.sh('getprop '+k) for k in ('ro.product.model','ro.product.device'))
        require(re.search(r'(?<![A-Z0-9])TB710FU(?![A-Z0-9])',model.upper()), '设备型号不匹配 '+model)
        require(self.sh('id -u') == '0' and self.sh('getprop ro.twrp.version')
                and self.sh('getprop ro.bootmode') in ('recovery','', 'unknown')
                and self.sh('command -v twrp'), '请先进入有 root shell 的 A 槽 TWRP')
        slot = self.sh('bootctl get-current-slot 2>/dev/null || true')
        suffix = self.sh('getprop ro.boot.slot_suffix')
        require((slot == '0' or suffix == '_a') and slot in ('0','') and suffix in ('','_a'),
                '当前启动槽不明确或不是 A 槽')
        self.lun('sda', 0)

    def lun(self, name, index):
        require(self.sh(f'cat /sys/block/{name}/queue/logical_block_size') == '4096' and
                self.sh(f'readlink -f /sys/block/{name}/device').endswith(':'+str(index)),
                f'内置 UFS {name} 未通过 LUN{index} 与 4 KiB 扇区检查')

    def hardware(self):
        fdt = run(*self.adb, 'exec-out', 'cat /sys/firmware/fdt', timeout=30, binary=True)
        return detect_hardware_from_blobs(fdt, self.sh('cat /proc/meminfo'))

    def status(self):
        real = self.sh('readlink -f /dev/block/by-name/boot_a')
        match = re.fullmatch(r'/dev/block/(sd[a-z])([1-9]\d*)',real)
        require(match, 'boot_a 不是 UFS 物理分区')
        drive, number = match.groups()
        self.lun(drive, 4)
        return slot_status(self.read(0, 6, '/dev/block/'+drive), int(number))

    def read(self, pos, count, path=DISK):
        require(re.fullmatch(r'/dev/block/sd[a-z]\d*', path) and pos >= 0 and count > 0,
                '非法分区读取请求')
        data = run(*self.adb, 'exec-out', f'dd if={path} bs=4096 skip={pos} count={count} 2>/dev/null',
                   timeout=300, binary=True)
        require(len(data) == count*BLOCK, f'{path} 读取不完整')
        return data

    def snapshot(self):
        return GPT(self.total, self.read(0,34), self.read(self.total-34,34))

    def hash_blocks(self, path, pos, count):
        require(re.fullmatch(r'/dev/block/sd[a-z]\d*', path) and pos >= 0 and count > 0,
                '非法分区校验请求')
        unit = 256 if pos % 256 == count % 256 == 0 else 1
        cmd = (f'set -o pipefail; dd if={path} bs={unit*BLOCK} skip={pos//unit} count={count//unit} '
               '2>/dev/null | sha256sum')
        answer = self.sh(cmd, timeout=3600).split()
        require(answer and re.fullmatch(r'[0-9a-f]{64}',answer[0]), '未取得完整的分区 SHA-256')
        return answer[0]

    def dump(self, path, first, count, output):
        h = hashlib.sha256()
        with output.open('xb') as f:
            for pos in range(0, count, 8192):
                data = self.read(first+pos, min(8192, count-pos), path)
                h.update(data)
                f.write(data)
            f.flush()
            os.fsync(f.fileno())
        require(h.hexdigest() == self.hash_blocks(path,first,count), '分区备份与设备不匹配 '+path)

    def part(self, name, entry=None, *, idle=False):
        require(name in PARTS or (name in ('esp','unixnu','userdata') and entry), '不支持的分区 '+name)
        real = self.sh('readlink -f /dev/block/by-name/'+name)
        require(re.fullmatch(r'/dev/block/sd[a-z][1-9]\d*', real), '分区映射缺失 '+name)
        node = real.rpartition('/')[2]
        base = '/sys/class/block/'+node
        require('PARTNAME='+name in self.sh('cat '+base+'/uevent').splitlines(), '分区名称不匹配 '+name)
        if entry:
            require(node == entry.node and int(self.sh('cat '+base+'/start')) == entry.first*8
                    and int(self.sh('cat '+base+'/size')) == entry.blocks*8, name+' 内核映射与 GPT 不符')
            size = entry.size
        else:
            self.lun(node[:3],4)
            size = PARTS[name]
        require(int(self.sh('blockdev --getsize64 '+real)) == size, name+' 设备容量不匹配')
        if idle:
            self.idle(node, userdata=name=='userdata')
        return real

    def read_part(self, name):
        return self.read(0, PARTS[name]//BLOCK, self.part(name))

    def idle(self, node, *, userdata=False):
        require(re.fullmatch(r'sd[a-z][1-9]\d*', node), '非物理分区节点')
        base = '/sys/class/block/'+node
        nodes = [node]
        holders = self.sh('ls -A '+base+'/holders').split()
        if holders:
            # An unmounted TWRP userdata mapping can remain after MTP and /data are closed.
            # Never remove the mapping or write to it directly. TWRP owns Format Data.
            dm = holders[0]
            link = '/sys/class/block/'+dm
            require(userdata and len(holders)==1 and re.fullmatch(r'dm-\d+',dm)
                    and self.sh('cat '+link+'/dm/name')=='userdata'
                    and self.sh('ls -A '+link+'/slaves').split()==[node]
                    and not self.sh('ls -A '+link+'/holders'),
                    f'{node} 有活动映射，请关闭 MTP 并在 TWRP 卸载 Data')
            nodes.append(dm)
        mounts = self.sh('cat /proc/self/mountinfo /proc/1/mountinfo').splitlines()
        devices = {r.split()[2] for r in mounts if len(r.split())>=3}
        require(devices and self.sh('blockdev --getro /dev/block/'+node)=='0'
                and all(self.sh('cat /sys/class/block/'+n+'/dev') not in devices for n in nodes),
                f'{node} 正被挂载或只读。请关闭 MTP，卸载 Data 与内部存储后重新检测')

    def format_support(self, g):
        real = self.part('userdata',g.user,idle=True)
        lines = [s.partition('#')[0].split() for s in self.sh('cat /etc/recovery.fstab').splitlines()]
        rows = [row for row in lines if '/data' in row[:3]]
        require(len(rows)==1 and 'f2fs' in rows[0][:3] and any(
            p in rows[0][:3] and self.sh('readlink -f '+p)==real
            for p in ('/dev/block/by-name/userdata','/dev/block/bootdevice/by-name/userdata',real)),
            'TWRP 未将 /data 唯一映射到本机 F2FS userdata，无法自动重建')
        require(not any(len(s.split()) >= 5 and s.split()[4] in ('/data','/sdcard','/data/media')
                        for s in self.sh('cat /proc/self/mountinfo').splitlines()), '请在 TWRP 卸载 Data 和内部存储')

    def preflight(self, before, after, *, recovery=False):
        self.verify()
        status = self.status()
        require(status['active'] and status['successful'] and not status['unbootable'],
                'A 槽未确认成功或不可启动，请先由 Android 完成开机确认')
        require(self.sh('blockdev --getro '+DISK) == '0' and not self.sh('ls -A /sys/class/block/sda/holders'),
                'LUN0 只读或有活动映射')
        for name in ('userdata','esp','unixnu'):
            p = before.parts.get(name)
            if p:
                self.part(name,p,idle=name!='userdata')
            elif not recovery:
                node = after.parts[name].node
                require(self.sh('test ! -e /sys/class/block/'+node+' && echo OK')=='OK',
                        '有残留的旧分区映射 '+node)
        if before.user != after.user:
            self.format_support(before)
        require(self.sh("set -o pipefail; printf tb710fu | sha256sum").split()[0] == sha(b'tb710fu'),
                'TWRP 需要支持 sha256sum 和 pipefail')
        require(' /tmp tmpfs ' in self.sh('cat /proc/mounts'), '/tmp 必须是 TWRP 的 RAM 临时盘')
        require(self.tmp_free() >= 32, 'TWRP 内存临时盘剩余不足 32 MiB')

    def tmp_free(self):
        for row in reversed(self.sh('df -k /tmp').splitlines()):
            parts = row.split()
            if len(parts) >= 4 and parts[3].isdigit():
                return int(parts[3])//1024
        raise ValueError('不能确定 TWRP 临时空间大小')

    def remap(self, expected, allow_reboot, log):
        def mapping(d):
            require(d.snapshot().writes() == expected.writes(), '分区重载后 GPT 有变化')
            for name in ('userdata','esp','unixnu'):
                d.part(name, expected.parts[name])
            return d
        try:
            self.sh('sync; blockdev --rereadpt '+DISK+' 2>/dev/null || true')
            for _ in range(5):
                try:
                    return mapping(self)
                except ValueError:
                    time.sleep(1)
        except (ValueError, subprocess.SubprocessError):
            pass
        require(allow_reboot, '新分区映射尚未生效。请重新进入 A 槽 TWRP 后选择继续任务，勿启动 Android')
        log('内核尚未重新加载分区表，正在重进 A 槽 TWRP')
        run(*self.adb,'reboot','recovery')
        last = ''
        for _ in range(60):
            time.sleep(3)
            try:
                return mapping(Device(self.serial))
            except (ValueError,subprocess.SubprocessError) as exc:
                last = str(exc)
        raise ValueError('请回到同一台设备的 A 槽 TWRP，再选择继续任务。'+last)

    def format_android(self, g):
        self.format_support(g)
        require(self.snapshot().writes()==g.writes(), '格式化前分区表发生变化')
        self.sh('twrp format data', timeout=900)
        self.sh('sync', timeout=90)

    @contextmanager
    def writer(self, directory, g, *, gpt_only=False, boot=False):
        """Narrow allowlist. No arbitrary partition or caller-provided device path."""
        remote = self.sh('mktemp -d /tmp/ux.XXXXXXXX')
        require(REMOTE.fullmatch(remote), 'TWRP 临时目录异常')
        stage = remote+'/block'
        local = directory/'upload.tmp'
        ranges = {i:b for i,b in g.writes()} if gpt_only else {}

        def write(name, pos, data):
            require(data and len(data)%BLOCK == 0 and pos >= 0, '未对齐的写入')
            count = len(data)//BLOCK
            if gpt_only:
                require(name == 'gpt' and data == ranges.get(pos), '未授权的 GPT 扇区')
                dest = DISK
            else:
                require(name in ('unixnu','esp') or (boot and name=='boot_a'), '分区不在写入清单')
                entry = g.parts.get(name) if name!='boot_a' else None
                capacity = entry.blocks if entry else SIZES['boot_a']//BLOCK
                require(pos+count <= capacity, '写入超出分区范围')
                dest = self.part(name,entry,idle=True)
            if name == 'unixnu' and count == 1 and any(data):
                # Account and vault pages must not be cached unprotected in upload.tmp.
                proc = subprocess.run((*self.adb,'shell','-T','cat > '+stage), input=data,
                                      capture_output=True,timeout=90,
                                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                require(proc.returncode == 0,'Data 单页传输失败')
            else:
                local.write_bytes(data)
                run(*self.adb,'push',str(local),stage,timeout=360)
            expected = sha(data)
            require(self.sh('sha256sum '+stage,timeout=180).split()[0] == expected, 'ADB 传输校验失败')
            self.sh(f'dd if={stage} of={dest} bs=4096 seek={pos} conv=notrunc,fsync',timeout=600)
            valid = self.read(pos,count,dest) == data if count <= 1024 else self.hash_blocks(dest,pos,count)==expected
            require(valid, f'写后回读不匹配 {name} 4 KiB 块 {pos}')
        try:
            yield write
        finally:
            local.unlink(missing_ok=True)
            try:
                self.sh(f'rm -f {stage} && rmdir {remote}')
            except (OSError,ValueError,subprocess.SubprocessError):
                pass


def f2fs_uuid(d, g):
    """Check both F2FS superblocks, UUID, block size and fit within the new GPT extent."""
    data = d.read(0, 2, d.part('userdata', g.user))
    sb = data[1024:1024+124]
    if sb != data[5120:5120+124] or struct.unpack_from('<I', sb)[0] != 0xF2F52010:
        return None
    blocks = struct.unpack_from('<Q', sb, 36)[0]
    if struct.unpack_from('<I',sb,16)[0] != 12 or not g.user.blocks-(1<<18) < blocks <= g.user.blocks:
        return None
    return sb[108:124].hex() if any(sb[108:124]) else None
