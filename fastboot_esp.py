"""Existing, same-device ESP maintenance only. There is no boot, slot or partitioning command."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import bootchain
import espfs
import firmware
from gpt import ESP_MIN, ESP_MAX
from hardware_profile import inspect_adt, format_mpidrs, validate_mpidrs
import jobs
from layout import BLOCK, GIB, MIB, ROOT_BYTES, GUARD, digest, identity, require, window, verify_data, data_range
from offline import patch_esp
from personalize import ADT, CONFIG, SEED, config_info
from rootfs import sha
from transport import BASE, SERIAL, Device

TOOL = BASE/'bin/windows/fastboot.exe'
TOOL_SHA = 'b2d9cbff4ce9ae7eb448cfc831bafc867935f50f5be38f8f81057fd7eb3b8d86'
REQUIRED = {'product':'topaz_prc_wifi','current-slot':'a','unlocked':'yes','is-userspace':'no',
            'slot-successful:a':'yes','slot-unbootable:a':'no','battery-soc-ok':'yes',
            'logical-block-size':BLOCK,'partition-size:boot_a':96*MIB,'partition-type:esp':'raw'}
SIZES = ('partition-size:userdata','partition-size:unixnu','partition-size:esp')
FIELDS = (*REQUIRED,*SIZES,'max-download-size')
UNSUPPORTED = re.compile(r'unknown command|not supported|not support fetch|unsupported|'
                         r'unable to get max-fetch-size|cannot fetch.*max-fetch-size',re.I)


def validate(values):
    for k,v in REQUIRED.items():
        require(values.get(k)==v, 'Fastboot 条件不满足 '+k+'，需要已解锁的 TB710FU，A 槽活动且已确认')
    size = values[SIZES[-1]]
    require(all(0<values[k]<=1024*GIB and values[k]%BLOCK==0 for k in SIZES)
            and ESP_MIN*MIB<=size<=ESP_MAX*MIB and values['max-download-size']>=size,
            '分区大小异常或大于本机 Fastboot 单次下载上限，请在 ADB 模式下更新')
    return values


def identify():
    require(TOOL.is_file() and not TOOL.is_symlink() and digest(TOOL)==TOOL_SHA, 'Fastboot 工具版本或摘要不符')
    result = subprocess.run([TOOL,'devices'],capture_output=True,text=True,timeout=12,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    rows = [s.split() for s in result.stdout.splitlines() if s.strip()]
    require(not result.returncode and len(rows)==1 and rows[0][1:]==['fastboot']
            and SERIAL.fullmatch(rows[0][0]), '请只连接一台处于 Bootloader Fastboot 的 TB710FU')
    return rows[0][0]


class Fastboot:
    def __init__(self, expected=None):
        self.serial = identify()
        require(not expected or expected==self.serial,'设备与指定序列号不同')

    def _send(self,*args):
        require((len(args)==2 and args[0]=='getvar' and args[1] in FIELDS) or
                (len(args)==3 and args[0] in ('fetch','flash') and args[1]=='esp'
                 and isinstance(args[2],Path) and args[2].name==('esp.img' if args[0]=='flash' else 'read.img')),
                '仅允许查询本机状态、读取或更新 ESP')
        cmd = [TOOL,'-s',self.serial,*args]
        result = subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                timeout=20 if args[0]=='getvar' else 360,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return result.returncode,result.stdout.decode('utf8','replace').replace('\r','\n')

    def probe(self):
        require(identify()==self.serial,'Fastboot 设备变化')
        fields = {}
        for key in FIELDS:
            rc,out = self._send('getvar',key)
            hits = re.findall(r'^(?:\(bootloader\)\s*)?'+re.escape(key)+r':\s*(\S+)',out,re.M)
            require(rc==0 and len(hits)==1,'无法确认 Fastboot 参数 '+key)
            numeric = key in SIZES or key=='max-download-size' or isinstance(REQUIRED.get(key),int)
            fields[key] = int(hits[0],0) if numeric else hits[0]
        require(identify()==self.serial,'检测期间设备变化')
        return validate(fields)

    def fetch(self,path,size):
        require(not path.exists(),'临时读取目标已存在')
        rc,out = self._send('fetch','esp',path)
        length = path.stat().st_size if path.is_file() else 0
        if rc and not length and UNSUPPORTED.search(out):
            path.unlink(missing_ok=True)
            return False
        require(rc==0 and length==size, '读取 ESP 失败或长度不符，禁止使用不完整备份')
        return True

    def flash(self,image,expected,*,binding=None):
        require(binding and binding[0]==self.serial, '没有同机 ADB 实时核心表，禁止 Fastboot 写入')
        check_cores(image,binding[1])
        require(identify()==self.serial and digest(image)==expected,'写入前设备或 ESP 文件变化')
        rc,out = self._send('flash','esp',image)
        ok = all(re.search(r"^"+v+r" 'esp'[^\n]*\bOKAY\b",out,re.M) for v in ('Sending','Writing'))
        require(rc==0 and ok and not re.search(r"Writing '(?!esp')",out),
                '未确认 ESP 写入成功。保留当前模式和备份，勿重复写入或重启')
        return sha(out.replace(self.serial,'[device]').encode('utf8'))


def check_cores(path,hw):
    require(re.fullmatch(r'[a-f0-9]{64}',hw.fdt_sha256) and validate_mpidrs(hw.mpidrs)==hw.mpidrs,
            '缺少有效 ADB 实时核心表，已停止写入')
    with espfs.volume(path) as v:
        adt = inspect_adt(v.read(ADT))
        require((adt['ram_gib'],adt['mpidrs'])==(hw.ram_gib,hw.mpidrs),
                'ESP 设备树与 ADB 实时核心表或内存规格不符')


def maintain(serial=None, *, apply=False, twrp=False, source=None, backup=None, confirm=None, log=print, **kwargs):
    """Apply starts on a verified, explicitly selected ADB transport. An ESP copy, a receipt or manual MPIDRs cannot grant write access."""
    if not apply:
        return update(Fastboot(serial),source=source,backup=backup,log=log,**kwargs)
    android = Device(serial,twrp=twrp)
    serial = android.serial
    require(not jobs.pending(serial), '请先完成本机中断任务')
    with tempfile.TemporaryDirectory(dir=BASE,prefix='esp-check-') as tmp:
        with jobs.device_lock(serial):
            hw = android.hardware()
            g = android.snapshot()
            require(g.mac and g.esp,'Fastboot 仅维护已有的双系统 ESP')
            android.preflight(g,g)
            resident_fd = bootchain.resident(android.read_part('boot_a'),hw.ram_gib)
            require(shutil.disk_usage(tmp).free>=4*g.esp.size+64*MIB,'电脑空间不足，无法暂存 ESP')
            path = Path(tmp)/'android.img'
            log('已读取 ADB 实时核心表 '+format_mpidrs(hw.mpidrs)+'，正在回读本机 ESP')
            android.dump(android.part('esp',g.esp,idle=True),0,g.esp.blocks,path)
            check_cores(path,hw)
            with espfs.volume(path) as vol:
                firmware.android_handoff(vol.read(firmware.ANDROID,firmware.ANDROID_LIMIT),resident_fd)
                seed = vol.read(SEED)
                reserve = config_info(vol.read(CONFIG))[1]
                pos,_ = data_range(g.mac,identity(seed)[0]//BLOCK,reserve)
                header = android.read(pos-g.mac.first,1,android.part('unixnu',g.mac,idle=True))
                verify_data(header,seed,g.mac,reserve,g.mac,reserve)
            before = digest(path)
            if source:
                require(digest(Path(source))==before,'指定副本与 ADB 读取的 ESP 不一致')
            require(android.hardware()==hw and android.snapshot().writes()==g.writes(),
                    '切换模式前设备或 GPT 已变化')
            android.unlocked()
            binding = (serial,hw,(g.user.size,g.mac.size,g.esp.size),before)
        require(confirm and confirm('已通过 ADB 核对本机核心表和 ESP。请手动进入同一台平板的 '
                                    'Bootloader Fastboot，进入后再输入序列号继续预检。此步不会写入。',serial),
                '已取消切换，未写设备')
        return update(Fastboot(serial),source=path,binding=binding,apply=True,confirm=confirm,log=log,**kwargs)


def check_source(path,state):
    require(path.stat().st_size==state['partition-size:esp'], 'ESP 副本大小与设备不符')
    with espfs.volume(path) as v:
        ram = inspect_adt(v.read(ADT))['ram_gib']
        pages = identity(v.read(SEED))[0]//BLOCK
        reserve = config_info(v.read(CONFIG))[1]
        require((window(pages)+GUARD)*BLOCK+ROOT_BYTES+reserve*MIB<=state['partition-size:unixnu'],
                'Data 种子容量与本机 unixnu 不符')
        return ram,sha(v.read(SEED)),sha(v.read(firmware.ANDROID))


def recent_source(folder,serial_hash,expected,timestamp,history=None):
    """Do not silently overwrite a newer menu when the device cannot return its ESP."""
    stamp = datetime.fromisoformat(timestamp)
    require(stamp.tzinfo is not None, '需要带时区的写入记录')
    # Consult the chosen receipt collection, not unrelated workspace directories.
    records = list(folder.parent.glob('live*/flash-request.json')) if folder.name.startswith('live') else []
    if history is not None:
        records.extend(history.glob('fastboot-*/flash-request.json'))
        records.extend(history.glob('esp-*/state.json'))
    for path in records:
        if path.parent.resolve()==folder.resolve() or path.stat().st_size>2*MIB:
            continue
        other = json.loads(path.read_bytes())
        if path.name=='state.json':
            if (sha(other['serial'].encode())!=serial_hash or other.get('phase')!='done' or
                    not other.get('hashes',{}).get('esp-new.img')):
                continue
            when,checksum = other['completed'],other['hashes']['esp-new.img']
        else:
            if other.get('device_sha256')!=serial_hash or other.get('partition')!='esp':
                continue
            when,checksum = other.get('timestamp') or other.get('time'),other.get('sha256')
        # Earlier releases used local wall time under "time" without an offset.
        require(when and (checksum==expected or datetime.fromisoformat(when).astimezone()<stamp),
                '发现同机更新的 ESP 写入记录，请选择最后一次写入后的底稿和回执，或从 ADB 重新读取。'+str(path.parent))


def receipt(folder,source,serial,state,history=None):
    """Accept a prior successful transfer or the finished Android transaction on this same device."""
    require(folder,'本机不支持完整回读。请选择同机上次写入回执目录和配套的原始 ESP')
    folder = Path(folder)
    if (folder/'state.json').is_file():
        prior = jobs.Job.open(folder)
        g = prior.plan.after
        require(prior.s['phase']=='done' and prior.s['serial']==serial and
                [g.user.size,g.mac.size,g.esp.size]==[state[k] for k in SIZES] and
                'android_sha256' in prior.s, '备份任务与接入设备不一致')
        expected = prior.s['hashes']['esp-new.img']
        default = folder/'esp-new.img'
        timestamp = prior.s['completed']
    else:
        req, result = [json.loads((folder/('flash-'+k+'.json')).read_bytes()) for k in ('request','result')]
        expected = req['sha256']
        require(req['partition']=='esp' and req['device_sha256']==sha(serial.encode()) and
                expected==result['sha256'] and result['esp_send_and_write'] is True and
                result['fastboot_exit_code']==0, '没有同一台设备的成功写入回执')
        for entry in (req['before'], result['after']):
            require(all(entry[k]==state[k] for k in (*REQUIRED,*SIZES)), '回执与当前设备、槽位或容量不符')
        default = folder/'updated/esp.img'
        timestamp = req.get('timestamp') or req.get('time')
        require(timestamp, '旧回执缺少可核对的时间')
        timestamp = datetime.fromisoformat(timestamp).astimezone().isoformat()
    recent_source(folder,sha(serial.encode()),expected,timestamp,history)
    path = Path(source) if source else default
    require(path.is_file() and not path.is_symlink() and digest(path)==expected,
            'ESP 与上一次写入摘要不符。外部回执需同时指定对应的完整 ESP 镜像')
    return path,expected


def _save(path,record):
    with path.open('x',encoding='utf8') as f:
        json.dump(record,f,indent=2,ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())


def update(device, *, source=None, backup=None, kernel=False, kernel_only=False, apply=False, confirm=None,
           log=print, backup_base=jobs.BACKUPS, binding=None):
    """On devices without fetch, never infer live contents or claim a successful readback."""
    serial = device.serial
    require(not apply or (binding and binding[0]==serial and source),
            '请从 Android root 或 TWRP 启动 Fastboot 维护，未检测到实时核心表，禁止刷机')
    base = Path(backup_base)
    require(SERIAL.fullmatch(serial) and not jobs.pending(serial,base),
            '存在未完成的安装或维护任务，请先完成该任务')
    with jobs.device_lock(serial), tempfile.TemporaryDirectory(dir=base.parent) as tmp:
        state = device.probe()
        size = state['partition-size:esp']
        if apply:
            require(tuple(state[k] for k in SIZES)==binding[2] and digest(Path(source))==binding[3],
                    'Fastboot 与 ADB 的分区容量或底稿不一致')
        require(shutil.disk_usage(tmp).free>=3*size+64*MIB, '电脑剩余空间不足，需要保留原件和回读副本')
        folder = Path(tmp)/'prepared'
        folder.mkdir()
        saved = folder/'esp-before.img'
        read = Path(tmp)/'read.img'
        live = device.fetch(read,size)
        if live:
            read.rename(saved)
            before = digest(saved)
            if source:
                require(digest(Path(source))==before,'提供的副本与设备当前 ESP 不同')
            log('已回读整张 ESP，并将以当前分区内容为准')
        elif apply:
            before = binding[3]
            shutil.copyfile(source,saved)
            require(digest(saved)==before,'ADB ESP 临时副本已变化')
            log('当前 Fastboot 不支持回读，使用刚才在 ADB 读取并校验的同机原件')
        else:
            path,before = receipt(backup,source,serial,state,base/serial)
            shutil.copyfile(path,saved)
            require(digest(saved)==before,'复制 ESP 期间文件发生变化')
            log('设备不支持完整回读。只核对了本机上一次发送的镜像、序列号摘要与分区容量。')
        if apply:
            check_cores(saved,binding[1])
        ram,seed,android = check_source(saved,state)
        log(f'Fastboot  ·  {serial}  ·  A 槽  ·  {ram} GiB  ·  ESP {size/MIB:.0f} MiB')
        updated = folder/'updated'
        result = patch_esp(saved,updated,ram,kernel=kernel,kernel_only=kernel_only)
        image = updated/'esp.img'
        require(result['source_sha256']==before and check_source(image,state)==(ram,seed,android),
                'ESP 更新改变了硬件规格、Data 身份或 Android 内核')
        result.update(source_readback=live, written=False, full_readback=False)
        log('ESP 底稿 '+before[:16]+' → '+result['sha256'][:16])
        if before==result['sha256']:
            log('ESP 底稿与目标内容一致，未写设备')
            return result
        names = '、'.join(Path(p).name for p in result['changed'])
        log('更新文件  '+names)
        if not apply:
            log('只读预检完成，未写设备')
            return result
        check_cores(image,binding[1])
        note = '已回读当前分区。' if live else 'Fastboot 不支持回读。确认自本次 ADB 检测以来未改动 ESP。'
        message = f'仅更新本机 {size/MIB:.0f} MiB 的 esp 分区。保持 A 槽，不重启。\n更新文件  {names}\n{note}\n目标 SHA-256\n'+result['sha256']
        require(confirm and confirm(message,serial), '已取消，未写设备')
        require(device.probe()==state and digest(saved)==before, '确认期间设备或备份发生变化')
        if live:
            require(device.fetch(read,size) and digest(read)==before, '确认期间 ESP 发生变化')
            read.unlink()
        else:
            require(digest(Path(source))==binding[3], '确认期间 ADB ESP 底稿变化')
        now = datetime.now(timezone.utc)
        dest = base/serial/('fastboot-'+now.strftime('%Y%m%d-%H%M%S-%f'))
        dest.parent.mkdir(parents=True,exist_ok=True)
        folder.rename(dest)
        log('备份与写入回执目录 '+str(dest))
        data = dict(timestamp=now.isoformat(),device_sha256=sha(serial.encode()),partition='esp',before=state,
                    sha256=result['sha256'],previous_sha256=before,source_readback=live)
        _save(dest/'flash-request.json',data)
        transcript = device.flash(dest/'updated/esp.img',result['sha256'],binding=binding)
        after = device.probe()
        require(after==state,'ESP 发送后设备状态有变化，保留当前模式并核对')
        if live:
            require(device.fetch(read,size) and digest(read)==result['sha256'],'ESP 写后回读未确认，保持 Fastboot')
        record = dict(timestamp=datetime.now(timezone.utc).isoformat(),sha256=result['sha256'],after=after,
                      esp_send_and_write=True,fastboot_exit_code=0,full_readback=live,transcript_sha256=transcript)
        _save(dest/'flash-result.json',record)
        log('ESP 写后全文回读通过，设备保持 Fastboot' if live else
            'Fastboot 已确认发送和写入，设备不支持全文回读。未重启或切槽。')
        result.update(written=True,full_readback=live,backup=str(dest))
        return result
