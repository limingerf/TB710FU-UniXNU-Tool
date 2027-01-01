"""No real fastboot invocations. Simulated protocol and binding tests."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import fastboot_esp as fb
from layout import GIB, MIB, digest
from rootfs import sha

SERIAL = 'TEST0001'
STATE = {**fb.REQUIRED,'partition-size:userdata':118*GIB,'partition-size:unixnu':96*GIB,
         'partition-size:esp':511*MIB,'max-download-size':768*MIB}


class FastbootTests(unittest.TestCase):
    def test_probe_only_reads_known_vars(self):
        with patch.object(fb,'identify',return_value=SERIAL):
            fake = fb.Fastboot(SERIAL)
            def answer(verb,key):
                self.assertEqual(verb,'getvar')
                value = STATE[key]
                if isinstance(value,int):
                    value = hex(value)
                return 0,f'(bootloader) {key}: {value}\nFinished.'
            fake._send = answer
            self.assertEqual(fake.probe(),STATE)
            for key,value in [('product','other'),('current-slot','b'),('is-userspace','yes'),
                              ('unlocked','no'),('slot-successful:a','no'),('battery-soc-ok','no'),
                              ('logical-block-size',512),('partition-size:esp',128*MIB),
                              ('max-download-size',260*MIB)]:
                with self.assertRaises(ValueError):
                    fb.validate({**STATE,key:value})

    def test_transport_never_writes_boot_or_slots(self):
        fake = object.__new__(fb.Fastboot)
        fake.serial = SERIAL
        with patch('fastboot_esp.subprocess.run') as run:
            for args in [('reboot',),('set_active','a'),('flash','boot_a',Path('esp.img')),
                         ('flash','esp',Path('other.img')),('fetch','userdata',Path('read.img')),
                         ('flash','vbmeta_a',Path('esp.img')),('getvar','all')]:
                with self.assertRaises(ValueError):
                    fake._send(*args)
            run.assert_not_called()

    def test_no_fetch_fallback_after_data_or_real_io_failure(self):
        fake = object.__new__(fb.Fastboot)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'read.img'
            fake._send = lambda *args:(1,'Unable to get max-fetch-size. Device does not support fetch command.')
            self.assertFalse(fake.fetch(path,4096))
            fake._send = lambda *args:(1,'USB error')
            with self.assertRaises(ValueError):
                fake.fetch(path,4096)
            def partial(*args):
                path.write_bytes(b'partial')
                return 1,'unsupported'
            fake._send = partial
            with self.assertRaises(ValueError):
                fake.fetch(path,4096)

    def test_bound_receipt_or_reject(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder/'original.img'
            source.write_bytes(b'same tablet test fixture')
            expected = digest(source)
            first = dict(before=STATE,partition='esp',device_sha256=sha(SERIAL.encode()),sha256=expected,
                         timestamp='2027-01-01T14:46:48+00:00')
            last = dict(after=STATE,esp_send_and_write=True,fastboot_exit_code=0,sha256=expected)
            fb._save(folder/'flash-request.json',first)
            fb._save(folder/'flash-result.json',last)
            self.assertEqual(fb.receipt(folder,source,SERIAL,STATE),(source,expected))
            with self.assertRaises(ValueError):
                fb.receipt(folder,source,'TEST0002',STATE)
            with self.assertRaises(ValueError):
                fb.receipt(folder,source,SERIAL,{**STATE,'partition-size:unixnu':90*GIB})
            previous = folder/'fastboot-older'
            previous.mkdir()
            older = dict(first,time='2026-12-29 10:01:29',sha256=sha(b'earlier'))
            del older['timestamp']
            fb._save(previous/'flash-request.json',older)
            self.assertEqual(fb.receipt(folder,source,SERIAL,STATE,folder),(source,expected))
            recent = folder/'fastboot-newer'
            recent.mkdir()
            fb._save(recent/'flash-request.json',dict(first,timestamp='2027-01-01T15:41:08+00:00',
                                                       sha256=sha(b'newer')))
            with self.assertRaisesRegex(ValueError,'更新的 ESP'):
                fb.receipt(folder,source,SERIAL,STATE,folder)
            source.write_bytes(b'changed since previous flash')
            with self.assertRaises(ValueError):
                fb.receipt(folder,source,SERIAL,STATE)

    def test_flash_success_requires_both_lines(self):
        fake = object.__new__(fb.Fastboot)
        fake.serial = SERIAL
        binding = (SERIAL,object())
        with TemporaryDirectory() as tmp, patch.object(fb,'identify',return_value=SERIAL), \
                patch.object(fb,'check_cores'):
            path = Path(tmp)/'esp.img'
            path.write_bytes(b'fixture')
            send = "Sending 'esp' (523264 KB)   OKAY [ 1s]\n"
            write = "Writing 'esp'               OKAY [ 0.2s]\n"
            with patch.object(fake,'_send',return_value=(0,send+write)) as proc:
                with self.assertRaisesRegex(ValueError,'核心表'):
                    fake.flash(path,digest(path))
                proc.assert_not_called()
                self.assertEqual(fake.flash(path,digest(path),binding=binding),sha((send+write).encode()))
                proc.assert_called_once_with('flash','esp',path)
            for rc,out in [(1,send+write),(0,send),(0,write),(0,send+write+"Writing 'boot_a' OKAY")]:
                with patch.object(fake,'_send',return_value=(rc,out)),self.assertRaises(ValueError):
                    fake.flash(path,digest(path),binding=binding)
