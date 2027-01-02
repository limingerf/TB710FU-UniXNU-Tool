"""Optional preparation of recovery_a. Never called as a fallback for a failed FDT gate."""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import zipfile

import bootchain
import fastboot_esp as fb
import jobs
from hardware_profile import format_mpidrs
from layout import BLOCK, MIB, digest, require
from rootfs import sha
from transport import BASE, PARTS, SERIAL, Device, LockedDevice, LOCK_QUERY, adb_exe, check_unlocked, run

REPOSITORY = 'https://github.com/WASDDestroy/android_device_TB710FU_recovery'
TAG = 'v1.0.0'
COMMIT = '75c482e88781cb4682365714340822ecd06d2e70'
ARCHIVE = BASE/'firmware/recovery/TWRP_topaz_20261103_e466e9.zip'
ARCHIVE_SHA = '2a75c661266171f396d3436ba73866308e77c3a8822c8cee52bf8a0966e466e9'
MEMBER = 'TWRP_topaz_20261103.img'
IMAGE_SHA = 'fdc56ae37f86d833239c547816bb15c888ebd2db95f2d80ea1fbe3ce8c0f5b14'
KEY_SHA = '7728e30f50bfa5cea165f473175a08803f6a8346642b5aa10913e9d9e6defef6'
SIZE = PARTS['recovery_a']
REQUIRED = {k:fb.REQUIRED[k] for k in ('product','current-slot','unlocked','is-userspace',
            'slot-successful:a','slot-unbootable:a','battery-soc-ok','logical-block-size','partition-size:boot_a')}
REQUIRED['partition-size:recovery_a'] = SIZE
FIELDS = (*REQUIRED,'max-download-size','partition-size:esp')


def image(path=ARCHIVE):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size==65658747
            and digest(path)==ARCHIVE_SHA, 'TWRP v1.0.0 发布包缺失或 SHA-256 不匹配')
    with zipfile.ZipFile(path) as z:
        require(z.namelist()==[MEMBER] and z.getinfo(MEMBER).file_size==SIZE,'TWRP 包内文件异常')
        data = z.read(MEMBER)
    require(sha(data)==IMAGE_SHA and data[:8]==b'ANDROID!' and data[-64:-60]==b'AVBf'
            and struct.unpack_from('<I',data,40)[0]==4 and struct.unpack_from('<I',data,8)[0]==0,
            '需要指定的 TB710FU v4 纯 ramdisk Recovery 镜像')
    avb = bootchain.avb
    footer = avb.AvbFooter(data[-64:])
    start = footer.vbmeta_offset
    header,key,descriptors = bootchain.signed_blob(data[start:start+footer.vbmeta_size])
    desc = bootchain.descriptor(descriptors,'recovery',avb.AvbHashDescriptor)
    require(header.rollback_index==1 and sha(key)==KEY_SHA
            and desc.image_size==start==footer.original_image_size,'Recovery 的 AVB 信息不匹配')
    bootchain.check_hash(data,desc)
    return data


def inspect():
    return dict(release=REPOSITORY+'/releases/tag/'+TAG,commit=COMMIT,archive=ARCHIVE_SHA,
                member=MEMBER,bytes=len(image()),sha256=IMAGE_SHA,partition='recovery_a',kernel=False)


def android_start(serial=None):
    """Only unprivileged, read-only checks here. No attempts to acquire Android root."""
    tool = adb_exe()
    lines = [s.split() for s in run(tool,'devices').splitlines() if s.strip() and not s.startswith('List of')]
    require(len(lines)==1 and lines[0][1:]==['device'] and SERIAL.fullmatch(lines[0][0]),
            '请只连接一台 Android 设备，开启 USB 调试并授权电脑。已在 Bootloader 中请改用 Fastboot 起步')
    number = lines[0][0]
    require(serial is None or number==serial, '与预期的平板序列号不同')
    adb = (tool,'-s',number)
    def read(cmd):
        return run(*adb,'shell','-T',cmd,timeout=20)
    model = ' '.join(read('getprop '+p) for p in ('ro.product.model','ro.product.device'))
    require(re.search(r'(?<![A-Z0-9])TB710FU(?![A-Z0-9])',model.upper())
            and read('getprop sys.boot_completed')=='1' and read('getprop ro.boot.slot_suffix')=='_a'
            and read('getprop ro.bootmode') not in ('recovery','fastboot','sideload'),
            '需要正常开机的 TB710FU A 槽 Android')
    check_unlocked(read(LOCK_QUERY))
    require(read('getprop ro.boot.snapshot_merge_status').lower() in ('','none','unknown','-1'),
            '请先完成 Android OTA 更新')
    return adb


