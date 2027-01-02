"""Shared read-only planning, preflight and execution for CLI and desktop UI."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import json
import secrets
import shutil
import tempfile

import bootchain
import espfs
import enrollment
import firmware
import jobs
from gpt import capacity, MIN
from hardware_profile import format_mpidrs
from layout import BLOCK, GIB, MIB, ROOT_BYTES, ROOT_SHA, data_range, identity, require, verify_data
from personalize import (CONFIG, KERNEL, ADT, SEED, VROOT, SUPPORT, PIN, template, personalize,
                         legacy_volume, config_info, config_for, for_hardware)
from rootfs import Root, find_root_image, sha
from transport import SIZES, f2fs_uuid

TITLES = {'check':'检查设备', 'plan':'预览容量', 'partition':'只划分双系统空间', 'install':'安装 macOS',
          'migrate':'迁移旧版并保留 Data', 'update-uefi':'更新 ESP 引导', 'update-kernel':'更新 macOS 内核',
          'restore-esp':'恢复上次 ESP', 'resume':'继续中断任务', 'export-boot':'导出待签名 boot_a'}


@dataclass
class Options:
    action: str = 'check'
    mode: str = 'free'
    gib: int | None = None
    esp_mib: int | None = None
    root: Path | None = None
    firmware: Path = firmware.PROFILE
    signed_boot: Path | None = None
    avb_key: Path | None = None
    charging: Path | None = None
    backup: Path | None = None
    ram: int | None = None
    reset_macos: bool = False
    reboot_android: bool = True
    dry_run: bool = True
    username: str = 'tb710fu'
    enable_pin: bool = True
    android_kernel: Path | None = None


def inspect_boot(boot):
    header, key, props, body = bootchain.boot_info(boot)
    fingerprint = [v for k,v in props if k=='com.android.build.boot.fingerprint']
    info = dict(version=fingerprint[0].split('/')[-1].split(':')[0] if fingerprint else '未知',
                rollback=header.rollback_index, signer=sha(key), firmware=False)
    if fingerprint and 'ZUXOS_' in fingerprint[0]:
        info['version'] = 'ZUXOS_'+fingerprint[0].split('ZUXOS_')[1].split(':')[0]
    if bootchain.carrier_fd(body) is not None:
        info['firmware'] = True  # Still needs resident() verification.
        return info
    _,image = bootchain.stock_inputs(body)
    info['android_entry'],info['android_span'] = bootchain.android_ok(image)
    info['android_sha256'] = sha(image)
    info['preset'] = sha(boot) in bootchain.signature_catalog()
    return info


def signing_hint(info):
    return ('有相同 boot_a 的预签名记录，安装前将核验本机 AVB 委派' if info['preset'] else
            '未匹配预签名记录。首次安装需提供与本机委派一致的签名或密钥')


def snapshot(d):
    hw = d.hardware()
    g,status = d.snapshot(),d.status()
    return g,hw,status


def environment(d):
    return 'TWRP' if getattr(d,'twrp',False) else 'Android root'


def describe(d, g, hw, status, log=print):
    log(f'TB710FU  ·  {d.serial}  ·  A 槽  ·  UFS LUN0 {g.total*BLOCK/GIB:.2f} GiB')
    log(f'{hw.ram_gib} GiB 内存，6 核 {format_mpidrs(hw.mpidrs)}')
    log(('离线输入' if getattr(d,'offline',False) else environment(d)+' · 已解锁 · /sys/firmware/fdt 已验证')+
        '，屏蔽核 '+format_mpidrs(hw.disabled_mpidrs))
    log(f'A 槽活动 {status["active"]}，已确认 {status["successful"]}，剩余尝试 {status["retries"]}')
    for name in ('userdata','unixnu','esp'):
        part = g.parts.get(name)
        if part:
            log(f'{name}   {part.node}   {part.size/GIB:.3f} GiB   LBA {part.first}–{part.last}')
    try:
        free, maximum, _ = g.bounds()
        log(f'保留 Android 可分配 {free} GiB，重建 Android 上限 {maximum} GiB（含可替换的旧 unixnu）')
    except ValueError as exc:
        log('只能核对当前布局。'+str(exc))


def choose_plan(g, opt, old_reserve=1024):
    mode = opt.mode
    if opt.action in ('update-uefi','update-kernel','restore-esp'):
        require(mode in ('free','keep') and opt.esp_mib is None and opt.gib is None
                and g.mac and g.esp, 'ESP 更新要求已有完整双系统，不能同时改分区')
        mode = 'keep'
    elif opt.action == 'migrate':
        require(mode in ('free','migrate') and not opt.reset_macos, '迁移必须保留旧 Data 和 Android')
        mode = 'migrate'
    else:
        require(mode != 'migrate' or opt.action=='plan', '保留数据迁移请使用 migrate')
        if g.mac and opt.gib is None and mode=='free':
            mode = 'keep'
    return g.propose(opt.gib,mode,opt.esp_mib,old_reserve=old_reserve)


def describe_plan(plan, log=print):
    for name,row in plan.describe().items():
        unit,divisor = ('MiB',MIB) if name=='esp' else ('GiB',GIB)
        old = f'{row["before_bytes"]/divisor:.2f}' if row['before_bytes'] else '未创建'
        log(f'{name}   {old} → {row["bytes"]/divisor:.2f} {unit}   {row["node"]}  '
            f'LBA {row["first"]}–{row["last"]}')
    if plan.mode != 'migrate':
        pages,_ = capacity(plan.after.mac.blocks,plan.reserve_mib)
        log(f'按新装计算，Data 虚拟盘 {pages*BLOCK/GIB:.2f} GiB，日志预留 {plan.reserve_mib} MiB')
    if plan.formats_android:
        log('将进入 9008 离线重建，清空 Android 应用、照片和内部存储。GPT 备份不含用户文件。')
    else:
        log('保留 Android userdata，未请求格式化。')


def confirm_message(job):
    s,p = job.s,job.plan
    target = 'TWRP' if s['twrp'] else 'Android'
    result = [TITLES[s['action']]+' · '+s['serial']+' · '+target]
    if p.changed and s['phase'] in ('ready','gpt','edl'):
        result.append(f'Android 数据区 {p.before.user.size/GIB:.2f} → {p.after.user.size/GIB:.2f} GiB')
        result.append(f'macOS {p.after.mac.size/GIB:.2f} GiB，ESP {p.after.esp.size/MIB:.0f} MiB')
        result.append('修改 LUN0 主备 GPT')
        if not p.formats_android:
            result.append(f'必要时重启到 {target} 加载新分区表' if s['options']['reboot'] and not s.get('remap_started')
                          else f'分区映射未刷新时，需手动重启到 {target} 并继续任务')
    if p.formats_android:
        if s['phase'] in ('ready','edl'):
            result.extend(['进入 9008，清空所有 Android 用户数据，自动重启',
                           '清空 userdata 前 64 MiB 与 metadata，再更新 GPT',
                           '让 Android 先完成重建，再手动进入同机 TWRP，解密并挂载 /data' if s['twrp'] else
                           '重建后需重新开启 USB 调试，并向 ADB Shell 授予 root 权限'])
        else:
            result.append('只核对重建后的 Android，不会再次清空')
    if s['action']=='install' or (p.before.mac != p.after.mac and s['action']=='partition'):
        result.append(f'初始化 macOS 分区 {p.after.mac.size/GIB:.3f} GiB，旧 macOS 数据将丢失')
    if 'account' in s:
        result.append('管理员 '+s['account']+' · 预装 OPD、屏幕键盘与平板显示优化')
        result.append('启用触控 PIN，保留系统密码入口' if s['pin_enabled'] else '使用系统密码和登录屏幕键盘')
        result.append('首次进入桌面后按系统提示确认辅助功能授权')
    if 'data-preserve.bin' in s['hashes']:
        result.append('保留已核对的 macOS Data')
    if s.get('separate_kernel'):
        result.append('使用所选文件中的 Android 内核写入 ESP，SHA-256 前缀 '+s['android_sha256'][:16])
    if 'esp-new.img' in s['hashes']:
        if s['hashes'].get('esp-before.img') == s['hashes']['esp-new.img']:
            result.append('ESP 内容已一致，仅做回读核对')
        else:
            result.append(f'写入 ESP {p.after.esp.size/MIB:.2f} MiB')
            if s['action'] in ('update-uefi','update-kernel') and 'esp' in s:
                result.append('更新文件  '+'、'.join(Path(x).name for x in s['esp']['changed']))
    if 'boot-new.img' in s['hashes']:
        result.append('最后写入已验签的 boot_a')
        if s['twrp']:
            result.append('安装单槽 UEFI 后，不能再依赖 recovery_a 独立启动 TWRP。后续维护请使用 Android root')
    if s['phase'] in jobs.PHASES[:-1]:
        result.append('从检查点继续，不重复已确认的格式化')
    return '\n'.join(result)


def _preserve(d, job, seed, old_reserve):
    p = job.plan
    pages = identity(seed)[0]//BLOCK
    first,end = data_range(p.before.mac,pages,old_reserve)
    path = d.part('unixnu',p.before.mac,idle=True)
    header = d.read(first-p.before.mac.first,1,path)
    verify_data(header,seed,p.before.mac,old_reserve,p.after.mac,p.reserve_mib)
    job.put('data-preserve.bin',header)
    job.s['data_offset'] = first-p.after.mac.first
    job.log(f'持久化 Data {pages*BLOCK/GIB:.3f} GiB，绝对 LBA {first}–{end-1} 不变')


def _existing_boot(d, job, fw, boot, opt, hw):
    require(job.plan.before.esp, 'A 槽已有加载器但未发现配套的 ESP')
    job.s['resident_fd'] = bootchain.resident(boot,hw.ram_gib)
    path = job.folder/'esp-before.img'
    with espfs.volume(path) as fs:
        android = fs.read(firmware.ANDROID,firmware.ANDROID_LIMIT)
        require(f'TB710FU ESP macos {hw.ram_gib} GiB'.encode() in fs.read(firmware.MENU,8*MIB),
                '已有 ESP 系统或内存规格不匹配')
    job.log('已识别兼容 A 槽载体。保留 boot_a 及 ESP 中的 Android 内核 '+sha(android)[:16])
    return android


def _fresh_boot(d, job, fw, boot, opt):
    parts = {'boot_a':boot}
    for name in SIZES:
        if name!='boot_a':
            parts[name] = d.read_part(name)
        job.put(name+'.img',parts[name])
    with tempfile.TemporaryDirectory(dir=job.folder) as temp:
        android, signed = bootchain.prepare_boot(parts,fw,Path(temp),key=opt.avb_key,signed=opt.signed_boot,
                                                 android_kernel=opt.android_kernel)
    require(signed is not None and d.tmp_free()>=112, '需要已签名的 boot_a 和至少 112 MiB 设备内存盘空间')
    d.part('boot_a',idle=True)
    job.put('boot-new.img',signed)
    job.log(f'Android 内核 {sha(android)[:16]}，新 boot_a 签名与现有链一致')
    return android


def _migration(d,job,hw,fw,assets,legacy,old_reserve):
    fs = legacy_volume(legacy)
    adt,cfg,seed = (fs.read(p) for p in (ADT,CONFIG,SEED))
    require(sha(fs.read(VROOT))==PIN[VROOT], '旧系统必须为匹配的 27.3 根镜像')
    p = job.plan
    require(d.hash_blocks(d.part('unixnu',p.before.mac,idle=True),0,ROOT_BYTES//BLOCK)==ROOT_SHA,
            '旧根镜像全文校验不通过，无法保留 Data')
    _preserve(d,job,seed,old_reserve)
    tree,config = for_hardware(adt,config_for(cfg,p.reserve_mib),hw)
    # Keep the original user's seed and companion files, never the old boot-marking kernel.
    for path in SUPPORT:
        assets[path] = fs.read(path)
    assets.update({CONFIG:config,ADT:tree,SEED:seed})
    job.put('legacy-source.img',legacy)
    if p.before.mac.last>p.after.mac.last:
        name = 'old-log-tail.bin'
        job.log('正在备份原 unixnu 将被 ESP 占用的日志区')
        d.dump(d.part('unixnu',p.before.mac),p.after.mac.blocks,
               p.before.mac.last-p.after.mac.last,job.folder/name)
        job.track(name)


def _install(d,job,hw,assets,opt,password,pin):
    g = job.plan.after
    enrollment.validate_login(opt.username,password,pin,opt.enable_pin)
    offset, meta, pages = personalize(assets,d.serial,hw,password,g.mac,job.plan.reserve_mib,
                                      username=opt.username,pin=pin)
    meta, confidential = enrollment.prepare_pages(meta,pages)
    require(enrollment.open_pages(meta,confidential)==pages,'安装凭据回读失败')
    job.s.update(data_offset=offset,account=opt.username,pin_enabled=opt.enable_pin)
    job.put('data-new.bin',meta)
    job.put(enrollment.JOB_FILE,confidential)
    old = job.plan.before.mac
    if old and old.first == g.mac.first and old.size >= ROOT_BYTES:
        dev = d.part('unixnu',old,idle=True)
        if d.read(0,1,dev)[:8]==b'SHNGROOT' and d.hash_blocks(dev,0,ROOT_BYTES//BLOCK)==ROOT_SHA:
            job.log('已有同版 27.3 根镜像，全文回读匹配，将跳过根镜像写入')
            return
    image = find_root_image(opt.root)
    job.log('本地根镜像 '+str(image))
    job.root = Root(image,job.s['chunk_mib'],assets[VROOT],job.log).verify(job.log)
    job.s.update(root_write=True, root_path=str(image))


def _check_backup(job, source, hw, fw):
    require(source, '请指定同一设备上次更新的备份目录')
    prior = jobs.Job.open(source,job.log)
    require(prior.s['phase']=='done' and prior.s['serial']==job.s['serial'] and
            prior.plan.after.writes()==job.plan.before.writes() and
            prior.plan.before.writes()==prior.plan.after.writes() and
            prior.s['action'] in ('update-uefi','update-kernel','restore-esp') and
            prior.s['hashes']['esp-new.img'] == job.s['hashes']['esp-before.img'] and
            prior.s['boot_before'] == job.s['boot_before'], '仅可恢复本机最近一次纯 ESP 更新')
    original = prior.folder/'esp-before.img'
    with espfs.volume(original) as target, espfs.volume(job.folder/'esp-before.img') as current:
        firmware.existing_apps(target,hw,fw)
        require(target.read(SEED)==current.read(SEED) and target.read(firmware.ANDROID)==current.read(firmware.ANDROID),
                '备份关联的系统已变化')
    shutil.copyfile(original,job.folder/'esp-new.img')


def prepare_job(device, opt, folder, password, log=print, *, expected=None,pin=None):
    require(opt.action in jobs.ACTIONS, '无效的写入操作')
    require(not opt.android_kernel or opt.action in ('install','migrate'), '只有首次部署单槽 UEFI 才能指定 Android 内核')
    d = device
    g,hw,status = snapshot(d)
    if expected is not None:
        require(expected == (d.serial,g.writes(),hw.ram_gib,hw.mpidrs), '连接设备或布局有变化，请重新检测')
    require(opt.ram in (None,hw.ram_gib), '所选内存与设备 FDT 不符')
    describe(d,g,hw,status,log)
    updates = opt.action in ('update-uefi','update-kernel','restore-esp')
    if updates or opt.action=='partition':
        require(not (opt.avb_key or opt.signed_boot or opt.charging or opt.root),
                '此任务不能带 Android 签名、充电或根镜像参数')
    if opt.action!='install':
        require(not opt.root, '仅安装时需要指定根镜像')
    if opt.action not in ('install','partition'):
        require(not opt.reset_macos, '此操作不允许重置 macOS')
    boot = d.read_part('boot_a')
    info = inspect_boot(boot)
    log('A 槽引导来源 '+info['version'])
    old_reserve,legacy = 1024,None
    if opt.action=='migrate':
        require(g.mac and not g.esp,'迁移要求旧版 unixnu 和未创建的 ESP')
        legacy = d.read_part('vendor_boot_b')
        old_reserve = config_info(legacy_volume(legacy).read(CONFIG))[1]
    p = choose_plan(g,opt,old_reserve)
    if opt.action=='partition':
        require(p.changed,'当前已经是该布局，无需重分区')
        if info['firmware']:
            bootchain.resident(boot,hw.ram_gib)
            require(g.esp and g.mac, 'A 槽已有 UEFI 载体，不能单独创建空 ESP')
    if g.mac and (opt.action=='install' or (opt.action=='partition' and p.after.mac != g.mac)):
        dev = d.part('unixnu',g.mac,idle=True)
        ig = capacity(g.mac.blocks)[1] if g.mac.size >= MIN*GIB else 0
        # No implicit deletion of a recognized system, even if only a header survived.
        occupied = any(d.read(0,1,dev)) or any(d.read(ig,1,dev))
        require(opt.reset_macos or not occupied,
                '已有 macOS 数据。请选保留 Data 迁移 / ESP 更新，确认重装才可勾选清空 macOS')
    describe_plan(p,log)
    d.preflight(p.before,p.after)
    options = dict(gib=opt.gib, mode=p.mode, esp_mib=opt.esp_mib,
                   reserve=p.reserve_mib, old_reserve=old_reserve,
                   reboot=opt.reboot_android and p.changed and not p.formats_android and not info['firmware'])
    job = jobs.Job.new(folder,d,hw,opt.action,p,options,log)
    job.s['boot_before'] = sha(boot)
    job.s['android_version'] = info['version']
    job.s['chunk_mib'] = min(64,(d.tmp_free()-16)//8*8)
    require(job.s['chunk_mib'] >= 8, '内存盘空间不足')
    free_required = (g.esp.size if g.esp else 0)+p.after.esp.size+640*MIB
    if p.mode=='migrate':
        free_required += g.mac.size-p.after.mac.size
    require(shutil.disk_usage(folder).free >= free_required, '电脑剩余空间不足，需备份 GPT、启动链与 ESP')
    if p.formats_android and not getattr(d,'offline',False):
        job.s['old_uuid'] = f2fs_uuid(d,g)
        require(job.s['old_uuid'], '无法复核原 Android F2FS 双超级块和 UUID，禁止进入 9008')
        job.s['unit_record'] = d.factory_id(g)
        log('Android 重建将进入 9008。请预装 QDLoader 驱动。'+
            ('重建完成后需再次进入 TWRP 并挂载 /data' if job.s['twrp'] else '重建完成后需重新取得 ADB Shell root'))
    if g.mac and opt.action in ('install','partition'):
        job.put('unixnu-first.bin',d.read(0,1,d.part('unixnu',g.mac)))
    original = None
    if g.esp:
        original = folder/'esp-before.img'
        log('正在核对并备份当前 ESP')
        d.dump(d.part('esp',g.esp,idle=True),0,g.esp.blocks,original)
        job.track(original.name)
        with espfs.volume(original) as fs:
            if updates:
                old_reserve = config_info(fs.read(CONFIG))[1]
                options.update(reserve=old_reserve,old_reserve=old_reserve)
                p = job.plan = choose_plan(g,opt,old_reserve)
    files = {}
    if opt.action=='partition':
        job.s['data_offset'] = capacity(p.after.mac.blocks,p.reserve_mib)[1]
    else:
        fw = firmware.Firmware.load(hw.ram_gib,opt.firmware)
        log(f'已匹配 macOS + Android {hw.ram_gib} GiB，MENU {sha(fw.menu)[:10]}，TBMEM {sha(fw.app)[:10]}')
        if info['firmware']:
            require(not opt.signed_boot and not opt.avb_key and not opt.android_kernel,
                    '已安装 A 槽载体，维护时保留 Android 内核，不接受另选内核或签名参数')
            android = _existing_boot(d,job,fw,boot,opt,hw)
        else:
            require(not updates, '当前 boot_a 是 Android 内核，必须先完成单槽安装')
            android = _fresh_boot(d,job,fw,boot,opt)
        entry, span = firmware.android_handoff(android,job.s.get('resident_fd') or sha(fw.fd))
        job.s.update(android_sha256=sha(android),android_entry=entry,android_span=span,
                     separate_kernel=opt.android_kernel is not None)
        log(f'Android ARM64 内核入口 +{entry}，预留 {span/MIB:.2f} MiB')
        if opt.android_kernel:
            log('已单独提取 Android 内核，启动头和签名仍按本机原始 boot_a 核对')
        if updates:
            with espfs.volume(original) as fs:
                _preserve(d,job,fs.read(SEED),old_reserve)
                if opt.action=='restore-esp':
                    _check_backup(job,opt.backup,hw,fw)
                else:
                    kernel = firmware.load_kernel(opt.firmware) if opt.action=='update-kernel' else None
                    files = firmware.existing_apps(fs,hw,fw,kernel=kernel,kernel_only=kernel is not None)
                    if kernel:
                        log('内核 '+sha(fs.read(KERNEL))[:16]+' → '+sha(kernel)[:16])
        else:
            files = template()
            files[KERNEL] = firmware.load_kernel(opt.firmware)
            job.log('本次使用 A 槽预链接内核 '+sha(files[KERNEL])[:16])
            if opt.action=='migrate':
                _migration(d,job,hw,fw,files,legacy,old_reserve)
            else:
                _install(d,job,hw,files,opt,password,pin)
            files.update(fw.application_files())
            files[firmware.ANDROID] = android
            pair = firmware.charging(android,opt.charging,opt.firmware,version=info['version'])
            prior_pair = False
            has_cfg = False
            if original:
                with espfs.volume(original) as fs:
                    prior_pair = fs.contains(firmware.ADSP) or fs.contains(firmware.DTB)
                    has_cfg = fs.contains(firmware.CFG)
                    if prior_pair and not pair:
                        require(fs.contains(firmware.ADSP) and fs.contains(firmware.DTB) and
                                fs.contains(firmware.ANDROID) and fs.read(firmware.ANDROID)==android,
                                '既有充电固件与该 Android 内核无法配对，请提供同版两件套')
                    if fs.contains(firmware.STATE):
                        pair.pop(firmware.STATE,None)
            if not has_cfg:
                files[firmware.CFG] = firmware.DEFAULT_CFG
            files.update(pair)
            log('保留或配置同版 ADSP 关机充电' if pair or prior_pair else
                '未提供同版 ADSP 两件套，本次不安装关机充电固件')
    if opt.action=='restore-esp':
        job.track('esp-new.img')
    elif files or p.new_esp:
        report = espfs.stage(folder/'esp-new.img',p.after.esp,files,original)
        log(f'已回读 {len(files)} 个目标文件，保留 {report["preserved"]} 个其他文件')
        job.s['esp'] = report
        job.s['hashes']['esp-new.img'] = report['sha256']
    job.verify_files()
    jobs.layout_check(g,p.after,options)
    job.record('ready')
    return job


def export_boot(device, opt, folder, log):
    """Create a signing request. Signing key material is never stored in this directory."""
    hw = device.hardware()
    fw = firmware.Firmware.load(hw.ram_gib,opt.firmware)
    parts = {k:device.read_part(k) for k in SIZES}
    hdr, pub, properties, body = bootchain.verify_chain(parts['boot_a'], parts['vbmeta_a'],parts)
    require(bootchain.carrier_fd(body) is None, '已安装单槽 UEFI，无需再次导出待签名载体')
    header, android = bootchain.stock_inputs(body)
    firmware.android_handoff(android,sha(fw.fd))
    image = bootchain.boot_image(header,fw.shim,fw.fd)
    bootchain.check_boot(image,header,fw.shim,fw.fd)
    record = dict(slot='a', signed=False, partition_bytes=SIZES['boot_a'], ram_gib=hw.ram_gib,
                  expected_public_key_sha256=sha(pub), stock_sha256=sha(parts['boot_a']),
                  android_sha256=sha(android), unsigned_sha256=sha(image), flags=hdr.flags,
                  rollback_index=hdr.rollback_index, rollback_index_location=hdr.rollback_index_location,
                  properties=properties, algorithm='SHA256_RSA4096')
    if not opt.dry_run:
        folder.mkdir(parents=True,exist_ok=False)
        (folder/'boot_a.unsigned.img').write_bytes(image)
        (folder/'signing-request.json').write_text(json.dumps(record,indent=2)+'\n',encoding='utf8')
        log(f'已导出本机待签名文件 {folder}，请勿直接写入未签名文件')
    else:
        log('待签名引导容器检查通过，未导出文件')
    return record


def run_action(device, opt, **kwargs):
    if not opt.dry_run and opt.action in (*jobs.ACTIONS,'resume'):
        with jobs.device_lock(device.serial):
            return _run_action(device,opt,**kwargs)
    return _run_action(device,opt,**kwargs)


def _run_action(device, opt, *, password=None, pin=None, confirm=None, log=print, expected=None,
               backup_base=None):
    """Dry runs and checks never enter 9008, upload files, write blocks or reboot."""
    backups = Path(backup_base or jobs.BACKUPS)
    serial = device.serial
    require(jobs.SERIAL.fullmatch(serial),'设备标识无效')
    require(opt.dry_run or not getattr(device,'offline',False) or opt.action=='export-boot',
            '离线副本只能用于检查和导出，不可执行设备操作')
    pending = jobs.pending(serial,backups)
    if pending:
        log('发现中断任务 '+str(pending))
    if opt.action in ('check','plan'):
        g,hw,status = snapshot(device)
        describe(device,g,hw,status,log)
        if opt.action=='plan':
            plan = choose_plan(g,opt)
            describe_plan(plan,log)
            return plan
        boot = device.read_part('boot_a')
        result = inspect_boot(boot)
        result.update(ram_gib=hw.ram_gib,mpidrs=list(hw.mpidrs),disabled_mpidrs=list(hw.disabled_mpidrs),
                      transport='offline' if getattr(device,'offline',False) else environment(device),
                      cpu_source='offline' if getattr(device,'offline',False) else '/sys/firmware/fdt')
        log('boot_a 来源 '+result['version'])
        if result['firmware']:
            log('常驻固件 '+bootchain.resident(boot,hw.ram_gib)[:16])
        else:
            log('Android Image '+result['android_sha256'][:16])
            log(signing_hint(result))
        return result
    require(not pending or opt.action=='resume','请先在同一台设备上继续未完成任务')
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    if opt.action=='export-boot':
        return export_boot(device,opt,backups/serial/('sign-'+stamp),log)
    if opt.action=='resume':
        require(pending, '没有可继续的 ESP 任务')
        require(not (opt.reset_macos or opt.signed_boot or opt.avb_key or opt.charging or opt.android_kernel or opt.gib is not None
                     or opt.esp_mib is not None or opt.mode!='free' or opt.backup), '续跑不能更改原任务参数')
        job = jobs.Job.open(pending,log)
        job.bind(device)
        if job.s['phase']=='gpt':
            job._gpt_state(device)
        elif job.s['phase']=='edl':
            require(job.plan.formats_android and device.snapshot().raw==job.plan.before.raw,
                    '9008 前的设备布局不符，请勿再次清空')
        else:
            require(device.snapshot().writes()==job.plan.after.writes(),
                    '当前分区表与待续任务不符，禁止自动重分区或重复清空')
        if job.s['root_write'] and job.s['phase'] in jobs.PHASES[:jobs.PHASES.index('data')]:
            job.resume_root(find_root_image(opt.root or job.s['root_path']),template()[VROOT])
        log(confirm_message(job))
        if opt.dry_run:
            return job.s
        require(confirm and confirm(job), '未继续写入')
        job.apply(device,resume=True)
        return job.s
    if opt.action=='install':
        if opt.dry_run:
            password = secrets.token_urlsafe(24)
            pin = f'{secrets.randbelow(100000000):08d}' if opt.enable_pin else None
        enrollment.validate_login(opt.username,password,pin,opt.enable_pin)
    else:
        require(pin is None and password is None,'仅新装时设置系统密码和触控 PIN')
    with tempfile.TemporaryDirectory(prefix='esp-stage-',dir=backups.parent if backups.parent.exists() else None) as tmp:
        temp = Path(tmp)/'prepared'
        job = prepare_job(device,opt,temp,password,log,expected=expected,pin=pin)
        log(confirm_message(job))
        if opt.dry_run:
            log('只读预检通过。未向设备上传文件、写入、格式化或重启。')
            return job.s
        require(confirm and confirm(job),'已取消，未写入设备')
        dest = backups/serial/('esp-'+stamp)
        dest.parent.mkdir(parents=True,exist_ok=True)
        require(not dest.exists(),'备份目录已存在')
        temp.rename(dest)
        job.folder = dest
        log('备份及任务记录 '+str(dest))
        try:
            job.apply(device)
        except (Exception,KeyboardInterrupt):
            log('已中止，请保留备份和任务目录。最后检查点 '+job.s['phase'])
            if job.s['phase']=='edl-writing':
                log('9008 写入结果未知。请保持当前模式，勿重发、刷整机包或强制重启。')
            raise
        return job.s
