"""Rooted Android and live FDT checks. No test can contact an adb server."""
from pathlib import Path
import shlex
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fastboot_esp
import hardware_profile as hp
import jobs
from layout import BLOCK
from test_allinone import build_test_fdt
from tests.disk import Disk, table
import transport

IDS = (0,512,768,1024,1536,1792)
FDT = build_test_fdt({v:'okay' for v in IDS},[(0x80000000,12<<30)])
MEM = 'MemTotal: 11800000 kB'
HW = hp.detect_hardware_from_blobs(FDT,MEM)
FSTAB = '''/dev/block/by-name/metadata /metadata f2fs nosuid wait,check,formattable,first_stage_mount
/dev/block/bootdevice/by-name/userdata /data f2fs nosuid wait,check,formattable,metadata_encryption=aes
'''


class AndroidGate(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.plain = {
            transport.LOCK_QUERY:'BEGIN\n0\nunlocked\norange\nEND',
            'getprop ro.product.model':'iPA2691', 'getprop ro.product.device':'TB710FU',
            'getprop sys.boot_completed':'1', 'getprop ro.bootmode':'unknown',
            'getprop ro.boot.slot_suffix':'_a',
        }
        self.root = {
            'id -u':'0','bootctl get-current-slot 2>/dev/null || true':'',
            'cat /sys/firmware/fdt':FDT,'cat /proc/meminfo':MEM,
            'cat /sys/block/sda/queue/logical_block_size':'4096',
            'readlink -f /sys/block/sda/device':'/sys/devices/platform/soc/0:0:0:0',
            'blockdev --getsize64 /dev/block/sda':str(61390848*BLOCK),
        }
        self.state = 'device'
        mock = patch('transport.run',side_effect=self.reply)
        mock.start()
        self.addCleanup(mock.stop)

    def reply(self,*args,**kwargs):
        if args[1:]==('devices',):
            return 'List of devices attached\nTEST0001\t'+self.state+'\n'
        self.assertEqual(args[1:5],('-s','TEST0001','shell','-T'))
        self.assertEqual(len(args),6)
        cmd = args[-1]
        self.commands.append(cmd)
        if cmd in self.plain:
            return self.plain[cmd]
        parts = shlex.split(cmd)
        self.assertEqual(parts[:2],['su','-c'])
        self.assertEqual(len(parts),3)
        v = self.root[parts[2]]
        if isinstance(v,BaseException):
            raise v
        self.assertEqual(kwargs.get('binary',False),isinstance(v,bytes))
        return v

    def test_strict_android_su_and_one_binary_argument(self):
        d = transport.Device()
        self.assertEqual(d.hardware(),HW)
        self.assertEqual(HW.disabled_mpidrs,(256,1280))
        cmd = "printf '%s' 'a b' | sha256sum"
        self.root[cmd] = 'test'
        self.assertEqual(d.sh(cmd),'test')
        key = 'dd if=/dev/block/sda bs=4096 skip=0 count=1 2>/dev/null'
        self.root[key] = bytes(range(256))*16
        self.assertEqual(d.read(0,1),self.root[key])
        self.root[key] = b'Permission denied'
        with self.assertRaisesRegex(ValueError,'不完整'):
            d.read(0,1)

    def test_recovery_sideload_and_incomplete_boot_are_rejected_before_su(self):
        for state in ('recovery','offline','unauthorized','sideload'):
            self.state = state
            with self.assertRaises(ValueError):
                transport.Device()
        self.state = 'device'
        for k,val in [('getprop ro.bootmode','recovery'),('getprop sys.boot_completed','0')]:
            with patch.dict(self.plain,{k:val}),self.assertRaises(ValueError):
                transport.Device()
        self.assertFalse(any(x.startswith('su ') for x in self.commands))

    def test_missing_su_permission_and_invalid_cpu_table_never_reach_disk(self):
        for reply in ('2000','',ValueError('denied'),subprocess.TimeoutExpired('su',60)):
            with patch.dict(self.root,{'id -u':reply}),self.assertRaisesRegex(ValueError,'ADB Shell'):
                transport.Device()
        for reply in (PermissionError(),ValueError('denied'),b'',b'permission denied',FDT[:-1],FDT+b'\x00',
                      build_test_fdt({},[]),build_test_fdt({v:'ok' for v in IDS[:-1]},[]),
                      build_test_fdt({v:'ok' for v in hp.ALL_SM8650_MPIDRS},[]),
                      build_test_fdt({**{v:'ok' for v in IDS},256:'invalid'},[])):
            with patch.dict(self.root,{'cat /sys/firmware/fdt':reply}),self.assertRaisesRegex(
                    ValueError,'核心表.*停止一键刷机'):
                transport.Device()
        self.assertFalse(any('/dev/block/' in x for x in self.commands))

    def test_table_changed_after_detection_stops_writer_before_upload(self):
        d = transport.Device()
        self.root['cat /sys/firmware/fdt'] = build_test_fdt({v:'ok' for v in (0,256,*IDS[2:])},[])
        with self.assertRaisesRegex(ValueError,'核心表'):
            with d.writer(Path('.'),table().propose(64,'rebuild').after):
                self.fail('stale hardware permitted')
        self.assertFalse(any('mktemp' in x or ' of=' in x for x in self.commands))

    def test_lost_fdt_after_staging_never_issues_dd(self):
        d = transport.Device()
        g = table().propose(64,'rebuild').after
        stage = '/dev/ux.X0aBc815'
        d.part = lambda *a,**kw:'/dev/block/sda15'
        self.root.update({'umask 077; mktemp -d /dev/ux.XXXXXXXX':stage,
                          'stat -c %u:%a '+stage:'0:700',
                          'umask 077; cat > '+stage+'/block':b'',
                          'rm -f '+stage+'/block && rmdir '+stage:'',
                          'sha256sum /sys/firmware/fdt '+stage+'/block':ValueError('read denied')})
        with d.writer(Path('.'),g) as write:
            with self.assertRaisesRegex(ValueError,'核心表'):
                write('unixnu',0,bytes(BLOCK))
        self.assertFalse(any(' of=' in x for x in self.commands))
        self.assertIn('rmdir',self.commands[-1])

    def test_android_writer_rejects_moved_userdata_even_with_valid_table(self):
        d = transport.Device()
        original = table()
        g = original.propose(64,'rebuild').after
        def check(name,entry):
            self.assertEqual(name,'userdata')
            if entry!=original.user:
                raise ValueError('userdata 内核映射与 GPT 不符')
        d.part = check
        with self.assertRaisesRegex(ValueError,'userdata'):
            with d.writer(Path('.'),g,gpt_only=True):
                self.fail('online shrink')
        self.assertFalse(any('mktemp' in x or ' of=' in x for x in self.commands))

    def test_mapped_f2fs_and_formattable_policy(self):
        transport.reset_policy(FSTAB)
        for text in ('',FSTAB*2,FSTAB.replace('formattable','check'),FSTAB.replace('userdata','boot_a'),
                     FSTAB.replace('f2fs','ext4'),FSTAB.replace('/metadata ','/tmp ')):
            with self.assertRaises(ValueError):
                transport.reset_policy(text)
        g = table()
        d = transport.Device()
        d.part = lambda n,p:'/dev/block/sda14'
        self.root.update({'cat /proc/1/mountinfo':
                         '135 36 254:51 / /data rw,nosuid shared:44 - f2fs /dev/block/dm-51 rw',
                         'ls -A /sys/class/block/dm-51/slaves':'sda14',
                         'cat /sys/class/block/dm-51/dm/name':'userdata',
                         'cat /sys/class/block/dm-51/dev':'254:51',
                         'blockdev --getsize64 /dev/block/dm-51':str(g.user.size)})
        self.assertEqual(d.userdata_node(g),'/dev/block/dm-51')
        self.root['ls -A /sys/class/block/dm-51/slaves'] = 'sda14 sda15'
        with self.assertRaises(ValueError):
            d.userdata_node(g)

    def test_fastboot_no_automatic_fallback_at_missing_fdt(self):
        self.root['cat /sys/firmware/fdt'] = b''
        with patch('fastboot_esp.identify') as identify,self.assertRaisesRegex(ValueError,'核心表'):
            fastboot_esp.maintain(apply=True)
        identify.assert_not_called()
        with self.assertRaisesRegex(ValueError,'核心表'):
            fastboot_esp.update(SimpleNamespace(serial='TEST0001'),apply=True)

    def test_job_identity_mismatch_stops_before_new_writes(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            g = table()
            disk = Disk(base/'mock',HW,g)
            job = jobs.Job.new(base/'job',disk,HW,'partition',g.propose(32,'rebuild'),{},lambda _:None)
            disk.hw = hp.detect_hardware_from_blobs(
                build_test_fdt({v:'ok' for v in (0,256,*IDS[2:])},[]),MEM)
            with self.assertRaisesRegex(ValueError,'核心表'):
                job.bind(disk)
            self.assertFalse(disk.trace)

    def test_cli_manual_list_never_authorizes_a_real_device(self):
        import tb710fu_tool
        with patch('tb710fu_tool.Device') as device:
            for action in ('install','migrate','update-uefi','update-kernel','resume','fastboot-esp'):
                with self.assertRaises(ValueError):
                    tb710fu_tool.main([action,'--mpidrs','0,512,768,1024,1536,1792','--apply'])
            device.assert_not_called()


class AdbShellV2Protocol(unittest.TestCase):
    def _serve(self, handler):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(('127.0.0.1', 0))
        srv.listen(4)
        port = srv.getsockname()[1]
        errors = []
        def loop():
            try:
                conn, _ = srv.accept()
                with conn:
                    handler(conn)
            except Exception as exc:
                errors.append(exc)
            finally:
                srv.close()
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        self.addCleanup(lambda: (t.join(timeout=2), srv.close()))
        return port, errors

    @staticmethod
    def _read_msg(conn):
        n = int(conn.recv(4).decode('ascii'), 16)
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError()
            buf.extend(chunk)
        return bytes(buf)

    def test_binary_stdout_and_large_stdin_preserve_lf_crlf_and_ctrl_z(self):
        # Payload contains all 256 byte values (0x00, 0x0a, 0x0d, 0x1a Ctrl-Z) across multiple chunks.
        payload = bytes(range(256)) * 300
        seen = {}
        def handle(conn):
            seen['transport'] = self._read_msg(conn)
            conn.sendall(b'OKAY')
            seen['shell'] = self._read_msg(conn)
            conn.sendall(b'OKAY')
            received = bytearray()
            while True:
                hdr = conn.recv(5)
                while len(hdr) < 5:
                    hdr += conn.recv(5 - len(hdr))
                pid, ln = struct.unpack('<BI', hdr)
                chunk = bytearray()
                while len(chunk) < ln:
                    chunk.extend(conn.recv(ln - len(chunk)))
                if pid == 0:
                    received.extend(chunk)
                elif pid == 4:
                    break
            seen['stdin'] = bytes(received)
            conn.sendall(struct.pack('<BI', 1, len(payload)) + payload)
            conn.sendall(struct.pack('<BI', 3, 1) + bytes([0]))
        port, errors = self._serve(handle)
        with patch.dict('os.environ', {'ANDROID_ADB_SERVER_PORT': str(port)}):
            out = transport.run('adb', '-s', 'TEST0001', 'shell', '-T', 'cat', binary=True, data=payload)
        self.assertFalse(errors)
        self.assertEqual(seen['transport'], b'host:transport:TEST0001')
        self.assertEqual(seen['shell'], b'shell,v2,raw:cat')
        self.assertEqual(seen['stdin'], payload)
        self.assertEqual(out, payload)

    def test_nonzero_exit_stderr_and_truncated_stream_fail_closed(self):
        def fail_exit(conn):
            self._read_msg(conn)
            conn.sendall(b'OKAY')
            self._read_msg(conn)
            conn.sendall(b'OKAY')
            conn.sendall(struct.pack('<BI', 2, 11) + b'su: denied\n')
            conn.sendall(struct.pack('<BI', 3, 1) + bytes([13]))
        port, _ = self._serve(fail_exit)
        with patch.dict('os.environ', {'ANDROID_ADB_SERVER_PORT': str(port)}):
            with self.assertRaisesRegex(ValueError, 'su: denied'):
                transport.run('adb', '-s', 'TEST0001', 'shell', '-T', 'id -u')

        def drop_before_exit(conn):
            self._read_msg(conn)
            conn.sendall(b'OKAY')
            self._read_msg(conn)
            conn.sendall(b'OKAY')
            conn.sendall(struct.pack('<BI', 1, 4) + b'part')
        port2, _ = self._serve(drop_before_exit)
        with patch.dict('os.environ', {'ANDROID_ADB_SERVER_PORT': str(port2)}):
            with self.assertRaisesRegex(ValueError, '意外中断'):
                transport.run('adb', '-s', 'TEST0001', 'shell', '-T', 'cat /sys/firmware/fdt', binary=True)