def _field(name,rc,text):
    hits = re.findall(r'^(?:\(bootloader\)\s*)?'+re.escape(name)+r':\s*(\S+)',text,re.M)
    # No "missing ESP" inference from a timeout, bad transport or a generic unknown command.
    # Platform-tools 37+ exits 0 on `getvar` remote FAILED, while older builds exit non-zero.
    if name=='partition-size:esp' and (rc or 'FAILED' in text):
        failures = [s for s in text.splitlines() if 'FAILED' in s]
        require(not hits and len(failures)==1 and re.fullmatch(
            r".*FAILED \(remote: ['\"]?(?:partition (?:not found|does not exist)|no such partition|"
            r"getvar variable not found)[:. ]*['\"]?\)\s*",failures[0],re.I)
            and not re.search('disconnect|timeout|usb error|no devices',text,re.I),
            '无法判定是否已有单槽 ESP，停止刷入 TWRP')
        return 0
    require(rc==0 and len(hits)==1 and 'FAILED' not in text,'Fastboot 未确认 '+name)
    if name.startswith('partition-size:') or name in ('logical-block-size','max-download-size'):
        return int(hits[0],0)
    return hits[0]


class RecoveryBootloader:
    """This allowlist is deliberately independent of the ESP writer."""

    def __init__(self,serial=None):
        self.serial = fb.identify()
        require(serial is None or self.serial==serial,'Bootloader Fastboot 设备与原机不符')

    def _send(self,*args):
        require((len(args)==2 and args[0]=='getvar' and args[1] in FIELDS)
                or (len(args)==3 and args[0] in ('fetch','flash') and args[1]=='recovery_a'
                    and isinstance(args[2],Path) and args[2].name==('recovery.img' if args[0]=='flash' else 'read.img'))
                or args==('reboot','recovery'), 'TWRP 准备只允许读取状态、备份或刷入 recovery_a、重启到 Recovery')
        if args[0]=='flash':
            require(not args[2].is_symlink() and digest(args[2])==IMAGE_SHA, '刷入前 TWRP 镜像变化')
        result = subprocess.run([fb.TOOL,'-s',self.serial,*args],stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                timeout=20 if args[0]=='getvar' else 360,
                                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return result.returncode,result.stdout.decode('utf8','replace').replace('\r','\n')

    def probe(self):
        require(fb.identify()==self.serial,'Fastboot 设备变化')
        fields = {}
        for key in FIELDS:
            value = fields[key] = _field(key,*self._send('getvar',key))
            if key in REQUIRED:
                require(value==REQUIRED[key],'Fastboot 条件不满足 '+key+'，仅支持 Bootloader 已解锁的 TB710FU A 槽')
        require(fields['max-download-size']>=SIZE,'Recovery 超出 Fastboot 下载上限')
        require(fields['partition-size:esp']==0,
                '已存在 ESP，禁止覆盖 recovery_a。单槽 UEFI 复用了 boot_a，无法依靠此镜像独立启动。请使用 Android root')
        require(fb.identify()==self.serial,'检测期间设备变化')
        return fields

    def fetch(self,path):
        require(not path.exists(),'临时读取目标已存在')
        rc,out = self._send('fetch','recovery_a',path)
        length = path.stat().st_size if path.is_file() else 0
        if rc and not length and fb.UNSUPPORTED.search(out) and not re.search(
                r'usb error|disconnect|timeout|no devices|read failed|write failed',out,re.I):
            path.unlink(missing_ok=True)
            return False
        require(rc==0 and length==SIZE and not path.is_symlink(),'读取 recovery_a 失败或回读不完整，停止')
        return True

    def flash(self,path):
        require(fb.identify()==self.serial and digest(path)==IMAGE_SHA,'准备刷入时设备或 TWRP 变化')
        rc,out = self._send('flash','recovery_a',path)
        require(rc==0 and 'FAILED' not in out and
                all(len(re.findall('^'+verb+r" 'recovery_a'[^\n]*\bOKAY\b",out,re.M))==1
                    for verb in ('Sending','Writing')) and not re.search(r"Writing '(?!recovery_a')",out),
                '未确认 recovery_a 写入结果，保留当前模式和备份，勿重复写入或重启')

    def reboot_recovery(self):
        require(fb.identify()==self.serial,'重启前设备发生变化')
        rc,out = self._send('reboot','recovery')
        require(rc==0 and 'OKAY' in out and 'FAILED' not in out,
                '未确认已重启到 Recovery。请手动进入 TWRP 后直接检测，勿重复刷入')


def _wait(serial, *, recovery):
    deadline = time.monotonic()+(180 if recovery else 90)
    last = ''
    while time.monotonic()<deadline:
        time.sleep(2)
        try:
            return Device(serial,twrp=True) if recovery else RecoveryBootloader(serial)
        except LockedDevice:
            raise
        except (ValueError,subprocess.SubprocessError) as exc:
            last = str(exc)
            if any(s in last for s in ('核心表','序列号','原机不符','型号','不是 A 槽','不是 UID','多台')):
                raise
    hint = ('等待 TWRP 超时，请在主界面选择 TWRP 检测，无需重刷。' if recovery else
            '等待 Bootloader Fastboot 超时，未刷入。请手动进入后以 Fastboot 起步。')
    raise ValueError(hint+last)


def _save(path,data):
    with path.open('x',encoding='utf8') as f:
        json.dump(data,f,indent=2,ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())


def prepare(serial=None, *, apply=False, from_android=False, confirm=None, log=print, base=jobs.BACKUPS):
    """Explicit bootstrap only. Success returns a verified Device, never starts an ESP job."""
    payload = image()
    base = Path(base)
    if from_android:
        adb = android_start(serial)
        serial = adb[-1]
    else:
        device = RecoveryBootloader(serial)
        serial = device.serial
    require(not jobs.pending(serial,base),'发现中断任务，请先继续原任务')
    with jobs.device_lock(serial), tempfile.TemporaryDirectory(dir=base.parent) as tmp:
        require(not jobs.pending(serial,base),'有未完成的安装任务，停止')
        require(shutil.disk_usage(tmp).free>=4*SIZE,'电脑剩余空间不足 400 MiB')
        if from_android:
            if not apply:
                log('已在 Android 核对机型、A 槽和解锁状态。只读模式不会重启，分区与容量将在 Fastboot 核对')
                return None
            require(confirm and confirm('仅重启到 Bootloader Fastboot 做预检。刷入 TWRP 前会单独确认。',serial),
                    '已取消，未重启')
            require(android_start(serial)==adb,'重启前设备变化')
            run(*adb,'reboot','bootloader',timeout=30)
            device = _wait(serial,recovery=False)
        state = device.probe()
        log('已解锁的 TB710FU · '+serial+' · Fastboot A 槽 · recovery_a 100 MiB · 未发现 ESP')
        work = Path(tmp)
        read = work/'read.img'
        live = device.fetch(read)
        before = digest(read) if live else None
        write = before!=IMAGE_SHA
        if live:
            read.rename(work/'recovery-before.img')
        note = ('可备份原始 recovery_a。' if live else
                '设备不支持 Fastboot 回读，无法自动备份。请确认自己已有同版原始 Recovery 和恢复方法。')
        log(note)
        if not write:
            log('recovery_a 已是目标版本，不再刷入')
        if not apply:
            log('只读预检完成。未写入、重启或读取核心表')
            return None
        message = ('将永久覆盖 recovery_a，刷入 WASDDestroy TWRP v1.0.0。\n'+note if write else
                   '已是对应的 TWRP v1.0.0，跳过刷入。')
        message += ('\n之后重启至 TWRP，读取本机 FDT。该版本提供直接 root 的 ADB，请只接可信电脑。'
                    '\n保持 A 槽，不改 boot、vbmeta、GPT 或用户数据，不自动安装 macOS。'
                    '\n镜像 SHA-256\n'+IMAGE_SHA)
        require(confirm and confirm(message,serial),'已取消，没有刷写 Recovery')
        require(device.probe()==state,'确认期间设备有变化')
        if live:
            require(device.fetch(read) and digest(read)==before,'确认期间 recovery_a 内容变化')
            read.unlink()
        now = datetime.now(timezone.utc)
        folder = base/serial/('twrp-'+now.strftime('%Y%m%d-%H%M%S-%f'))
        folder.mkdir(parents=True,exist_ok=False)
        if live:
            saved = folder/'recovery-before.img'
            (work/saved.name).rename(saved)
            require(digest(saved)==before,'Recovery 原件备份校验失败')
        _save(folder/'request.json',dict(timestamp=now.isoformat(),device_sha256=sha(serial.encode()),
              partition='recovery_a',previous=before,source=IMAGE_SHA,write=write,state=state))
        log('TWRP 操作记录 '+str(folder))
        if write:
            path = work/'recovery.img'
            path.write_bytes(payload)
            require(device.probe()==state,'写入前设备状态有变化')
            device.flash(path)
            require(device.probe()==state,'刷入后设备状态变化，保留 Fastboot 检查')
            if live:
                require(device.fetch(read) and digest(read)==IMAGE_SHA,'刷入后 recovery_a 回读异常，保留 Fastboot 检查')
        _save(folder/'fastboot.json',dict(written=write,readback=live,sha256=IMAGE_SHA))
        log('正在重启到 TWRP。请停留在主界面，工具将自动重新核对本机与核心表')
        device.reboot_recovery()
        d = _wait(serial,recovery=True)
        flags = d.status()
        require(flags['active'] and flags['successful'] and not flags['unbootable'],'进入 TWRP 后 A 槽状态不符')
        node = d.part('recovery_a')
        require(d.hash_blocks(node,0,SIZE//BLOCK)==IMAGE_SHA,'TWRP 内 recovery_a 全文回读不匹配，停止')
        hw = d.hardware()
        _save(folder/'verified.json',dict(recovery_a=IMAGE_SHA,ram_gib=hw.ram_gib,mpidrs=list(hw.mpidrs),
                                          fdt_sha256=hw.fdt_sha256))
        log('同机 recovery_a 回读通过。TWRP 已读取实时核心表 '+format_mpidrs(hw.mpidrs)+'。未开始双系统安装')
        return d
