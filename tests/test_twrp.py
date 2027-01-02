"""Protocol-level TWRP tests. Never run any external command."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import json
import unittest

import jobs
from layout import BLOCK, MIB
from rootfs import sha
from tests.disk import Disk, table
from tests.test_android import FDT, HW, MEM
import tb710fu_tool
import transport
import twrp

SERIAL = 'TEST0001'
UNLOCKED = 'BEGIN\n0\nunlocked\norange\nEND'
LOCKED = 'BEGIN\n1\nlocked\ngreen\nEND'
STATE = {**twrp.REQUIRED,'max-download-size':768*MIB,'partition-size:esp':0}
MISSING = "FAILED (remote: 'GetVar Variable Not found')\nfastboot: error: Command failed"


class LiveRecovery(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.state = 'recovery'
        self.props = {
            'getprop ro.product.model':'TB710FU','getprop ro.product.device':'topaz',
            'getprop ro.twrp.boot':'1','getprop ro.twrp.version':'3.7.1_16-Lenovo Xiaoxin Pad Pro GT','getprop ro.bootmode':'recovery',
            'getprop ro.boot.slot_suffix':'_a','getprop ro.twrp.fastbootd':'0',
            'test -x /system/bin/twrp && echo OK':'OK','id -u':'0',
            'bootctl get-current-slot 2>/dev/null || true':'0',transport.LOCK_QUERY:UNLOCKED,
            'cat /sys/firmware/fdt':FDT,'cat /proc/meminfo':MEM,
            'cat /sys/block/sda/queue/logical_block_size':'4096',
            'readlink -f /sys/block/sda/device':'/sys/devices/platform/soc/0:0:0:0',
            'blockdev --getsize64 /dev/block/sda':str(61390848*BLOCK),
        }
        for target in ('transport.run','twrp.run'):
            p = patch(target,side_effect=self.reply)
            p.start()
            self.addCleanup(p.stop)
        p = patch('subprocess.run',side_effect=AssertionError('unexpected process'))
        p.start()
        self.addCleanup(p.stop)

    def reply(self,*args,**kwargs):
        if args[1:]==('devices',):
            return 'List of devices attached\n'+SERIAL+'\t'+self.state
        self.assertEqual(args[1:5],('-s',SERIAL,'shell','-T'))
        cmd = args[5]
        self.calls.append(cmd)
        self.assertNotIn('su -c',cmd)
        value = self.props[cmd]
        self.assertEqual(kwargs.get('binary',False),isinstance(value,bytes))
        return value

    def test_live_table_from_uid_zero_no_su(self):
        for self.state in ('device','recovery'):
            d = transport.Device(SERIAL,twrp=True)
            self.assertEqual(d.hardware(),HW)
            self.assertTrue(d.twrp)
            self.assertEqual(d._root('cat /sys/firmware/fdt')[-1],'cat /sys/firmware/fdt')
        self.assertEqual(self.calls.count('cat /sys/firmware/fdt'),4)
        with self.assertRaises(ValueError):
            transport.Device()

    def test_fdt_only_has_no_storage_access_or_manual_override(self):
        with patch('builtins.print'):
            result = tb710fu_tool.main(['fdt','--twrp','--json'])
        self.assertEqual(result['mpidrs'],list(HW.mpidrs))
        self.assertEqual(result['disabled_mpidrs'],list(HW.disabled_mpidrs))
        self.assertEqual(result['fdt_sha256'],HW.fdt_sha256)
        self.assertFalse(any('/dev/block/' in c or '/sys/block/' in c for c in self.calls))
        self.calls.clear()
        for args in (['--apply'],['--ram','8'],['--mpidrs','1,2,3'],['--offline','folder']):
            with self.assertRaises(ValueError):
                tb710fu_tool.main(['fdt','--twrp',*args])
        self.assertFalse(self.calls)

    def test_not_recovery_or_no_fdt_aborts_before_disk(self):
        for key,value in [('id -u','2000'),('getprop ro.twrp.boot','0'),('getprop ro.twrp.version',''),('getprop ro.twrp.fastbootd','1'),
                          ('getprop ro.boot.slot_suffix','_b'),('getprop ro.product.model','TB710FUX'),
                          ('getprop ro.bootmode','sideload'),(transport.LOCK_QUERY,LOCKED),
                          ('cat /sys/firmware/fdt',FDT[:-1]),('cat /sys/firmware/fdt',b'')]:
            with self.subTest(key=key),patch.dict(self.props,{key:value}),self.assertRaises(ValueError):
                transport.Device(twrp=True)
        self.state = 'sideload'
        with self.assertRaises(ValueError):
            transport.Device(twrp=True)
        self.assertFalse(any('/dev/block/' in c for c in self.calls))

    def test_unknown_and_conflicting_bootloader_state(self):
        for answer in (LOCKED,'','BEGIN\n\n\norange\nEND','BEGIN\n0\nunlocked\ngreen\nEND',
                       'BEGIN\n1\nunlocked\norange\nEND','BEGIN\n0\nlocked\norange\nEND',
                       'BEGIN\n0\nEND','BEGIN\n0\nunknown\nred\nEND','BEGIN\n\n\n\nEND'):
            with self.assertRaises(transport.LockedDevice):
                transport.check_unlocked(answer)
        for answer in (UNLOCKED,'BEGIN\n0\n\n\nEND','BEGIN\n\nunlocked\norange\nEND'):
            transport.check_unlocked(answer)

    def test_in_flight_lock_stops_before_dd(self):
        d = transport.Device(twrp=True)
        g = table().propose(32,'rebuild').after
        d.part = lambda *a,**kw:'/dev/block/sda15'
        stage = '/dev/ux.X0aBc815'
        page = bytes(BLOCK)
        self.props.update({'umask 077; mktemp -d /dev/ux.XXXXXXXX':stage,
                           'umask 077; cat > '+stage+'/block':b'',
                           'stat -c %u:%a '+stage:'0:700','rm -f '+stage+'/block && rmdir '+stage:'',
                           'sha256sum /sys/firmware/fdt '+stage+'/block':
                               HW.fdt_sha256+'  /sys/firmware/fdt\n'+sha(page)+'  '+stage+'/block'})
        with d.writer(Path('.'),g) as write:
            self.props[transport.LOCK_QUERY] = LOCKED
            with self.assertRaises(transport.LockedDevice):
                write('unixnu',0,page)
        self.assertFalse(any(' of=' in c for c in self.calls))

    def test_twrp_rebuild_uses_checked_vendor_not_recovery_fstab(self):
        d = transport.Device(twrp=True)
        self.props['getprop ro.boot.snapshot_merge_status'] = 'none'
        d.userdata_node = Mock(return_value='/dev/block/dm-11')
        d.part = Mock(return_value='/dev/block/sde12')
        d.hash_blocks = Mock(return_value='a'*64)
        with self.assertRaisesRegex(ValueError,'vendor_boot_a'):
            d.check_rebuild(table())
        d.hash_blocks.return_value = next(iter(transport.FORMATTABLE_VENDOR))
        d.check_rebuild(table())
        d.part.assert_called_with('vendor_boot_a')
        self.assertFalse(any('fstab' in c for c in self.calls))

    def test_return_path_never_reboots_to_android_for_nonwipe_remap(self):
        d = transport.Device(twrp=True)
        g = table().propose(32,'rebuild').after
        d.snapshot = lambda:g
        d.part = Mock(side_effect=ValueError('stale'))
        d.wait_return = Mock(return_value=d)
        with patch('transport.run',side_effect=self.reply) as command:
            with self.assertRaisesRegex(ValueError,'TWRP'):
                d.remap(g,False,print)
            self.assertFalse(command.called)
        with patch('transport.run',return_value='') as reboot,patch.object(d,'verify'),patch.object(d,'hardware'):
            self.assertIs(d.remap(g,True,lambda _:None),d)
            reboot.assert_called_once_with(*d.adb,'reboot','recovery')

    def test_rebuild_waits_for_twrp_data_and_does_not_reboot_again(self):
        d = transport.Device(twrp=True)
        g = table().propose(32,'rebuild').after
        returned = Mock()
        returned.snapshot.return_value = g
        returned.sh.side_effect = ['1 0 0:1 / / rw','2 1 254:7 / /data rw - f2fs /dev/block/dm-7 rw']
        with patch('transport.Device',return_value=returned) as connect,patch('transport.time.sleep'):
            self.assertIs(d.wait_return(g,lambda _:None,reset=True),returned)
            self.assertEqual(connect.call_count,2)
            connect.assert_called_with(SERIAL,twrp=True)
        returned.sh.assert_called_with('cat /proc/1/mountinfo')
        self.assertFalse(any('reboot' in c for c in self.calls))

    def test_no_root_android_precheck_does_not_switch_or_flash(self):
        self.state = 'device'
        self.props.update({'getprop ro.bootmode':'unknown','getprop sys.boot_completed':'1',
                           'getprop ro.boot.snapshot_merge_status':'none'})
        with patch('twrp.image',return_value=b'test'),patch('fastboot_esp.identify') as identify:
            self.assertIsNone(twrp.prepare(from_android=True,log=lambda _:None))
            with self.assertRaisesRegex(ValueError,'取消'):
                twrp.prepare(from_android=True,apply=True,confirm=lambda *a:False,log=lambda _:None)
            self.props[transport.LOCK_QUERY] = LOCKED
            with self.assertRaises(transport.LockedDevice):
                twrp.prepare(from_android=True,apply=True,confirm=lambda *a:True)
            identify.assert_not_called()
        self.assertNotIn('id -u',self.calls)
        self.assertNotIn('cat /sys/firmware/fdt',self.calls)

    def test_resume_cannot_cross_transports(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            g = table()
            d = Disk(base/'mock',HW,g)
            d.twrp = True
            job = jobs.Job.new(base/'job',d,HW,'partition',g.propose(32,'rebuild'),{},lambda _:None)
            d.twrp = False
            with self.assertRaisesRegex(ValueError,'TWRP'):
                job.bind(d)
            self.assertFalse(d.trace)


class BootloaderChecks(unittest.TestCase):
    def setUp(self):
        for name,opts in [('fastboot_esp.identify',dict(return_value=SERIAL)),
                          ('subprocess.run',dict(side_effect=AssertionError('unexpected process')))]:
            p = patch(name,**opts)
            p.start()
            self.addCleanup(p.stop)
        self.d = twrp.RecoveryBootloader()
        self.state = STATE.copy()

    def answer(self,verb,key):
        self.assertEqual(verb,'getvar')
        v = self.state[key]
        if key=='partition-size:esp' and not v:
            return 1,MISSING
        return 0,'(bootloader) '+key+': '+(hex(v) if isinstance(v,int) else v)

    def test_known_absent_esp_only_and_confirmed_a_slot(self):
        self.d._send = self.answer
        self.assertEqual(self.d.probe(),STATE)
        for key,value in [('product','other'),('current-slot','b'),('is-userspace','yes'),('unlocked','no'),
                          ('slot-successful:a','no'),('slot-unbootable:a','yes'),('battery-soc-ok','no'),
                          ('logical-block-size',512),('partition-size:boot_a',100*MIB),
                          ('partition-size:recovery_a',96*MIB),('max-download-size',64*MIB),
                          ('partition-size:esp',511*MIB)]:
            with self.subTest(key=key),patch.dict(self.state,{key:value}),self.assertRaises(ValueError):
                self.d.probe()
        self.assertEqual(twrp._field('partition-size:esp',0,
                         "getvar:partition-size:esp         FAILED (remote: 'GetVar Variable Not found')\nFinished. Total time: 0.005s"),0)
        self.assertEqual(twrp._field('partition-size:esp',0,'partition-size:esp:  0x1FF00000\nFinished. Total time: 0.004s'),0x1FF00000)
        for rc,output in ((1,''),(0,''),(1,'USB error'),(1,MISSING+'\nUSB error'),(0,MISSING+'\nUSB error'),
                          (1,MISSING+'\n'+MISSING),(0,"FAILED (remote: 'unknown command')"),
                          (1,"FAILED (remote: 'unknown command')"),
                          (0,"partition-size:esp: 0x1FF00000\nFAILED (remote: 'GetVar Variable Not found')")):
            with self.assertRaises(ValueError):
                twrp._field('partition-size:esp',rc,output)

    def test_recovery_only_no_unlock_commands_or_other_slots(self):
        for args in [('reboot',),('reboot','bootloader'),('set_active','a'),('flashing','unlock'),
                     ('flash','boot_a',Path('recovery.img')),('flash','esp',Path('recovery.img')),
                     ('flash','recovery_b',Path('recovery.img')),('fetch','userdata',Path('read.img')),
                     ('flash','vbmeta_a',Path('recovery.img')),('getvar','all')]:
            with self.assertRaises(ValueError):
                self.d._send(*args)
        with TemporaryDirectory() as tmp:
            blob = Path(tmp)/'recovery.img'
            blob.write_bytes(b'wrong image')
            with self.assertRaises(ValueError):
                self.d._send('flash','recovery_a',blob)

    def test_no_automatic_retry_on_usb_or_partial_reads(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'read.img'
            def partial(*args):
                path.write_bytes(b'partial')
                return 1,'not supported'
            self.d._send = partial
            with self.assertRaises(ValueError):
                self.d.fetch(path)
            path.unlink()
            self.d._send = lambda *a:(1,'USB error: not supported')
            with self.assertRaises(ValueError):
                self.d.fetch(path)
            self.d._send = lambda *a:(1,'Unable to get max-fetch-size. Device does not support fetch command.')
            self.assertFalse(self.d.fetch(path))

    def test_cli_rejects_combined_commands_before_detect(self):
        with patch('twrp.prepare') as prepare:
            for args in (['--twrp'],['--gib','64'],['--mode','rebuild'],['--include-kernel'],['--root','r'],
                         ['--offline','folder'],['--ram','12'],['--signed-boot','file']):
                with self.assertRaises(ValueError):
                    tb710fu_tool.main(['twrp-install','--apply',*args])
            prepare.assert_not_called()


class Bootstrap(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.base = self.home/'backups'
        self.calls = []
        self.frames = []
        self.source = b'v1 image'
        self.present = b'previous'
        self.fetchable = True
        self.failed = False
        self.changed = False
        self.readback = None
        self.confirmed = True
        self.state = STATE.copy()
        self.target = Mock(serial=SERIAL)
        self.target.hardware.return_value = HW
        self.target.status.return_value = dict(active=True,successful=True,unbootable=False)
        self.target.part.return_value = '/dev/block/sde1'
        self.target.hash_blocks.return_value = sha(self.source)
        for name,options in [
                ('twrp.image',dict(return_value=self.source)),('twrp.IMAGE_SHA',dict(new=sha(self.source))),
                ('twrp.SIZE',dict(new=len(self.source))),('twrp.time.sleep',dict(return_value=None)),
                ('twrp.Device',dict(side_effect=self.enter)),
                ('fastboot_esp.identify',dict(side_effect=lambda:'TEST0002' if self.changed else SERIAL)),
                ('subprocess.run',dict(side_effect=self.dispatch))]:
            p = patch(name,**options)
            p.start()
            self.addCleanup(p.stop)

    def dispatch(self,cmd,**kwargs):
        self.assertEqual(cmd[:3],[twrp.fb.TOOL,'-s',SERIAL])
        op,arg = cmd[3:5]
        self.calls.append((op,arg))
        rc = 0
        if op=='getvar':
            if arg=='partition-size:esp' and self.state[arg]==0:
                rc,text = 1,MISSING
            else:
                text = arg+': '+str(self.state[arg])
        elif op=='fetch':
            self.assertEqual(arg,'recovery_a')
            if self.fetchable:
                cmd[-1].write_bytes(self.readback if self.frames and self.readback else self.present)
                text = 'OKAY'
            else:
                rc,text = 1,'Unable to get max-fetch-size. Device does not support fetch command.'
        elif op=='flash':
            self.assertEqual(arg,'recovery_a')
            self.frames.append(cmd[-1].read_bytes())
            self.present = self.frames[-1]
            text = "Sending 'recovery_a' (102400 KB) OKAY\nWriting 'recovery_a' OKAY"
            if self.failed:
                text += "\nWriting 'boot_a' OKAY"
        elif (op,arg)==('reboot','recovery'):
            text = 'Rebooting into recovery OKAY'
        else:
            self.fail(cmd)
        return SimpleNamespace(returncode=rc,stdout=text.encode())

    def enter(self,serial,*,twrp):
        self.assertTrue(twrp)
        self.assertEqual(serial,SERIAL)
        self.assertEqual(self.calls[-1],('reboot','recovery'))
        return self.target

    def confirm(self,message,serial):
        self.assertEqual(serial,SERIAL)
        self.assertIn('TWRP',message)
        return self.confirmed

    def prepare(self,**options):
        return twrp.prepare(SERIAL,base=self.base,confirm=self.confirm,log=lambda _:None,**options)

    def test_preflight_and_cancel_are_read_only(self):
        self.assertIsNone(self.prepare())
        self.confirmed = False
        with self.assertRaisesRegex(ValueError,'取消'):
            self.prepare(apply=True)
        self.assertFalse(self.base.exists())
        self.assertTrue(all(op in ('getvar','fetch') for op,_ in self.calls))
        self.target.hardware.assert_not_called()

    def test_backup_single_partition_and_full_recovery_readback(self):
        self.assertIs(self.prepare(apply=True),self.target)
        self.assertEqual(self.frames,[self.source])
        self.assertEqual(self.calls.count(('reboot','recovery')),1)
        folder, = list((self.base/SERIAL).iterdir())
        self.assertEqual((folder/'recovery-before.img').read_bytes(),b'previous')
        self.assertEqual(json.loads((folder/'verified.json').read_bytes())['mpidrs'],list(HW.mpidrs))
        self.target.part.assert_called_once_with('recovery_a')
        self.target.hash_blocks.assert_called_once()
        self.assertEqual(self.calls.count(('fetch','recovery_a')),3)

    def test_device_without_fetch_verified_only_after_twrp(self):
        self.fetchable = False
        self.assertIs(self.prepare(apply=True),self.target)
        self.assertEqual(self.frames,[self.source])
        folder, = list((self.base/SERIAL).iterdir())
        self.assertFalse((folder/'recovery-before.img').exists())
        self.assertFalse(json.loads((folder/'fastboot.json').read_bytes())['readback'])
        self.assertTrue((folder/'verified.json').exists())

    def test_same_image_is_never_flashed_again(self):
        self.present = self.source
        self.assertIs(self.prepare(apply=True),self.target)
        self.assertEqual(self.frames,[])
        self.assertEqual(self.calls.count(('reboot','recovery')),1)

    def test_lock_and_esp_both_block_before_backup(self):
        for key,value in [('unlocked','no'),('partition-size:esp',512*MIB)]:
            with patch.dict(self.state,{key:value}),self.assertRaises(ValueError):
                self.prepare(apply=True)
        self.assertFalse(self.frames)
        self.assertTrue(all(op=='getvar' for op,_ in self.calls))

    def test_wrong_target_or_image_change_while_confirming(self):
        def replace_device(*args):
            self.changed = True
            return True
        self.confirm = replace_device
        with self.assertRaisesRegex(ValueError,'变化'):
            self.prepare(apply=True)
        self.changed = False
        def replace_partition(*args):
            self.present = b'modified'
            return True
        self.confirm = replace_partition
        with self.assertRaisesRegex(ValueError,'变化'):
            self.prepare(apply=True)
        self.assertFalse(self.frames)

    def test_malformed_ack_or_post_flash_mismatch_cannot_reboot(self):
        self.failed = True
        with self.assertRaisesRegex(ValueError,'结果'):
            self.prepare(apply=True)
        self.assertEqual(self.frames,[self.source])
        self.assertNotIn(('reboot','recovery'),self.calls)
        self.failed = False
        self.frames.clear()
        self.present = b'previous'
        self.readback = b'modified'
        with self.assertRaisesRegex(ValueError,'回读'):
            self.prepare(apply=True)
        self.assertNotIn(('reboot','recovery'),self.calls)

    def test_unreadable_recovery_fdt_cannot_start_a_job(self):
        self.fetchable = False
        with patch('twrp.Device',side_effect=ValueError('核心表无效，已停止一键刷机')) as detect:
            with self.assertRaisesRegex(ValueError,'核心表'):
                self.prepare(apply=True)
            self.assertEqual(detect.call_count,1)
        self.assertEqual(self.frames,[self.source])
        self.assertFalse(list(self.base.rglob('verified.json')))
        self.assertFalse(list(self.base.rglob('state.json')))

    def test_bootstrap_from_android_preserves_device_binding(self):
        adb = ('adb','-s',SERIAL)
        self.confirm = lambda *args:True
        with patch('twrp.android_start',return_value=adb) as android,patch('twrp.run') as reboot:
            self.assertIs(self.prepare(apply=True,from_android=True),self.target)
            self.assertEqual(android.call_count,2)
            reboot.assert_called_once_with(*adb,'reboot','bootloader',timeout=30)
        self.assertEqual(self.frames,[self.source])
