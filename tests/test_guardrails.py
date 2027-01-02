"""Failure modes that must stop before a physical device can be written to."""
import ctypes as ct
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import espfs
import firmware
from layout import BLOCK, MIB, digest
import rootfs
from tests.disk import table
import transport


class Volumes(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name)/'esp.img'
        self.entry = table().propose(32,'rebuild',260).after.esp

    def test_preserve_foreign_and_resize_files(self):
        espfs.initialize(self.path,self.entry.size,self.entry.first)
        saved = {'EFI/BOOT/BOOTAA64.EFI':b'other bootloader',
                 'EFI/UniXNU/Payloads/kernel.macho':b'k'*8193}
        with espfs.volume(self.path,True) as vol:
            for name,b in saved.items():
                vol.put(name,b)
            for i in range(50):  # extend a directory into a second cluster of VFAT names
                vol.put(f'EFI/files/persistent.name.{i}.bin',i.to_bytes(2,'little'))
            vol.finish()
        before = digest(self.path)
        out = self.path.with_name('new.img')
        new = b'changed'*(8192+5)
        key = 'EFI/UniXNU/Payloads/kernel.macho'
        report = espfs.stage(out,self.entry,{key:new},self.path)
        self.assertEqual(report['changed'],[key])
        self.assertEqual(report['preserved'],51)
        self.assertEqual(digest(self.path),before)
        with espfs.volume(out,True) as vol:
            self.assertEqual(vol.read(key.lower()),new)
            self.assertEqual(vol.read('EFI/BOOT/BOOTAA64.EFI'),saved['EFI/BOOT/BOOTAA64.EFI'])
            self.assertEqual(vol.read('EFI/files/persistent.name.49.bin'),b'1\0')
            vol.put(key,b'short')
            vol.finish()
        with espfs.volume(out) as vol:
            self.assertEqual(vol.read(key),b'short')

    def test_bad_fat_backup_and_cluster_cycle(self):
        espfs.initialize(self.path,self.entry.size,self.entry.first)
        with espfs.volume(self.path,True) as vol:
            vol.put('EFI/one.bin',b'x')
            chain = vol.items['efi/one.bin'].chain
            vol._set(chain[0],chain[0])
        with self.assertRaisesRegex(ValueError,'循环'):
            with espfs.volume(self.path):
                pass
        with self.path.open('r+b') as f:
            f.seek(BLOCK*32+4)
            f.write(bytes(4))
        with self.assertRaisesRegex(ValueError,'双 FAT'):
            with espfs.volume(self.path):
                pass
        with self.path.open('r+b') as f:
            f.seek(BLOCK*6+11)
            f.write(b'\x01')
        with self.assertRaisesRegex(ValueError,'引导扇区'):
            with espfs.volume(self.path):
                pass

    def test_truncated_and_invalid_vfat(self):
        with self.assertRaises(ValueError):
            espfs.initialize(self.path,256*MIB,self.entry.first)
        self.assertFalse(self.path.exists())
        short,lfn = espfs.vfat_entries('some.long.filename',set())
        raw = bytearray(lfn)
        raw[13] ^= 3
        with self.assertRaises(ValueError):
            espfs.vfat_name([raw[i:i+32] for i in range(0,len(raw),32)],short)


