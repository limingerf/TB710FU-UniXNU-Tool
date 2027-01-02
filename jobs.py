"""Bounded, resumable Android transactions. All payloads must already have passed preflight."""
from datetime import datetime
from contextlib import contextmanager
import tempfile
import json
import os
from pathlib import Path
import struct
import time

import edl
import enrollment
from gpt import GPT, Plan
from layout import BLOCK, MIB, ROOT_BYTES, ROOT_SHA, digest, require
from rootfs import Root, sha
from transport import BASE, DISK, SERIAL, SIZES, f2fs_uuid

BACKUPS = BASE/'backups'
PHASES = ('gpt', 'remap', 'edl', 'edl-writing', 'android', 'root', 'data', 'esp', 'boot', 'verify', 'done')
ACTIONS = ('install','migrate','partition','update-uefi','update-kernel','restore-esp')


@contextmanager
def device_lock(serial):
    # One lock shared across independent copies of the toolbox. The OS releases it on a crash.
    require(SERIAL.fullmatch(serial), '非法设备序列号')
    name = 'tb710fu-esp-'+sha(serial.encode())[:20]+'.lock'
    with (Path(tempfile.gettempdir())/name).open('a+b') as f:
        try:
            if os.name == 'nt':
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError('另一窗口正在操作此设备，请等待它结束') from error
        try:
            yield
        finally:
            if os.name == 'nt':
                f.seek(0)
                msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else:
                fcntl.flock(f,fcntl.LOCK_UN)


def interrupted_chunk(current, before, target):
    """An in-flight dd may have stored a 4 KiB aligned prefix of the new data."""
    if not (len(current)==len(before)==len(target) and len(current)%BLOCK==0):
        return False
    suffix = False
    for pos in range(0,len(current),BLOCK):
        part = current[pos:pos+BLOCK]
        if not suffix and part==target[pos:pos+BLOCK]:
            continue
        if part!=before[pos:pos+BLOCK]:
            return False
        suffix = True
    return True


def pending(serial, base=BACKUPS):
    require(SERIAL.fullmatch(serial), '无效设备标识')
    found = []
    for path in (base/serial).glob('esp-*/state.json'):
        record = json.loads(path.read_bytes())
        if record['phase'] not in ('ready','staging','done'):
            found.append(path.parent)
    require(len(found) <= 1, '有多份未完成记录，请核对备份目录')
    return found[0] if found else None


def layout_check(old, new, options):
    """Recompute all allowed edits. Newly allocated GUIDs may differ, existing ones may not."""
    expected = old.propose(options['gib'],options['mode'],options['esp_mib'],old_reserve=options['old_reserve'])
    require(expected.reserve_mib == options['reserve'] and expected.after.parts.keys() == new.parts.keys()
            and new.total == old.total and new.guid == old.guid, '保存的分区方案不符合当前设备')
    changes = {}
    for name, part in expected.after.parts.items():
        actual = new.parts[name]
        if name in old.parts:
            require(part == actual, '已有分区边界或标识被修改 '+name)
        else:
            require((part.number,part.first,part.last,part.kind,part.flags) ==
                    (actual.number,actual.first,actual.last,actual.kind,actual.flags), '新分区布局不符')
        if old.parts.get(name) != actual:
            changes[name] = actual
    require(old._edit(changes).raw == new.raw, '备份中的 GPT 存在额外变化')
    return Plan(old,new,expected.mode,expected.reserve_mib)


