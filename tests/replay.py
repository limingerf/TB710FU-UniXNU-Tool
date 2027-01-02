"""Opt-in full, file-only 27.3 installation or migration. Never creates a Device."""
import argparse
import json
from pathlib import Path
import secrets
import struct
import plistlib

import enrollment
from tablet import ACCOUNT, RECORDS, Seed, tag
import tempfile

import espfs
import firmware
from gpt import G, LINUX
from hardware_profile import HardwareInfo, disabled_for_mpidrs
import jobs
from layout import BLOCK, MIB, ROOT_BYTES, ROOT_SHA, data_range, digest, identity, metadata
from offline import offline_gpt
from personalize import CONFIG, SEED, VROOT, config_info, template
from rootfs import Root, sha
from tests.disk import Disk, table
from workflow import Options, run_action


def log(line):
    if not line.startswith('根镜像 ') or '.0%' in line:
        print(line, flush=True)


def interrupt(d, event, op, inputs, **kwargs):
    d.disconnect = event
    try:
        run_action(d, op, **inputs, **kwargs)
    except ConnectionError as e:
        assert d.disconnect is None, e
        print(e, flush=True)
    else:
        raise AssertionError('missing simulated disconnect after '+event)


def simulate(tmp, opt):
    migration = opt.test == 'migrate'
    if migration:
        ids = (0,768,1024,1280,1536,1792)
        size = 61390848
        g = table(total=size,free=22*G+256,extra={15:('unixnu',size-22*G-256,size-6,LINUX)})
    else:
        ids = (0,512,768,1024,1536,1792)
        g = offline_gpt(opt.gpt) if opt.gpt else table(count=128, extra={4:('persist',904,9095,LINUX)})
    hw = HardwareInfo(8 if migration else 12,'QA',ids,disabled_for_mpidrs(ids),'simulated')
    d = Disk(tmp/'drive',hw,g,stock_zip=opt.stock_zip)
    d.twrp = opt.twrp
    backups = tmp/'backups'
    inputs = dict(log=log,confirm=lambda _:True,backup_base=backups)
    resume = Options(action='resume',dry_run=False)
    if migration:
        legacy = (Path(__file__).resolve().parents[1]/'images/vendor.template').read_bytes()
        d.parts['vendor_boot_b'] = legacy.ljust(96*MIB,b'\0')
        seed = template()[SEED]
        capacity, token = identity(seed)
        first, end = data_range(g.mac,capacity//BLOCK,1024)
        header = metadata(capacity//BLOCK,token)
        payload = secrets.token_bytes(BLOCK)
        root = Root(opt.root,64,template()[VROOT],log).verify(log)
        with d.part('unixnu').open('wb') as f:
            for pos,data,_ in root.checked_chunks():
                assert pos == f.tell()
                f.write(data)
            f.seek((first-g.mac.first)*BLOCK)
            f.write(header+payload)
        # Interrupt after both GPT headers are committed, simulate a fresh kernel mapping.
        interrupt(d,'gpt-1',Options('migrate',avb_key=opt.avb_key,dry_run=False),inputs)
        d.g = d.snapshot()
        interrupt(d,'boot_a-0',resume,inputs)
        trace = d.trace[:]
        state = run_action(d,resume,**inputs)
        assert d.trace == trace and 'format' not in trace and 'edl' not in trace and 'unixnu' not in d.written
        assert d.g.user == g.user and d.g.esp.size == 511*MIB and d.g.mac.size == g.mac.size-512*MIB
        with espfs.volume(d.part('esp')) as vol:
            assert vol.read(SEED)==seed and config_info(vol.read(CONFIG))[1]==512
            assert data_range(d.g.mac,capacity//BLOCK,512) == (first,end)
        assert d.read(first-g.mac.first,len(header)//BLOCK+1,d.part('unixnu')) == header+payload
    else:
        install = Options('install','rebuild',64,root=opt.root,avb_key=opt.avb_key,dry_run=False,username='qa_tablet')
        interrupt(d,'format',install,inputs,password=secrets.token_urlsafe(18),pin='001247')
        saved = jobs.pending(d.serial,backups)
        job = jobs.Job.open(saved,log)
        meta = job.get('data-new.bin')
        pages = job._pages(meta)
        assert len(pages)==2
        interrupt(d,'unixnu-'+str(job.s['data_offset']+1),resume,inputs)
        assert not any(d.read(job.s['data_offset'],1,d.part('unixnu')))
        state = run_action(d,resume,**inputs)
        assert not (saved/enrollment.JOB_FILE).exists() and state['pin_enabled']
        assert all(d.read(i,1,d.part('unixnu'))==page for i,page in pages.items())
        with espfs.volume(d.part('esp')) as vol:
            seed = vol.read(SEED)
            size,seed_id = identity(seed)
            assert meta[24:56].hex()==seed_id and struct.unpack_from('<Q',meta,16)[0]==size//BLOCK
            disk = Seed(seed)
            assert not any(page in seed for page in pages.values())
            account, pending = pages.values()
            inode, = [v for k,v in disk.entries(RECORDS[ACCOUNT][0]) if tag(k)==(3,ACCOUNT)]
            record = plistlib.loads(account[:struct.unpack_from('<Q',inode,len(inode)-40)[0]])
            assert record['name']==['qa_tablet'] and record['home']==['/Users/qa_tablet']
            assert any(record['ShadowHashData'][0]) and json.loads(pending)['pinSlot']['pinLength']==6
            assert disk.enrollment_page() + state['data_offset'] + len(meta)//BLOCK in pages
        assert d.trace.count('format')==d.trace.count('edl')==1 and 'unixnu' in d.written
        assert d.erased=={g.user.first,g.parts['metadata'].first}
        assert d.hash_blocks(d.part('unixnu'),0,ROOT_BYTES//BLOCK)==ROOT_SHA
    assert d.trace[-1]=='boot_a-0' and state['phase']=='done' and state['twrp']==opt.twrp
    assert not jobs.pending(d.serial,backups)
    with espfs.volume(d.part('esp')) as vol:
        firmware.complete_existing(vol,hw,firmware.Firmware.load(hw.ram_gib))
        assert sha(vol.read(firmware.ANDROID)) == state['android_sha256']
        menu = sha(vol.read(firmware.MENU))
        assert menu == firmware.PROFILE_HASHES[hw.ram_gib][1]
        has_charger = vol.contains(firmware.ADSP)
        if opt.no_charger:
            assert not has_charger
        if opt.require_charger:
            assert has_charger
    evidence = dict(test=opt.test, twrp=state['twrp'],ram_gib=hw.ram_gib, root_sha256=ROOT_SHA,root_chunks=d.chunk_count,
                    menu_sha256=menu, menu_commit=firmware.MENU_COMMIT,
                    esp_files=len(state['esp']['files']), android_sha256=state['android_sha256'],
                    version=state['android_version'],charging=has_charger,slot='a',format_calls=d.trace.count('format'),
                    writes=sorted(d.written), gpt_writes=sum(x.startswith('gpt-') for x in d.trace),
                    esp_mib=d.g.esp.size//MIB, reserve_mib=state['options']['reserve'], physical_device=False)
    if not migration:
        evidence['opd'] = 'custom user + PIN, resume after bitmap, verified pages, transient file removed'
    # The single-slot UEFI now occupies boot_a. Simulate future maintenance via Android root.
    d.twrp = False
    d.trace.clear()
    s = run_action(d,Options(action='update-uefi',dry_run=False),**inputs)
    assert s['phase']=='done' and not d.trace
    folder = sorted((backups/d.serial).glob('esp-*'))[-1]
    r = run_action(d,Options(action='restore-esp',backup=folder,dry_run=False),**inputs)
    assert r['phase']=='done' and not d.trace
    evidence['unchanged_update_restore_writes'] = len(d.trace)
    if opt.previous:
        # Exercise an earlier menu of the same RAM profile.
        current = digest(d.part('esp'))
        prior = firmware.Firmware.load(hw.ram_gib,opt.previous)
        with espfs.volume(d.part('esp'),True) as vol:
            for path, data in prior.application_files().items():
                vol.put(path,data)
            vol.finish()
        before = digest(d.part('esp'))
        assert before != current
        interrupt(d,'esp-*',Options('update-uefi',dry_run=False),inputs)
        run_action(d,resume,**inputs)
        assert d.trace and len(set(d.trace))==len(d.trace) and all(x.startswith('esp-') for x in d.trace)
        updated = d.trace[:]
        saved = sorted((backups/d.serial).glob('esp-*'))[-1]
        with espfs.volume(d.part('esp')) as volume:
            assert sha(volume.read(firmware.MENU))==menu
            assert sha(volume.read(firmware.ANDROID))==state['android_sha256']
            for k,v in firmware.Firmware.load(hw.ram_gib).application_files().items():
                if k==firmware.MEMORY and hw.ram_gib==12 and sha(prior.app)==firmware.FIELD_MEMORY:
                    # The deployed 12 GiB TBMEM has an equivalent build and must remain byte-identical.
                    v = prior.app
                assert volume.read(k)==v, k
        run_action(d,Options('restore-esp',backup=saved,dry_run=False),**inputs)
        assert len(d.trace)>len(updated) and all(x.startswith('esp-') for x in d.trace)
        assert digest(d.part('esp'))==before
        evidence['different_update_restore'] = 'interrupted, resumed and restored byte-for-byte'
    return evidence


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test',choices=['install','migrate'])
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--stock-zip',type=Path,required=True)
    parser.add_argument('--avb-key',type=Path)
    parser.add_argument('--gpt',type=Path)
    parser.add_argument('--work',type=Path)
    parser.add_argument('--twrp',action='store_true')
    parser.add_argument('--previous',type=Path)
    parser.add_argument('--no-charger',action='store_true')
    parser.add_argument('--require-charger',action='store_true')
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError('Run this test without -O')
    with tempfile.TemporaryDirectory(dir=args.work) as td:
        print(json.dumps(simulate(Path(td),args),indent=2))
