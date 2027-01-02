"""9008 is emulated at both command and block level. No physical ports are opened."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import edl
from gpt import LINUX
from hardware_profile import HardwareInfo
import jobs
from layout import BLOCK, MIB
from tests.disk import Disk, VirtualPort, table
from workflow import Options, run_action

LINK = ('COM17',r'USB\VID_05C6&PID_9008\5&MOCK&0&2')
HW = HardwareInfo(12,'QA',(0,512,768,1024,1536,1792),(256,1280),'0'*64)


class RebuildTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.before = table(extra={4:('persist',904,9095,LINUX)})
        self.plan = self.before.propose(64,'rebuild')
        self.disk = Disk(self.base/'disk',HW,self.before)
        self.port = VirtualPort(self.disk,self.plan)
        self.unit = self.disk.factory_id(self.before)
        self.records = []

    def run_edl(self,channel):
        edl.rebuild(channel,self.plan,self.unit,self.records.append,lambda _:None)

    def test_explicit_matching_layout_only(self):
        for n in (32,128):
            g = table(count=n,extra={4:('persist',904,9095,LINUX)})
            edl.check_layout(g,g.propose(64,'rebuild').after)
        for other in (table(),table(start=5105111),table(usernum=15)):
            with self.assertRaises(ValueError):
                edl.check_layout(other,other.propose(64,'rebuild').after)
        free = table(free=100*(1<<18))
        with self.assertRaises(ValueError):
            edl.check_layout(free,free.propose(64).after)
        with self.assertRaises(ValueError):
            edl.verify_files(self.base)

    def test_unknown_or_duplicate_ports(self):
        line = '|'.join(LINK)
        self.assertIsNone(edl.parse_ports(''))
        self.assertEqual(edl.parse_ports(line+'\n'),LINK)
        for bad in (line+'\n'+line,'NO_DRIVER',line.replace('COM17','COM17 & dir'),
                    line.replace('PID_9008','PID_900E'),line.replace('VID_05C6','VID_0000')):
            with self.assertRaises(ValueError):
                edl.parse_ports(bad)

    def test_fingerprint_needs_exact_adb_serial_inside_one_sector(self):
        self.assertEqual(set(self.unit),{'sha256','lba'})
        self.assertNotIn(self.disk.serial,json.dumps(self.unit))
        for bad in (b'',b'ZTEST0001',b'TEST00010',b'12345678',bytes(BLOCK-2)+b'TEST0001'):
            with self.assertRaises(ValueError):
                edl.unit_record(self.before,self.disk.serial,bad.ljust(32*MIB,b'\0'))

    def test_wrong_unit_or_gpt_stops_before_zeroes(self):
        with patch.object(self.disk,'unit',b'other'.ljust(BLOCK,b'\0')),self.assertRaisesRegex(ValueError,'不一致'):
            self.run_edl(self.port)
        self.disk.front[BLOCK+16] ^= 1
        with self.assertRaisesRegex(ValueError,'CRC'):
            self.run_edl(self.port)
        self.assertFalse(self.disk.trace or self.records)

    def test_readback_mismatch_stops_before_metadata_gpt_or_reset(self):
        read = self.port.read
        def corrupt(first,count):
            if first==self.before.user.first:
                return b'x'
            return read(first,count)
        with patch.object(self.port,'read',side_effect=corrupt),self.assertRaisesRegex(ValueError,'回读'):
            self.run_edl(self.port)
        self.assertEqual(self.records,['edl-writing'])
        self.assertEqual(self.disk.trace,['erase-5105064'])

    def test_9008_only_exact_ranges_and_data(self):
        h = edl.Firehose(self.base,LINK,self.plan,self.unit)
        with patch.object(h,'_send') as send:
            for pos in (0,1,2,904,9608,self.before.user.first,self.plan.after.mac.first,
                        self.plan.after.esp.first,self.before.total):
                with self.assertRaises(ValueError):
                    h.write(pos,b'x'*BLOCK)
            for pos in (100,9608,self.plan.after.esp.first,self.before.total):
                with self.assertRaises(ValueError):
                    h.read(pos,1)
            send.assert_not_called()
        with patch.object(edl,'port',return_value=('COM18',LINK[1])),patch.object(edl,'command') as cmd:
            with self.assertRaisesRegex(ValueError,'端口'):
                h.read(0,6)
            cmd.assert_not_called()

    def test_connect_binds_programmer_to_one_new_9008_port(self):
        device = SimpleNamespace(adb=('adb','-s','TEST0001'),hardware=lambda:HW,verify=lambda:None,
                                 snapshot=lambda:self.plan.before)
        def fake_copy(src,dest):
            dest.write_bytes(b'test file')
        files = {k:edl.sha(b'test file') for k in edl.FILES}
        with patch('edl.check_inputs'),patch.object(edl,'FILES',files),patch('edl.shutil.copyfile',fake_copy),\
                patch('edl.time.sleep'),patch('edl.command') as command,patch('edl.run') as adb:
            with patch('edl.port',return_value=LINK),self.assertRaisesRegex(ValueError,'移除'):
                with edl.session(device,self.plan,self.unit,lambda _:None):
                    self.fail('unexpected preexisting port')
            adb.assert_not_called()
            command.assert_not_called()
            with patch('edl.port',side_effect=[None,LINK]):
                with edl.session(device,self.plan,self.unit,lambda _:None) as channel:
                    self.assertEqual(channel.link,LINK)
                    self.assertFalse((channel.folder/edl.DRIVER).exists())
            adb.assert_called_once_with(*device.adb,'reboot','edl',timeout=30)
            self.assertEqual(command.call_args.args[1:],('QSaharaServer.exe','-p',r'\\.\COM17','-s',
                                                        '13:'+edl.PROGRAMMER))
            self.assertFalse(channel.folder.exists())

    def test_real_xml_and_windows_invocation_on_virtual_port(self):
        h = edl.Firehose(self.base,LINK,self.plan,self.unit)
        commands = []
        def invoke(folder,exe,*args):
            self.assertEqual(exe,'fh_loader.exe')
            self.assertEqual(args[0],r'--port=\\.\COM17')
            self.assertIn('--memoryname=ufs',args)
            self.assertFalse(any('setactive' in x or 'erase' in x or 'patch' in x for x in args))
            if '--reset' in args:
                self.assertEqual(self.records[-1],'android')
                self.port.reset()
                return
            self.assertIn('--sendxml=step.xml',args)
            doc = ET.fromstring((folder/'step.xml').read_bytes())
            self.assertEqual(len(doc),1)
            item = doc[0]
            self.assertEqual(item.get('physical_partition_number'),'0')
            self.assertEqual(int(item.get('SECTOR_SIZE_IN_BYTES')),BLOCK)
            first = int(item.get('start_sector'))
            count = int(item.get('num_partition_sectors'))
            path = folder/item.get('filename')
            if item.tag=='read':
                self.assertFalse(path.exists())
                path.write_bytes(self.port.read(first,count))
            else:
                self.assertEqual(item.tag,'program')
                self.assertEqual(path.stat().st_size,count*BLOCK)
                self.port.write(first,path.read_bytes())
                commands.append(first)
        with patch.object(edl,'port',return_value=LINK),patch.object(edl,'command',side_effect=invoke):
            self.run_edl(h)
        self.assertEqual(commands,[5105064,4990376,*[p for p,_ in self.plan.after.writes()]])
        self.assertEqual(self.records,['edl-writing','android'])
        self.assertEqual(self.disk.trace.count('format'),1)
        self.assertEqual(self.disk.snapshot().writes(),self.plan.after.writes())

    def test_process_status_needs_success_report(self):
        for rc,reply in ((1,b'{All Finished Successfully}'),(0,b''),
                         (0,b'{ERROR: failure}{All Finished Successfully}'),(0,b'{Not Finished Successfully}')):
            with patch('edl.subprocess.run',return_value=SimpleNamespace(returncode=rc,stdout=reply)),\
                    self.assertRaises(ValueError):
                edl.command(self.base,'fh_loader.exe')
        with patch('edl.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout=b'{All Finished Successfully}')):
            edl.command(self.base,'fh_loader.exe')

    def test_no_second_wipe_after_a_lost_write_response(self):
        self.disk.parts['boot_a'] = bytes(96*MIB)
        inputs = dict(backup_base=self.base/'jobs',log=lambda _:None,confirm=lambda _:True)
        action = Options('partition','rebuild',64,260,dry_run=False)
        self.disk.disconnect = 'erase-5105064'
        with patch('workflow.inspect_boot',return_value=dict(version='qa',firmware=False)),\
                self.assertRaises(ConnectionError):
            run_action(self.disk,action,**inputs)
        saved = jobs.pending(self.disk.serial,inputs['backup_base'])
        self.assertEqual(jobs.Job.open(saved).s['phase'],'edl-writing')
        trace = self.disk.trace[:]
        with self.assertRaisesRegex(ValueError,'重复清空'):
            run_action(self.disk,Options('resume',dry_run=False),**inputs)
        self.assertEqual(self.disk.trace,trace)
        self.assertEqual(trace,['edl','erase-5105064'])
