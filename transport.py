"""ADB transport scoped to one verified A-slot TB710FU running rooted Android."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import os
import re
import shlex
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
REMOTE = re.compile(r'/dev/ux\.[A-Za-z0-9]{8}')
SERIAL = re.compile(r'[A-Za-z0-9_-]{1,64}')
PARTS = {**SIZES, 'vendor_boot_b':96*MIB}


def run(*argv, timeout=90, binary=False):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    require(p.returncode == 0, ((b'' if binary else p.stdout[-400:]) + p.stderr[-600:]).decode('utf8','replace').strip()
            or f'设备命令失败，退出码 {p.returncode}')
    return p.stdout if binary else p.stdout.decode('utf8','replace').strip()


def adb_exe():
    return str(BASE/'bin/windows/adb.exe') if sys.platform == 'win32' else 'adb'


def reset_policy(text):
    """A missing formattable flag leaves Android unable to recreate an erased encrypted volume."""
    rows = [line.split('#',1)[0].split() for line in text.splitlines()]
    for mount,name in (('/data','userdata'),('/metadata','metadata')):
        matches = [row for row in rows if len(row)>=5 and row[1]==mount]
        allowed = {'/dev/block/'+prefix+'by-name/'+name for prefix in ('','bootdevice/')}
        require(len(matches)==1 and matches[0][0] in allowed and matches[0][2]=='f2fs'
                and 'formattable' in matches[0][4].split(','),
                '当前 ROM 的 fstab 无法确认 '+mount+' 支持 F2FS 自动重建，禁止进入 9008')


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
    """Only a booted Android system with an explicitly authorized ADB Shell may start a job."""

    def __init__(self, expected_serial=None):
        tool = adb_exe()
        rows = [s.split() for s in run(tool, 'devices').splitlines() if s.strip() and not s.startswith('List of')]
        require(len(rows) == 1 and len(rows[0]) == 2 and rows[0][1] == 'device',
                '请只连接一台已进入 Android A 槽的 TB710FU，开启 USB 调试并允许这台电脑')
        self.serial = rows[0][0]
        require(SERIAL.fullmatch(self.serial) and (not expected_serial or self.serial == expected_serial),
                '设备序列号无效或与任务不符')
        self.adb = (tool, '-s', self.serial)
        self.verify()
        self._initial = self.hardware()
        self.lun('sda', 0)
        size = int(self.sh('blockdev --getsize64 '+DISK))
        require(size % BLOCK == 0 and 68 < size//BLOCK <= 0xffffffff, 'LUN0 容量异常')
        self.total = size//BLOCK

    def _plain(self, cmd):
        return run(*self.adb, 'shell', '-T', cmd, timeout=20)

    def _root(self, cmd):
        # adb passes one command string to the remote shell. su must receive one argument after -c.
        return (*self.adb, 'shell', '-T', 'su -c '+shlex.quote(cmd))

    def sh(self, cmd, timeout=60):
        return run(*self._root(cmd), timeout=timeout)

    def verify(self):
        model = ' '.join(self._plain('getprop '+k) for k in ('ro.product.model','ro.product.device'))
        require(re.search(r'(?<![A-Z0-9])TB710FU(?![A-Z0-9])',model.upper()), '设备型号不匹配 '+model)
        require(self._plain('getprop sys.boot_completed') == '1'
                and self._plain('getprop ro.bootmode') not in ('recovery','fastboot','sideload'),
                '请等待 A 槽 Android 正常开机，恢复模式无法执行一键刷机')
        try:
            require(self.sh('id -u') == '0', 'su 未返回 UID 0')
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ValueError('无法取得 root。请先在 Android 的 root 管理器中为 ADB Shell'
                             '（Shell / UID 2000）授予 root 权限，再重新检测') from exc
        slot = self.sh('bootctl get-current-slot 2>/dev/null || true')
        suffix = self._plain('getprop ro.boot.slot_suffix')
        require((slot == '0' or suffix == '_a') and slot in ('0','') and suffix in ('','_a'),
                '当前启动槽不明确或不是 A 槽')

    def lun(self, name, index):
        require(self.sh(f'cat /sys/block/{name}/queue/logical_block_size') == '4096' and
                self.sh(f'readlink -f /sys/block/{name}/device').endswith(':'+str(index)),
                f'内置 UFS {name} 未通过 LUN{index} 与 4 KiB 扇区检查')

    def hardware(self):
        try:
            # shell v2 without a PTY keeps binary stdout separate from stderr and returns su's status.
            fdt = run(*self._root('cat /sys/firmware/fdt'), timeout=30, binary=True)
            hw = detect_hardware_from_blobs(fdt, self.sh('cat /proc/meminfo'))
        except (ValueError, OSError, struct.error, subprocess.SubprocessError) as exc:
            detail = str(exc) if isinstance(exc, (ValueError, struct.error)) else '设备通信失败'
            raise ValueError('未能读取有效的本机核心表，已停止一键刷机。请确认 Android 已 root，'
                             'ADB Shell 已获 root 且能读取 /sys/firmware/fdt。'+detail) from exc
        first = getattr(self, '_initial', hw)
        require((hw.mpidrs,hw.ram_gib,hw.fdt_sha256)==(first.mpidrs,first.ram_gib,first.fdt_sha256),
                '本次连接的 Android 核心表、内存或启动环境发生变化，已停止一键刷机，请重新检测')
        return hw

    def status(self):
        real = self.sh('readlink -f /dev/block/by-name/boot_a')
        match = re.fullmatch(r'/dev/block/(sd[a-z])([1-9]\d*)',real)
        require(match, 'boot_a 不是 UFS 物理分区')
        drive, number = match.groups()
        self.lun(drive, 4)
        return slot_status(self.read(0, 6, '/dev/block/'+drive), int(number))

    def read(self, pos, count, path=DISK):
        require(re.fullmatch(r'/dev/block/(?:sd[a-z]\d*|dm-\d+)', path) and pos >= 0 and count > 0,
                '非法分区读取请求')
        data = run(*self._root(f'dd if={path} bs=4096 skip={pos} count={count} 2>/dev/null'),
                   timeout=300, binary=True)
        require(len(data) == count*BLOCK, f'{path} 读取不完整')
        return data

    def snapshot(self):
        # TB710FU stores 128 or fewer entries in the first 6 and final 5 logical sectors.
        # Do not include proinfo or any trailing data from the adjacent partitions in a job.
        return GPT(self.total, self.read(0,6), self.read(self.total-5,5))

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
            self.idle(node)
        return real

    def read_part(self, name):
        return self.read(0, PARTS[name]//BLOCK, self.part(name))

    def idle(self, node):
        require(re.fullmatch(r'sd[a-z][1-9]\d*', node), '非物理分区节点')
        base = '/sys/class/block/'+node
        require(not self.sh('ls -A '+base+'/holders'), f'{node} 存在活动映射，禁止写入')
        mounts = self.sh('cat /proc/self/mountinfo /proc/1/mountinfo').splitlines()
        devices = {r.split()[2] for r in mounts if len(r.split())>=3}
        require(devices and self.sh('blockdev --getro /dev/block/'+node)=='0'
                and self.sh('cat '+base+'/dev') not in devices,
                f'{node} 已挂载或只读，无法写入')

    def factory_id(self,g):
        import edl
        p = g.parts.get('persist')
        require(p and (p.first,p.blocks)==(904,8192),'无法核对 persist 位置')
        return edl.unit_record(g,self.serial,self.read(p.first,p.blocks))

    def edl_session(self,plan,unit,log):
        import edl
        return edl.session(self,plan,unit,log)

    def check_rebuild(self,g):
        self.userdata_node(g)
        fstab = self.sh('for f in /odm/etc/fstab.qcom /vendor/etc/fstab.qcom /first_stage_ramdisk/fstab.qcom '
                        '/fstab.qcom; do if [ -r "$f" ]; then cat "$f"; break; fi; done')
        reset_policy(fstab)
        phase = self.sh('getprop ro.boot.snapshot_merge_status')
        require(phase.lower() in ('','none','unknown','-1'), '系统正在更新，请先完成 Android OTA 再重建')

    def userdata_node(self, g):
        """For F2FS verification use only the actual /data device, never the encrypted raw bytes."""
        real = self.part('userdata',g.user)
        rows = [s.split() for s in self.sh('cat /proc/1/mountinfo').splitlines()
                if len(s.split()) >= 9 and s.split()[4] == '/data']
        require(len(rows)==1 and '-' in rows[0], '无法唯一识别当前 Android 的 /data')
        row = rows[0]
        fs = row[row.index('-')+1:]
        require(len(fs)>=2 and fs[0]=='f2fs' and row[3]=='/' and 'rw' in row[5].split(','),
                '重建 Android 仅支持正常挂载的 F2FS /data')
        name = fs[1].removeprefix('/dev/block/')
        require(fs[1]==real or re.fullmatch(r'/dev/block/dm-\d+',fs[1]), '未知的 Android Data 映射')
        base = '/sys/class/block/'+name
        if fs[1]!=real:
            require(self.sh('ls -A '+base+'/slaves').split()==[g.user.node]
                    and self.sh('cat '+base+'/dm/name')=='userdata',
                    '/data 映射未直接指向本机 userdata')
        require(self.sh('cat '+base+'/dev')==row[2] and
                g.user.size-1024*MIB < int(self.sh('blockdev --getsize64 '+fs[1])) <= g.user.size,
                'Android 文件系统映射与当前 GPT 容量不符')
        return fs[1]

    def preflight(self, before, after, *, recovery=False):
        self.verify()
        self.hardware()
        self.lun('sda',0)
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
            import edl
            edl.check_inputs(before,after)
            self.check_rebuild(before)
        require(self.sh("set -o pipefail; printf tb710fu | sha256sum").split()[:1] == [sha(b'tb710fu')],
                'Android root shell 需要支持 sha256sum 和 pipefail')
        require(' /dev tmpfs ' in self.sh('cat /proc/mounts'), '需要 Android 的 /dev 内存盘')
        require(self.tmp_free() >= 32, 'Android 内存盘剩余不足 32 MiB')

    def tmp_free(self):
        for row in reversed(self.sh('df -k /dev').splitlines()):
            parts = row.split()
            if len(parts) >= 4 and parts[3].isdigit() and parts[-1]=='/dev':
                return int(parts[3])//1024
        raise ValueError('不能确定 Android 内存盘大小')

    def wait_android(self, expected, log, *, reset=False):
        log('等待同一台平板进入 Android A 槽。'+
            ('请完成 Android 初始设置，重新打开 USB 调试并授予 ADB Shell root。' if reset else
             '若出现系统菜单请选择 Android。'))
        deadline = time.monotonic() + (300 if reset else 150)
        last = ''
        while time.monotonic() < deadline:
            time.sleep(4)
            try:
                d = Device(self.serial)
            except (ValueError,subprocess.SubprocessError) as exc:
                last = str(exc)
                if '核心表' in last or 'root' in last:
                    raise ValueError(last+'。请完成授权后选择「继续中断任务」') from exc
                continue
            require(d.snapshot().writes()==expected.writes(), '重启后 GPT 与原方案不符')
            for name in ('userdata','esp','unixnu'):
                d.part(name,expected.parts[name])
            return d
        raise ValueError('请在同一台设备完成 Android、USB 调试和 Shell root 授权后选择「继续中断任务」。'+last)

    def remap(self, expected, allow_reboot, log):
        require(self.snapshot().writes() == expected.writes(), '重载前 GPT 有变化')
        try:
            for name in ('userdata','esp','unixnu'):
                self.part(name, expected.parts[name])
            return self
        except (ValueError, subprocess.SubprocessError):
            pass
        require(allow_reboot, '请正常重启到同一台平板的 A 槽 Android，再选择「继续中断任务」')
        log('不对运行中 Android 强制重读分区表。正在正常重启到 Android 加载新映射')
        self.hardware()
        run(*self.adb,'reboot')
        return self.wait_android(expected,log)

    @contextmanager
    def writer(self, directory, g, *, gpt_only=False, boot=False):
        """Never write a mounted filesystem, userdata, or a changed userdata boundary from Android."""
        live = self.hardware()
        self.part('userdata',g.user)  # also blocks a rebuild plan at the transport boundary
        if gpt_only:
            require(not boot and g.total==self.total, 'GPT 写入目标不匹配')
        remote = self.sh('umask 077; mktemp -d /dev/ux.XXXXXXXX')
        require(REMOTE.fullmatch(remote), 'Android 临时目录异常')
        stage = remote+'/block'
        ranges = dict(g.writes()) if gpt_only else {}

        def write(name, pos, data):
            require(data and len(data)%BLOCK == 0 and pos >= 0, '未对齐的写入')
            count = len(data)//BLOCK
            if gpt_only:
                require(name=='gpt' and data==ranges.get(pos), '未授权的 GPT 扇区')
                dest = DISK
            else:
                require(name in ('unixnu','esp') or (boot and name=='boot_a'), '分区不在写入清单')
                entry = g.parts.get(name) if name!='boot_a' else None
                capacity = entry.blocks if entry else SIZES['boot_a']//BLOCK
                require(pos+count <= capacity, '写入超出分区范围')
                dest = self.part(name,entry,idle=True)
            # The whole transfer is received in root-only tmpfs. No adb push, /data or shared storage.
            proc = subprocess.run(self._root('umask 077; cat > '+stage), input=data,
                                  capture_output=True,timeout=360,
                                  creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            require(proc.returncode == 0,'ADB 二进制传输中断，未写入当前块')
            expected = sha(data)
            if gpt_only:
                self.part('userdata',g.user)
            else:
                require(self.part(name,entry,idle=True)==dest,'写入前分区映射变化')
            # A stopped su session, vanished FDT or reboot during a long root restore must fail closed.
            try:
                checks = self.sh('sha256sum /sys/firmware/fdt '+stage,timeout=180).split()
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                raise ValueError('无法复核实时核心表或传输数据，已停止一键刷机') from exc
            require(checks[:2]==[live.fdt_sha256,'/sys/firmware/fdt'],
                    '实时核心表变化，已停止一键刷机')
            require(checks[2:]==[expected,stage], 'ADB 传输校验失败')
            self.sh(f'dd if={stage} of={dest} bs=4096 seek={pos} conv=notrunc,fsync',timeout=600)
            valid = self.read(pos,count,dest) == data if count <= 1024 else self.hash_blocks(dest,pos,count)==expected
            require(valid, f'写后回读不匹配 {name} 4 KiB 块 {pos}')
        try:
            require(self.sh('stat -c %u:%a '+remote)=='0:700', '临时目录非 root 独占，禁止写入')
            yield write
        finally:
            try:
                self.sh(f'rm -f {stage} && rmdir {remote}')
            except (OSError,ValueError,subprocess.SubprocessError):
                pass


def f2fs_uuid(d, g):
    """Check both F2FS superblocks, UUID, block size and fit within the new GPT extent."""
    data = d.read(0, 2, d.userdata_node(g))
    sb = data[1024:1024+124]
    if sb != data[5120:5120+124] or struct.unpack_from('<I', sb)[0] != 0xF2F52010:
        return None
    blocks = struct.unpack_from('<Q', sb, 36)[0]
    if struct.unpack_from('<I',sb,16)[0] != 12 or not g.user.blocks-(1<<18) < blocks <= g.user.blocks:
        return None
    return sb[108:124].hex() if any(sb[108:124]) else None
