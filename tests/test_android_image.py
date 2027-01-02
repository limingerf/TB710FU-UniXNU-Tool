"""Offline Android kernel and boot container regression cases. No device images."""
import gzip
from pathlib import Path
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import bootchain
import firmware
import workflow
from uefi.prepare_esp import stock_inputs
from uefi.tb710fu_android import PAGE, LIMIT, decode_kernel, image_layout, read_kernel


def image(code0=0xfa405a4d, code1=0x1400000f, extent=8192):
    buf = bytearray(128)
    struct.pack_into("<IIQQ", buf, 0, code0, code1, 0, extent)
    buf[56:60] = b"ARM\x64"
    return bytes(buf)


def boot(kernel, version=4, ramdisk=b"", signature=b""):
    data = bytearray(PAGE)
    data[:8] = b"ANDROID!"
    struct.pack_into("<4I", data, 8, len(kernel), len(ramdisk), 0, 1584 if version == 4 else 1580)
    struct.pack_into("<I", data, 40, version)
    if version == 4:
        struct.pack_into("<I", data, 1580, len(signature))
    for part in (kernel, ramdisk, signature):
        if part:
            data.extend(bytes(-len(data) % PAGE) + part)
    return bytes(data)


class AndroidImageTest(unittest.TestCase):
    def test_legacy_launcher_and_large_formerly_unknown_image(self):
        old_fd = firmware.PROFILE_HASHES[12][0]
        large = image(code1=0x148e47ff, extent=44 << 20).ljust(42 << 20, b'\0')
        self.assertEqual(firmware.android_handoff(large, old_fd), (4, 44 << 20))
        with self.assertRaisesRegex(ValueError, '一级'):
            firmware.android_handoff(image(0x14000010, 0), old_fd)

    def test_bootshim_is_not_an_android_kernel(self):
        prefix = image().ljust(192, b'\0')
        fake_fd = bytes(3 << 20)
        carrier = boot(gzip.compress(prefix + fake_fd))
        identity = bootchain.sha(prefix)
        with patch('bootchain.SHIM',identity), patch('uefi.tb710fu_android.SHIM',identity), \
                patch('bootchain.boot_info',return_value=(SimpleNamespace(rollback_index=0), b'key', [], carrier)):
            self.assertTrue(workflow.inspect_boot(carrier)['firmware'])
            with self.assertRaisesRegex(ValueError, 'BootShim'):
                stock_inputs(carrier)
            with self.assertRaisesRegex(ValueError, 'BootShim'):
                bootchain.android_ok(prefix + fake_fd)

    def test_builds(self):
        for size, code in [(0x21fba00, 0x146fa8ca), (0x21c9a00, 0x146f28bb),
                           (0x23bd040, 0x148e47ff), (42 << 20, 0x14000100)]:
            self.assertEqual(image_layout(image(code1=code, extent=0), size),
                             (4, max(36 << 20, size)))
        self.assertEqual(image_layout(image(0x14000010, 0, (40 << 20) + 1), 68),
                         (0, (40 << 20) + PAGE))

    def test_reject_bad_layout(self):
        for data, size in [(image()[:63], 128), (image(), 67), (image(), LIMIT + 1),
                           (image(extent=1 << 32), 128), (image(extent=67), 128),
                           (image(code1=0x1400001f), 128), (image(code1=0x17ffffff), 128),
                           (image(code1=0x9400000f), 128), (image(code1=0x14000000), 128),
                           (boot(image()), 8192)]:
            with self.assertRaises(ValueError):
                image_layout(data, size)

    def test_template_and_donor_are_independent(self):
        stock = boot(image())
        kernel = image(0x14000010, 0)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "kernel"
            for data in (kernel, gzip.compress(kernel), boot(kernel, 3, b"ramdisk"),
                         boot(gzip.compress(kernel), 4, b"ramdisk", b"signature")):
                src.write_bytes(data)
                self.assertEqual(stock_inputs(stock, src), (stock[:PAGE], kernel))
            for data in (boot(kernel, 3), boot(kernel, 4, b"ramdisk"),
                         boot(kernel, 4, signature=b"signature")):
                with self.assertRaises(ValueError):
                    stock_inputs(data, src)
        self.assertEqual(stock_inputs(boot(gzip.compress(image())))[1], image())

    def test_legacy_kernel_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "boot.img"
            for version, page in enumerate((2048, 4096, 16384)):
                header = bytearray(page)
                header[:8] = b"ANDROID!"
                struct.pack_into("<I", header, 8, len(image()))
                struct.pack_into("<II", header, 36, page, version)
                if version:
                    struct.pack_into("<I", header, 1644, 1648 if version == 1 else 1660)
                src.write_bytes(header + image())
                self.assertEqual(read_kernel(src), image())
                struct.pack_into("<I", header, 36, page - 1)
                src.write_bytes(header + image())
                with self.assertRaises(ValueError):
                    read_kernel(src)

    def test_reject_invalid_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "boot.img"
            for data in (boot(b"", ramdisk=b"init"), boot(image())[:-1],
                         boot(image(), 4, b"part", b"signature")[:-1],
                         boot(image(), 5), gzip.compress(image())[:-1],
                         gzip.compress(image()) + b"extra", b"ANDROID!"):
                src.write_bytes(data)
                with self.assertRaises(ValueError):
                    read_kernel(src)

    def test_lz4(self):
        try:
            import lz4.block
            import lz4.frame
        except ImportError:
            self.skipTest("optional python-lz4")
        raw = image()
        frame = lz4.frame.compress(raw)
        legacy = b"\x02\x21\x4c\x18"
        for part in (raw[:64], raw[64:]):
            block = lz4.block.compress(part, store_size=False)
            legacy += struct.pack("<I", len(block)) + block
        for data in (frame, legacy, legacy + struct.pack("<I", len(raw))):
            self.assertEqual(decode_kernel(data), raw)
        for data in (frame[:-1], legacy[:-1], legacy + b"x"):
            with self.assertRaises(ValueError):
                decode_kernel(data)


if __name__ == "__main__":
    unittest.main()
