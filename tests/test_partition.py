from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gpt import ALIGN, B, EFI, G, GPT, KEEP, LINUX
from hardware_profile import HardwareInfo
import jobs
from tests.disk import Disk, table
from workflow import Options, run_action


class LayoutTests(unittest.TestCase):
    def test_profile_matrix(self):
        count = 0
        for total in (30400000,61390848,123456789,249999999):
            for esp in (260,320,511,512,768,1024,2048):
                for n in (32,128):
                    before = table(total=total,count=n,usernum=17)
                    free, maximum, _ = before.bounds(esp)
                    self.assertEqual(free,0)
                    for gib in (22,32,maximum):
                        after = before.propose(gib,'rebuild',esp).after
                        self.assertEqual(after.user.uid,before.user.uid)
                        self.assertGreaterEqual(after.user.blocks,KEEP*G)
                        self.assertEqual(after.user.last+1,after.mac.first)
                        self.assertEqual(after.mac.blocks,gib*G)
                        self.assertEqual(after.esp.blocks,esp*ALIGN)
                        self.assertEqual(after.esp.first,after.mac.last+1)
                        self.assertEqual(after.esp.first%ALIGN,0)
                        self.assertEqual(after.esp.kind,EFI)
                        self.assertEqual(after.mac.kind,LINUX)
                        self.assertEqual([pos for pos,_ in after.writes()],[total-5,total-1,2,1])
                        self.assertEqual(before.raw[0][:B],after.raw[0][:B])
                        self.assertEqual(before.parts['super'],after.parts['super'])
                        self.assertFalse(after.propose(mode='keep').changed)
                        count += 1
                    with self.assertRaises(ValueError):
                        before.propose(maximum+1,'rebuild',esp)
        self.assertEqual(count,168)

    def test_foreign_and_gaps(self):
        old = table(free=72*G,extra={15:('other',61390848-2*G,61390848-G,LINUX)})
        p = old.propose(64)
        self.assertEqual(p.after.user,old.user)
        self.assertEqual(p.after.parts['other'],old.parts['other'])
        self.assertLess(p.after.esp.last,p.after.parts['other'].first)
        self.assertNotEqual(p.after.mac.number,15)
        self.assertFalse(p.formats_android)
        with self.assertRaises(ValueError):
            old.propose(64,'rebuild')
        with self.assertRaises(ValueError):
            old.propose(72)

    def test_reuse_and_type(self):
        base = table(free=80*G)
        g = base.propose(64).after
        changed = g.propose(48).after
        self.assertEqual(g.esp,changed.esp)
        self.assertEqual(g.mac.uid,changed.mac.uid)
        with self.assertRaises(ValueError):
            changed.propose(40,'free',1024)
        for extra in ({16:('esp',36000000,36131071,LINUX)},
                      {16:('EFI',36000000,36131071,EFI)},
                      {16:('esp',36000000,36131071,EFI),17:('other',38000000,38131071,EFI)}):
            with self.assertRaises(ValueError):
                table(free=100*G,extra=extra)

    def test_reject_invalid_plans(self):
        g = table()
        for bad in (True,21,-1,0,182.5,'64',None,999):
            with self.assertRaises(ValueError):
                g.propose(bad,'rebuild')
        for bad in (0,256,2049,-1,511.2):
            with self.assertRaises(ValueError):
                g.propose(32,'rebuild',bad)
        for mode in ('free','keep','migrate'):
            with self.assertRaises(ValueError):
                g.propose(mode=mode)

    def test_bad_gpt_and_no_entries(self):
        g = table()
        for side,pos in ((0,510),(0,B+17),(1,33*B+20),(1,29*B+10),(0,2*B+12)):
            raw = list(g.raw)
            wrong = bytearray(raw[side])
            wrong[pos] ^= 1
            raw[side] = bytes(wrong)
            with self.assertRaises(ValueError):
                GPT(g.total,*raw)
        with self.assertRaises(ValueError):
            GPT(g.total,g.raw[0],table(free=5*G).raw[1])
        with self.assertRaises(ValueError):
            table(extra={16:('bad',5400000,5500000,LINUX)})

    def test_preserve_existing_data_with_esp_space(self):
        g = table(free=110*G,extra={15:('unixnu',35000000,35000000+90*G-1,LINUX)})
        for mode in ('migrate','keep'):
            p = g.propose(mode=mode)
            self.assertEqual(p.after.mac,g.mac)
            self.assertEqual(p.reserve_mib,1024)
            self.assertEqual(p.after.esp.size,512<<20)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.hw = HardwareInfo(8,'test',(0,768,1024,1280,1536,1792),(256,512),'fake')
        self.g = table()
        self.d = Disk(self.base/'device',self.hw,self.g,parts={'boot_a':bytes(96<<20)})
        self.backups = self.base/'backups'
        self.inputs = dict(backup_base=self.backups, log=lambda _:None,confirm=lambda job:True)
        mock = patch('workflow.inspect_boot',return_value={'version':'fixture','firmware':False})
        mock.start()
        self.addCleanup(mock.stop)
        self.opt = Options('partition','rebuild',32,260,dry_run=False)

    def test_dry_run_and_cancel_never_mutate(self):
        self.opt.dry_run = True
        state = run_action(self.d,self.opt,**self.inputs)
        self.assertEqual(state['phase'],'ready')
        self.assertFalse(self.d.trace)
        self.assertFalse(self.backups.exists())
        self.opt.dry_run = False
        self.inputs['confirm'] = lambda _:False
        with self.assertRaisesRegex(ValueError,'已取消'):
            run_action(self.d,self.opt,**self.inputs)
        self.assertFalse(self.d.trace)
        self.assertFalse(self.backups.exists())

    def test_gpt_prefix_recovery_and_no_duplicate_format(self):
        self.d.disconnect = 'gpt-'+str(self.g.total-5)
        with self.assertRaises(ConnectionError):
            run_action(self.d,self.opt,**self.inputs)
        with self.assertRaises(ValueError):
            self.d.snapshot()
        self.assertTrue(jobs.pending(self.d.serial,self.backups))
        checks = list(self.d.trace)
        run_action(self.d,Options('resume'),**self.inputs)
        self.assertEqual(self.d.trace,checks)
        with self.assertRaisesRegex(ValueError,'先在同一台设备'):
            run_action(self.d,self.opt,**self.inputs)
        self.d.disconnect = 'format'
        with self.assertRaises(ConnectionError):
            run_action(self.d,Options('resume',dry_run=False),**self.inputs)
        self.d.disconnect = 'esp-0'
        with self.assertRaises(ConnectionError):
            run_action(self.d,Options('resume',dry_run=False),**self.inputs)
        r = run_action(self.d,Options('resume',dry_run=False),**self.inputs)
        self.assertEqual(r['phase'],'done')
        self.assertEqual(self.d.trace.count('format'),1)
        self.assertEqual(self.d.trace.count('esp-0'),1)
        self.assertEqual(len([k for k in self.d.trace if k.startswith('gpt-')]),4)
        self.assertEqual(self.d.written,{'esp','unixnu'})
        self.assertFalse(jobs.pending(self.d.serial,self.backups))

    def test_identity_or_unknown_gpt_changes_fail_closed(self):
        self.d.disconnect = 'gpt-'+str(self.g.total-5)
        with self.assertRaises(ConnectionError):
            run_action(self.d,self.opt,**self.inputs)
        trace = list(self.d.trace)
        self.d.boot_ready = False
        with self.assertRaises(ValueError):
            run_action(self.d,Options('resume',dry_run=False),**self.inputs)
        self.d.boot_ready = True
        self.d.back[29*B+64] ^= 1
        with self.assertRaisesRegex(ValueError,'写入中断'):
            run_action(self.d,Options('resume',dry_run=False),**self.inputs)
        self.assertEqual(self.d.trace,trace)

    def test_confirm_time_swap(self):
        def change(job):
            self.d.g = table(free=4*G)
            self.d.front = bytearray(self.d.g.raw[0])
            self.d.back = bytearray(self.d.g.raw[1])
            return True
        self.inputs['confirm'] = change
        with self.assertRaisesRegex(ValueError,'发生变化'):
            run_action(self.d,self.opt,**self.inputs)
        self.assertFalse(self.d.trace)