class TransportGuards(unittest.TestCase):
    def test_multiple_devices_and_wrong_serial(self):
        for rows in ('','A\tdevice\nB\trecovery','A\tunauthorized','A\tdevice'):
            with patch('transport.run',return_value=rows) as command:
                with self.assertRaises(ValueError):
                    transport.Device('TEST0001')
                self.assertEqual(command.call_count,1)

    def test_slot_must_be_unambiguous(self):
        d = object.__new__(transport.Device)
        props = {transport.LOCK_QUERY:'BEGIN\n0\nunlocked\norange\nEND','getprop ro.product.model':'Lenovo TB710FU', 'getprop ro.product.device':'TB710FU',
                 'id -u':'0','getprop sys.boot_completed':'1','getprop ro.bootmode':'unknown',
                 'bootctl get-current-slot 2>/dev/null || true':'1',
                 'getprop ro.boot.slot_suffix':'_a'}
        d.sh = d._plain = lambda cmd:props[cmd]
        with self.assertRaisesRegex(ValueError,'A 槽'):
            d.verify()
        props['getprop ro.product.model'] = 'Lenovo TB710FUX'
        props['getprop ro.product.device'] = 'TB710FUX'
        with self.assertRaisesRegex(ValueError,'型号'):
            d.verify()

    def test_mounts_and_encryption_mappings(self):
        base = '/sys/class/block/'
        mount = 'cat /proc/self/mountinfo /proc/1/mountinfo'
        props = {'ls -A '+base+'sda14/holders':'dm-6','cat '+base+'dm-6/dm/name':'userdata',
                 'ls -A '+base+'dm-6/slaves':'sda14','ls -A '+base+'dm-6/holders':'',
                 'cat '+base+'sda14/dev':'8:14','cat '+base+'dm-6/dev':'250:6',
                 'blockdev --getro /dev/block/sda14':'0', mount:'1 0 0:1 / / rw'}
        d = object.__new__(transport.Device)
        d.sh = lambda cmd:props[cmd]
        with self.assertRaisesRegex(ValueError,'活动映射'):
            d.idle('sda14')
        props['ls -A '+base+'sda14/holders']=''
        d.idle('sda14')
        props[mount] += '\n5 1 8:14 / /data rw'
        with self.assertRaisesRegex(ValueError,'已挂载'):
            d.idle('sda14')

    def test_private_data_page_uses_binary_stdin(self):
        d = object.__new__(transport.Device)
        d.adb = ('adb','-s','TEST0001')
        d._plain = lambda cmd:'BEGIN\n0\nunlocked\norange\nEND'
        d.part = lambda *args,**kw: '/dev/block/sda15'
        page = bytes(range(256))*16
        g = table().propose(32,'rebuild').after
        from types import SimpleNamespace
        d.hardware = lambda: SimpleNamespace(fdt_sha256='a'*64)
        reply = 'a'*64+'  /sys/firmware/fdt\n'+transport.sha(page)+'  /dev/ux.X0aBc815/block'
        d.sh = lambda cmd,**kwargs: (reply if cmd.startswith('sha256sum') else
                                     '0:700' if cmd.startswith('stat ') else '/dev/ux.X0aBc815')
        d.read = lambda *args: page
        with TemporaryDirectory() as tmp, patch('transport.run', return_value=b'') as send:
            folder = Path(tmp)
            with d.writer(folder,g) as write:
                write('unixnu',g.mac.blocks-200000,page)
                self.assertFalse((folder/'upload.tmp').exists())
            self.assertEqual(send.call_args.kwargs['data'],page)
            self.assertTrue(send.call_args.kwargs['binary'])
            self.assertIn('-T',send.call_args.args)
            self.assertNotIn(page,send.call_args.args)

    def test_device_allowlist_and_ranges(self):
        d = object.__new__(transport.Device)
        d.sh = lambda cmd,**kwargs:'0:700' if cmd.startswith('stat ') else '/dev/ux.X0aBc815'
        d.hardware = lambda: None
        d.part = lambda *args: None
        g = table().propose(32,'rebuild').after
        d.total = g.total
        with TemporaryDirectory() as tmp, patch('transport.run') as adb:
            folder = Path(tmp)
            with d.writer(folder,g) as write:
                for name, pos in [('boot_a',0),('vendor_boot_b',0),('boot_b',0),('vbmeta_a',0),
                                  ('init_boot_a',0),('userdata',0),('esp',g.esp.blocks),('unixnu',-1)]:
                    with self.assertRaises(ValueError):
                        write(name,pos,bytes(BLOCK))
            with d.writer(folder,g,gpt_only=True) as write:
                for pos in [0,1,2,3,g.total-1]:
                    with self.assertRaises(ValueError):
                        write('gpt',pos,bytes(BLOCK))
            adb.assert_not_called()


class Integrity(unittest.TestCase):
    def test_charge_requires_matching_build_and_digest(self):
        with patch('firmware.android_ok'),patch('firmware.sha',return_value=firmware.ZUXOS_470), \
                patch('firmware.charger_files',side_effect=AssertionError('wrong pairing')):
            for version in ('ZUXOS_1.5.04.445','ZUXOS_1.5.04.454','未知',None):
                self.assertEqual(firmware.charging(b'same kernel',version=version),{})

    def test_zstd_multiple_frames_and_truncation(self):
        lib = ct.CDLL(str(rootfs.BASE/'tools/libzstd.dll') if rootfs.sys.platform=='win32' else 'libzstd.so.1')
        lib.ZSTD_compress.argtypes = [ct.c_void_p,ct.c_size_t,ct.c_void_p,ct.c_size_t,ct.c_int]
        lib.ZSTD_compress.restype = ct.c_size_t
        def frame(data):
            out = ct.create_string_buffer(len(data)+8192)
            n = lib.ZSTD_compress(out,len(out),data,len(data),3)
            self.assertTrue(0<n<len(out))
            return out[:n]
        with TemporaryDirectory() as folder:
            p = Path(folder)/'root.zst'
            raw = b'a'*(8*MIB)+b'b'*13
            p.write_bytes(frame(raw)+frame(b'foo'))
            self.assertEqual(b''.join(rootfs._zstd(p)),raw+b'foo')
            p.write_bytes(p.read_bytes()[:-1])
            with self.assertRaisesRegex(ValueError,'截断'):
                list(rootfs._zstd(p))
            p.write_bytes(frame(bytes(4096)))
            with self.assertRaises(ValueError):
                rootfs.Root(p,8).verify()