class Job:
    def __init__(self, folder, state, plan, log):
        self.folder, self.s, self.plan, self.log = folder, state, plan, log
        self.root = None

    @classmethod
    def new(cls, folder, device, hw, action, plan, options, log):
        require(action in ACTIONS and SERIAL.fullmatch(device.serial), '任务或设备标识错误')
        folder.mkdir(parents=True, exist_ok=False)
        state = dict(version=3, twrp=getattr(device,'twrp',False), serial=device.serial, ram=hw.ram_gib, cpus=list(hw.mpidrs),
                     fdt_sha256=hw.fdt_sha256,
                     total=plan.before.total, action=action, phase='staging', hashes={},
                     options=options, root_write=False, chunk_mib=64)
        job = cls(folder,state,plan,log)
        for prefix, table in [('before',plan.before),('after',plan.after)]:
            for side, data in zip(('main','backup'),table.raw):
                job.put(f'{prefix}-{side}.bin', data)
        return job

    @classmethod
    def open(cls, directory, log=print):
        folder = Path(directory)
        state = json.loads((folder/'state.json').read_bytes())
        require(((state['version']==3 and type(state.get('twrp')) is bool)
                 or (state['version'] in (1,2) and state['phase']=='done'))
                and state['action'] in ACTIONS and state['phase'] in PHASES,
                '任务不完整或版本不匹配。旧版未完成任务请用原版核对，禁止跨版本续写')
        job = cls(folder,state,None,log)
        job.verify_files()
        old,new = [GPT(state['total'],*(job.get(f'{prefix}-{side}.bin') for side in ('main','backup')))
                   for prefix in ('before','after')]
        job.plan = layout_check(old,new,state['options'])
        return job

    def record(self, phase):
        self.s['phase'] = phase
        tmp = self.folder/'state.tmp'
        with tmp.open('w',encoding='utf8') as f:
            json.dump(self.s,f,ensure_ascii=False,indent=2)
            f.flush()
            os.fsync(f.fileno())
        # Windows indexing/scanners can briefly hold the previous file without DELETE sharing.
        for delay in (0.05,0.1,0.2,0.4,0.8,1.6,None):
            try:
                tmp.replace(self.folder/'state.json')
                break
            except OSError as exc:
                if delay is None or getattr(exc,'winerror',None) not in (5,32,33):
                    raise
                time.sleep(delay)

    def put(self, name, data):
        with (self.folder/name).open('xb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        self.s['hashes'][name] = sha(data)

    def track(self, name):
        self.s['hashes'][name] = digest(self.folder/name)

    def get(self, name):
        data = (self.folder/name).read_bytes()
        require(sha(data)==self.s['hashes'][name], '任务文件损坏 '+name)
        return data

    def verify_files(self):
        for name,checksum in self.s['hashes'].items():
            require(Path(name).name == name and not (self.folder/name).is_symlink()
                    and digest(self.folder/name) == checksum, '备份校验失败 '+name)

    def bind(self, d):
        require(self.s['serial'] == d.serial and self.s['total'] == d.total, '设备与备份不符')
        require(getattr(d,'twrp',False)==self.s['twrp'], '请使用创建任务时的连接方式继续，原方式为 '+
                ('TWRP' if self.s['twrp'] else 'Android root'))
        d.verify()
        hw = d.hardware()
        require(hw.fdt_sha256 and (hw.ram_gib,list(hw.mpidrs))==(self.s['ram'],self.s['cpus']),
                '本机核心表或内存与原任务不一致，已停止一键刷机')
        status = d.status()
        require(status['active'] and status['successful'] and not status['unbootable'], 'A 槽状态发生变化')

    def _gpt_state(self, d):
        """An interrupted table update must be an exact prefix of the saved write sequence."""
        old,new = self.plan.before, self.plan.after
        require(d.read(0,1)==old.raw[0][:BLOCK], '保护 MBR 已变化')
        pending = []
        for (pos, before),(newpos, after) in zip(old.writes(),new.writes()):
            require(pos == newpos and len(before)==len(after), 'GPT 位置变化')
            current = d.read(pos,len(before)//BLOCK)
            if current == before and before != after:
                pending.append((pos,after))
            else:
                require(current == after and (not pending or before == after),
                        'GPT 不是可识别的写入中断状态，禁止自动修复')
        return pending

    def _partition(self, d):
        p = self.plan
        require(not p.formats_android, '禁止在 Android 运行时调整 userdata 边界')
        remaining = self._gpt_state(d)
        if remaining:
            require(p.changed and self.s['phase']=='gpt', '磁盘恢复到了其他版本')
            d.preflight(p.before,p.after,recovery=True)
            self.log('写入 GPT，依次核对备份表、备份头、主表和主头')
            with d.writer(self.folder,p.after,gpt_only=True) as write:
                for pos,blob in remaining:
                    write('gpt',pos,blob)
        require(d.snapshot().writes() == p.after.writes(), 'GPT 写后未通过主备校验')
        if self.s['phase']=='gpt':
            self.record('remap')
        if self.s['phase']=='remap':
            if p.changed:
                # If a reboot reply is lost, the next invocation verifies mappings, never reboots again.
                auto = self.s['options']['reboot'] and not self.s.get('remap_started')
                self.s['remap_started'] = True
                self.record('remap')
                d = d.remap(p.after,auto,self.log)
                self.bind(d)
                self._check_original(d)
            self.record('root')
        return d

    def _check_layout(self, d):
        g = self.plan.after
        require(d.snapshot().writes() == g.writes(), '实际 GPT 与确认方案不符，已停止')
        d.preflight(g,g)

    def _rebuild(self,d):
        s,p = self.s,self.plan
        require(p.formats_android and p.mode=='rebuild' and s['action'] in ('partition','install'),
                '9008 只用于已确认的重建任务')
        if s['phase']=='edl':
            d.preflight(p.before,p.after)
            require(d.snapshot().raw==p.before.raw and f2fs_uuid(d,p.before)==s['old_uuid']
                    and d.factory_id(p.before)==s['unit_record'],
                    '重建前设备、GPT 或 Android 文件系统变化')
            with d.edl_session(p,s['unit_record'],self.log) as channel:
                edl.rebuild(channel,p,s['unit_record'],self.record,self.log)
            d = d.wait_return(p.after,self.log,reset=True)
        # A lost response is resolved only from the new Android mapping. Do not repeat a wipe.
        require(s['phase'] in ('android','edl-writing'), '9008 检查点不匹配')
        self.bind(d)
        self._check_layout(d)
        self._check_original(d)
        require(d.factory_id(p.after)==s['unit_record'], 'Android 重启后出厂设备标识不符')
        new_id = f2fs_uuid(d,p.after)
        require(new_id and new_id!=s['old_uuid'],
                '尚未验证新 Android F2FS 双超级块和 UUID。禁止自动重复清空，请核对重建结果')
        s['formatted_uuid'] = new_id
        self.record('root')
        return d

    def _check_original(self, d):
        phase = self.s['phase']
        if 'data-preserve.bin' in self.s['hashes'] and phase in ('ready','gpt'):
            old = self.plan.before.mac
            # The kernel may already have loaded the new, shorter partition on resume.
            require(d.read(old.first+self.s['data_offset'],1,DISK)==self.get('data-preserve.bin'),
                    '原始持久化 Data 在确认期间发生变化')
        valid_boot = {self.s['boot_before']}
        if phase in ('boot','verify') and 'boot-new.img' in self.s['hashes']:
            valid_boot.add(self.s['hashes']['boot-new.img'])
        require(d.hash_blocks(d.part('boot_a'),0,SIZES['boot_a']//BLOCK) in valid_boot,
                'boot_a 与原件及计划结果不符，请勿重启，请核对备份')
        if 'boot-new.img' in self.s['hashes']:
            for name in ('vbmeta_a','init_boot_a','vendor_boot_a','dtbo_a'):
                require(d.hash_blocks(d.part(name),0,SIZES[name]//BLOCK)==self.s['hashes'][name+'.img'],
                        'Android 启动链在备份后变化 '+name)
        if phase in PHASES[:PHASES.index('esp')] and 'esp-before.img' in self.s['hashes']:
            part = self.plan.before.esp
            require(d.hash_blocks(d.part('esp',part),0,part.blocks) == self.s['hashes']['esp-before.img'],
                    'ESP 已在其他会话中更新，请重新制定计划')

    def _write_root(self, d):
        g, s = self.plan.after, self.s
        if s['root_write']:
            require(self.root and self.root.hashes, '需要重新核验根镜像')
            dev = d.part('unixnu',g.mac,idle=True)
            self.log('分块安装已验证的根镜像，匹配的块会跳过')
            with d.writer(self.folder,g) as write:
                for pos, data, expected in self.root.checked_chunks():
                    offset = pos//BLOCK
                    if d.hash_blocks(dev,offset,len(data)//BLOCK) != expected:
                        write('unixnu',offset,data)
                    self.log(f'根镜像 {(pos+len(data))/ROOT_BYTES:.1%}')
        if s['action'] in ('install','migrate'):
            require(d.hash_blocks(d.part('unixnu',g.mac),0,ROOT_BYTES//BLOCK)==ROOT_SHA,
                    'SHNGROOT 全分区镜像区域回读失败')
        self.record('data')

    def _pages(self, meta):
        s = self.s
        if enrollment.JOB_FILE not in s['hashes']:
            require('account' not in s and not any(meta[BLOCK:]), '任务缺少账户初始化页')
            return {}  # unmodified 1.0 jobs
        pages = enrollment.open_pages(meta,self.get(enrollment.JOB_FILE))
        require(len(pages) == 1 + int(s['pin_enabled']), '初始化页数不匹配')
        return {s['data_offset']+len(meta)//BLOCK+i:data for i,data in pages.items()}

    def _data(self, d):
        g,s = self.plan.after,self.s
        if 'data-new.bin' in s['hashes']:
            require(s['action']=='install','只允许在新装时初始化 Data')
            meta = self.get('data-new.bin')
            pos = s['data_offset']
            from gpt import capacity
            pages, expected = capacity(g.mac.blocks,self.plan.reserve_mib)
            require(pos == expected and struct.unpack_from('<Q',meta,16)[0] == pages
                    and len(meta)==(1+(pages+32767)//32768)*BLOCK, 'Data 定容与 GPT 不一致')
            path = d.part('unixnu',g.mac,idle=True)
            blocks = self._pages(meta)
            if d.read(pos,len(meta)//BLOCK,path) != meta or any(
                    d.read(i,1,path) != page for i,page in blocks.items()):
                self.log('初始化持久化 Data，最后写入有效头')
                with d.writer(self.folder,g) as write:
                    write('unixnu',pos,bytes(BLOCK))
                    for i,page in blocks.items():
                        write('unixnu',i,page)
                        require(d.read(i,1,path)==page,'账户或 OPD 页回读失败')
                    write('unixnu',pos+1,meta[BLOCK:])
                    write('unixnu',pos,meta[:BLOCK])
        elif s['action']=='partition' and self.plan.before.mac!=g.mac:
            with d.writer(self.folder,g) as write:
                write('unixnu',0,bytes(BLOCK))
                write('unixnu',s['data_offset'],bytes(BLOCK))
        self._verify_data(d)
        self.record('esp')

    def _verify_data(self,d):
        g,s = self.plan.after,self.s
        if 'data_offset' in s:
            for name in ('data-new.bin','data-preserve.bin'):
                if name in s['hashes']:
                    data = self.get(name)
                    require(d.read(s['data_offset'],len(data)//BLOCK,d.part('unixnu',g.mac))==data,
                            '持久化 Data 头或位图与计划不一致')
                    if name == 'data-new.bin':
                        for pos,page in self._pages(data).items():
                            require(d.read(pos,1,d.part('unixnu',g.mac))==page, '账户或 OPD 页与任务不一致')

    def _check_esp_resume(self,d):
        """Reject external edits before resuming an interrupted update of an existing ESP."""
        entry = self.plan.after.esp
        path = d.part('esp',entry,idle=True)
        chunk = self.s['chunk_mib']*MIB
        offsets = list(range(0,entry.size,chunk))
        unfinished = False
        with (self.folder/'esp-before.img').open('rb') as old, (self.folder/'esp-new.img').open('rb') as new:
            for pos in offsets[1:]+offsets[:1]:
                old.seek(pos)
                new.seek(pos)
                before, target = old.read(chunk),new.read(chunk)
                length = min(chunk,entry.size-pos)
                require(len(before)==len(target)==length,'ESP 备份长度异常')
                value = d.hash_blocks(path,pos//BLOCK,length//BLOCK)
                if value==sha(target) and (not unfinished or before==target):
                    continue
                if value!=sha(before):
                    require(not unfinished and interrupted_chunk(d.read(pos//BLOCK,length//BLOCK,path),before,target),
                            'ESP 出现计划外改动，已停止续写，请保留备份并核对当前分区')
                unfinished = True

    def _flash_image(self, d, name, artifact):
        g = self.plan.after
        blob = self.folder/artifact
        expected = self.s['hashes'][artifact]
        is_boot = name == 'boot_a'
        entry = None if is_boot else g.esp
        size = SIZES['boot_a'] if is_boot else entry.size
        require(blob.stat().st_size == size and digest(blob) == expected, '待写镜像大小或校验错误 '+name)
        path = d.part(name,entry,idle=True)
        if d.hash_blocks(path,0,size//BLOCK) == expected:
            self.log(name+' 已匹配，跳过写入')
            return
        # Keep the old ESP BPB and FAT until all tail chunks are on disk. Boot is published last.
        chunk = size if is_boot else self.s['chunk_mib']*MIB
        require(d.tmp_free()*MIB >= chunk+16*MIB, 'Android 内存盘空间不足，请释放空间后继续任务')
        with blob.open('rb') as f, d.writer(self.folder,g,boot=is_boot) as write:
            offsets = list(range(0,size,chunk))
            for i, start in enumerate(offsets[1:]+offsets[:1],1):
                f.seek(start)
                data = f.read(min(chunk,size-start))
                require(len(data) == min(chunk,size-start), '读取本地镜像中断')
                if d.hash_blocks(path,start//BLOCK,len(data)//BLOCK) != sha(data):
                    write(name,start//BLOCK,data)
                self.log(f'{name} {i}/{len(offsets)} 块已核对')
        require(d.hash_blocks(path,0,size//BLOCK)==expected, '整分区写后回读失败 '+name)

    def apply(self, d, *, resume=False):
        self.bind(d)
        self.verify_files()
        s,p = self.s,self.plan
        if resume:
            require(s['phase'] in PHASES[:-1], '当前任务无法继续')
        else:
            require(s['phase']=='ready' and d.snapshot().raw==p.before.raw,
                    '确认后 GPT 发生变化，请重新预检')
            d.preflight(p.before,p.after)
        if s['action'] in ('update-uefi','update-kernel','restore-esp'):
            require(not p.changed and not s['root_write'] and 'boot-new.img' not in s['hashes']
                    and 'data-new.bin' not in s['hashes'], 'ESP 维护任务包含计划外操作')
        require(not s['root_write'] or s['action']=='install', '非安装任务不能写入根镜像')
        require(not p.formats_android or s['action'] in ('partition','install'), '迁移或更新不能重建 Android')
        require(not p.formats_android or (s.get('old_uuid') and s.get('unit_record')),
                '重建前缺少原 F2FS 记录或同机标识')
        if s['phase'] in ('edl','edl-writing','android'):
            require(p.formats_android, '此任务不能进入 9008')
        if p.formats_android and s['phase'] in PHASES[PHASES.index('root'):]:
            require(s.get('formatted_uuid') and f2fs_uuid(d,p.after)==s['formatted_uuid']
                    and d.factory_id(p.after)==s['unit_record'], '重建后的文件系统或设备标识变化')
        if 'boot-new.img' in s['hashes']:
            require(s['action'] in ('install','migrate') and 'esp-new.img' in s['hashes'],
                    '未完成 ESP 准备，拒绝写入 boot_a')
        if 'data-new.bin' in s['hashes']:
            require(s['action'] == 'install', '非安装任务不得初始化 Data')
            self._pages(self.get('data-new.bin'))  # check DPAPI before any destructive step
        self._check_original(d)
        if resume and s['phase']=='esp' and {'esp-before.img','esp-new.img'}<=s['hashes'].keys():
            self._check_esp_resume(d)
        if not resume:
            self.record('edl' if p.formats_android else 'gpt')
        if s['phase'] in ('gpt','remap'):
            d = self._partition(d)
        elif s['phase'] in ('edl','edl-writing','android'):
            d = self._rebuild(d)
        self._check_layout(d)
        if s['phase']=='root':
            self._write_root(d)
        if s['phase']=='data':
            self._data(d)
        if s['phase']=='esp':
            self._check_layout(d)
            self._verify_data(d)
            if 'esp-new.img' in s['hashes']:
                self._flash_image(d,'esp','esp-new.img')
            self.record('boot')
        if s['phase']=='boot':
            if 'boot-new.img' in s['hashes']:
                self._check_layout(d)
                self._verify_data(d)
                require(d.hash_blocks(d.part('esp',p.after.esp),0,p.after.esp.blocks) ==
                        s['hashes']['esp-new.img'], '切换引导前 ESP 不一致')
                self._flash_image(d,'boot_a','boot-new.img')
            self.record('verify')
        self._check_layout(d)
        self._verify_data(d)
        for name, expected in [('boot_a',s['hashes'].get('boot-new.img',s['boot_before'])),
                               ('esp',s['hashes'].get('esp-new.img'))]:
            if expected:
                entry = p.after.esp if name=='esp' else None
                count = entry.blocks if entry else SIZES['boot_a']//BLOCK
                require(d.hash_blocks(d.part(name,entry),0,count)==expected, '最终分区校验失败 '+name)
        if p.formats_android:
            require(f2fs_uuid(d,p.after)==s['formatted_uuid'], 'Android 文件系统标识变化')
        s['completed'] = datetime.now().astimezone().isoformat()
        confidential = s['hashes'].pop(enrollment.JOB_FILE,None)
        self.record('done')
        if confidential:
            try:
                (self.folder/enrollment.JOB_FILE).unlink(missing_ok=True)
            except OSError:
                self.log('已完成，受 Windows 账户保护的临时文件被占用，可稍后移除 enrollment.dpapi')
        self.log('已按计划完成并通过回读。保持 A 槽，当前停留在 '+('TWRP' if s['twrp'] else 'Android')+'。')
        if 'account' in s:
            self.log('新装已配置 OPD。首次开机可用屏幕键盘输入系统密码，进入桌面后按提示允许辅助功能。')

    def resume_root(self, image, policy):
        if self.s['root_write'] and self.s['phase'] in PHASES[:PHASES.index('data')]:
            self.root = Root(image, self.s['chunk_mib'], policy, self.log).verify(self.log)
