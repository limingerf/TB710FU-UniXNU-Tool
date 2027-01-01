import hashlib, json, struct, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

import hardware_profile as hp
import tb710fu_tool as tool

BF_STAGE = Path(__file__).resolve().parent


def build_test_fdt(cpu_statuses: dict[int, str | None], mem_runs: list[tuple[int, int]]) -> bytes:
    """Build a minimal valid FDT binary with /cpus and /memory nodes for unit testing."""
    strings = bytearray()
    str_cache: dict[str, int] = {}

    def str_off(s: str) -> int:
        if s not in str_cache:
            str_cache[s] = len(strings)
            strings.extend(s.encode('ascii') + b'\0')
        return str_cache[s]

    body = bytearray()

    def begin(name: str):
        body.extend(struct.pack('>I', hp.FDT_BEGIN_NODE))
        raw = name.encode('ascii') + b'\0'
        body.extend(raw + bytes((-len(raw)) % 4))

    def end():
        body.extend(struct.pack('>I', hp.FDT_END_NODE))

    def prop(name: str, val: bytes):
        body.extend(struct.pack('>III', hp.FDT_PROP, len(val), str_off(name)))
        body.extend(val + bytes((-len(val)) % 4))

    begin('')
    prop('#address-cells', struct.pack('>I', 2))
    prop('#size-cells', struct.pack('>I', 2))

    begin('cpus')
    prop('#address-cells', struct.pack('>I', 1))
    prop('#size-cells', struct.pack('>I', 0))
    for mpidr, status in sorted(cpu_statuses.items()):
        begin(f'cpu@{mpidr:x}')
        prop('device_type', b'cpu\0')
        prop('reg', struct.pack('>I', mpidr))
        if status is not None:
            prop('status', status.encode('ascii') + b'\0')
        end()
    end()

    if mem_runs:
        begin('memory@80000000')
        prop('device_type', b'memory\0')
        reg = b''.join(struct.pack('>QQ', base, size) for base, size in mem_runs)
        prop('reg', reg)
        end()

    end()
    body.extend(struct.pack('>I', hp.FDT_END))

    off_mem_rsvmap = 40
    rsvmap = bytes(16)
    off_struct = off_mem_rsvmap + len(rsvmap)
    off_strings = off_struct + len(body)
    totalsize = off_strings + len(strings)
    header = struct.pack(
        '>10I',
        hp.FDT_MAGIC,
        totalsize,
        off_struct,
        off_strings,
        off_mem_rsvmap,
        17,
        16,
        0,
        len(strings),
        len(body),
    )
    return header + rsvmap + bytes(body) + bytes(strings)


class FakeDevice:
    def __init__(self, total_mib=8, fail_once_at=None):
        self.serial = 'TEST0001'
        self.adb = ['mock-adb', '-s', self.serial]
        self.target = bytearray(total_mib << 20)
        self.tmp_files = {}
        self.fail_once_at = fail_once_at
        self.failed = False
        self.push_count = 0
        self.free_mib = 1024

    def tmp_free_mib(self):
        return self.free_mib

    def push(self, local: Path, remote: str, timeout=600):
        self.push_count += 1
        if self.fail_once_at is not None and self.push_count == self.fail_once_at and not self.failed:
            self.failed = True
            raise ValueError('simulated USB disconnect at 30%')
        self.tmp_files[remote] = Path(local).read_bytes()

    def sh(self, cmd: str, timeout=60):
        if cmd.startswith('rm -f '):
            self.tmp_files.pop(cmd[6:].strip(), None)
            return ''
        if cmd.startswith('sha256sum '):
            p = cmd.split()[1]
            return hashlib.sha256(self.tmp_files[p]).hexdigest() + '  ' + p
        if 'dd if=/tmp/' in cmd and 'of=/dev/block/by-name/unixnu' in cmd:
            parts = dict(tok.split('=', 1) for tok in cmd.split() if '=' in tok)
            data = self.tmp_files[parts['if']]
            seek = int(parts['seek']) << 20
            self.target[seek:seek + len(data)] = data
            return ''
        if 'dd if=/dev/block/by-name/unixnu' in cmd and 'sha256sum' in cmd:
            parts = dict(tok.split('=', 1) for tok in cmd.split() if '=' in tok)
            skip = int(parts.get('skip', 0)) << 20
            cnt = int(parts['count']) << 20
            return hashlib.sha256(self.target[skip:skip + cnt]).hexdigest() + '  -'
        return ''


class TestAllInOne(unittest.TestCase):
    def test_chunked_flash_with_disconnect_and_resume(self):
        total_mib = 6
        fake_root = bytes((i * 37) % 256 for i in range(total_mib << 20))
        fake_sha = hashlib.sha256(fake_root).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            root_img = Path(td) / 'unixnu_test.img'
            root_img.write_bytes(fake_root)
            dev = FakeDevice(total_mib=total_mib, fail_once_at=2)
            with patch.object(tool, 'ROOT_BYTES', len(fake_root)), \
                 patch.object(tool, 'ROOT_MIB', total_mib), \
                 patch.object(tool, 'ROOT_SHA', fake_sha), \
                 patch.object(tool, 'wait_reconnect', return_value=dev):
                tool.flash_root_chunked(dev, root_img, Path(td), chunk_mib=2, resume_skip=False, verify_full=True)
                self.assertTrue(dev.failed)
                self.assertEqual(bytes(dev.target), fake_root)

                # Now simulate partial resume: corrupt last 2 MiB, verify first 2 chunks are skipped
                dev.target[4 << 20:] = b'\x00' * (2 << 20)
                dev.push_count = 0
                tool.flash_root_chunked(dev, root_img, Path(td), chunk_mib=2, resume_skip=True, verify_full=True)
                self.assertEqual(dev.push_count, 1)  # only the 3rd chunk pushed!
                self.assertEqual(bytes(dev.target), fake_root)

    def test_inspect_unixnu_states(self):
        class MiniDev:
            def __init__(self, h0, h1, hsh=''):
                self.h0, self.h1, self.hsh = h0, h1, hsh
            def read(self, pos, count, path=''):
                return self.h0 if pos == 0 else self.h1
            def sh(self, cmd, timeout=60):
                return self.hsh + '  -'

        B = tool.BLOCK
        self.assertEqual(tool.inspect_unixnu(MiniDev(bytes(B), bytes(B)), 10), (True, False, None))
        need, resume, note = tool.inspect_unixnu(MiniDev(b'R' * B, bytes(B)), 10)
        self.assertTrue(need and not resume and '残留' in note)
        self.assertEqual(tool.inspect_unixnu(MiniDev(b'SHNGROOT'.ljust(B, b'\0'), bytes(B), tool.ROOT_SHA), 10), (False, False, None))
        need, resume, note = tool.inspect_unixnu(MiniDev(b'SHNGROOT'.ljust(B, b'\0'), bytes(B), '0' * 64), 10)
        self.assertTrue(need and resume and '断点续刷' in note)

    def test_find_root_image_in_dedicated_folder(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / 'root_image').mkdir()
            f = base / 'root_image' / 'unixnu_minimal.apfs.zst'
            f.write_bytes(b'dummy')
            with patch.object(tool, 'BASE', base):
                self.assertEqual(tool.find_root_image(), f)

    def test_extract_and_upgrade_vendor_from_bf0838d(self):
        if not (BF_STAGE / 'images/vendor.template').is_file():
            self.skipTest('bf0838d stage not present')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            manifest = json.loads((BF_STAGE / 'template.json').read_text(encoding='utf8'))
            with patch.object(tool, 'BASE', BF_STAGE), patch('personalize.BASE', BF_STAGE):
                # Generate a personalized vendor_boot (simulating an already-installed device)
                _, _ = tool.generate(tmp, 100 * tool.GIB, 'TestPass123456', manifest, 'TEST0001')
                old_vendor = (tmp / 'vendor_boot.img').read_bytes()
                old_seed = tool.extract_seed_from_vendor(old_vendor)
                self.assertIsNotNone(old_seed)
                self.assertEqual(len(old_seed), manifest['packed'])
                # Now upgrade vendor_boot while preserving the seed
                up_dir = tmp / 'upgrade'
                up_dir.mkdir()
                upgraded = tool.build_upgraded_vendor(up_dir, old_vendor, 'TEST0001')
                self.assertEqual(len(upgraded), 96 << 20)
                self.assertEqual(tool.extract_seed_from_vendor(upgraded), old_seed)
                # Verify make_vbmeta works with upgraded vendor_boot + boot.img, using AOSP testkey + flags=2
                vb = tool.make_vbmeta(up_dir, BF_STAGE / 'uefi-build/boot.img', up_dir / 'vendor_boot.img')
                self.assertEqual(len(vb), 65536)
                self.assertTrue(vb.startswith(b'AVB0'))
                import os, subprocess
                info = subprocess.check_output(
                    [sys.executable, '-B', str(BF_STAGE / 'tools/avbtool.py'), 'info_image', '--image', str(up_dir / 'vbmeta.img')],
                    env=dict(os.environ, OPENSSL_CONF='NUL'),
                    text=True,
                )
                self.assertIn('2597c218aae470a130f61162feaae70afd97f011', info)
                self.assertIn('Flags:                    2', info)

    def test_fdt_cpu_binning_and_ram_detection(self):
        # 1) 8G reference binning: disabled 0x100, 0x200
        fdt_8g = build_test_fdt(
            {
                0x000: 'okay', 0x100: 'disabled', 0x200: 'disabled', 0x300: 'okay',
                0x400: 'okay', 0x500: 'okay', 0x600: 'okay', 0x700: 'okay',
            },
            [(0x80000000, 2 << 30), (0x880000000, 6 << 30)],
        )
        hw8 = hp.detect_hardware_from_blobs(fdt_8g)
        self.assertEqual(hw8.ram_gib, 8)
        self.assertEqual(hw8.mpidrs, (0x0, 0x300, 0x400, 0x500, 0x600, 0x700))
        self.assertEqual(hw8.disabled_mpidrs, (0x100, 0x200))

        # 2) Second 8G binning: disabled 0x100, 0x300 (status="fail")
        fdt_alt = build_test_fdt(
            {
                0x000: None, 0x100: 'fail', 0x200: 'okay', 0x300: 'fail',
                0x400: 'okay', 0x500: 'okay', 0x600: 'okay', 0x700: 'okay',
            },
            [(0x80000000, 2 << 30), (0x880000000, 6 << 30)],
        )
        hw_alt = hp.detect_hardware_from_blobs(fdt_alt)
        self.assertEqual(hw_alt.mpidrs, (0x0, 0x200, 0x400, 0x500, 0x600, 0x700))
        self.assertEqual(hw_alt.disabled_mpidrs, (0x100, 0x300))

        # 3) Real 12G binning: disabled 0x100, 0x500
        fdt_12g = build_test_fdt(
            {
                0x000: 'okay', 0x100: 'disabled', 0x200: 'okay', 0x300: 'okay',
                0x400: 'okay', 0x500: 'disabled', 0x600: 'okay', 0x700: 'okay',
            },
            [(0x80000000, 2 << 30), (0x880000000, 10 << 30)],
        )
        hw12 = hp.detect_hardware_from_blobs(fdt_12g)
        self.assertEqual(hw12.ram_gib, 12)
        self.assertEqual(hw12.mpidrs, (0x0, 0x200, 0x300, 0x400, 0x600, 0x700))
        self.assertEqual(hw12.disabled_mpidrs, (0x100, 0x500))

        # 4) Fallback to /proc/meminfo when FDT lacks /memory
        fdt_nomem = build_test_fdt(
            {0x000: 'okay', 0x100: 'disabled', 0x200: 'okay', 0x300: 'okay',
             0x400: 'okay', 0x500: 'disabled', 0x600: 'okay', 0x700: 'okay'},
            [],
        )
        hw_fb = hp.detect_hardware_from_blobs(fdt_nomem, 'MemTotal:       11800000 kB\n')
        self.assertEqual(hw_fb.ram_gib, 12)

        # 5) Reject wrong core count (e.g. 8 cores)
        fdt_bad = build_test_fdt({m: 'okay' for m in hp.ALL_SM8650_MPIDRS}, [(0x80000000, 8 << 30)])
        with self.assertRaises(ValueError):
            hp.parse_fdt_cpus(fdt_bad)

    def test_patch_vendor_hardware_12g_and_custom_cpus(self):
        if not (BF_STAGE / 'images/vendor.template').is_file():
            self.skipTest('bf0838d stage not present')
        raw = (BF_STAGE / 'images/vendor.template').read_bytes()
        before = hp.inspect_vendor_hardware(raw)
        self.assertEqual(before['ram_gib'], 8)
        self.assertEqual(before['mpidrs'], (0x0, 0x300, 0x400, 0x500, 0x600, 0x700))
        self.assertNotIn('outside-bs=0', before['boot_args'])

        # Patch to 12G + 12G binning (disabled 0x100, 0x500)
        buf = bytearray(raw)
        mpidrs_12g = (0x0, 0x200, 0x300, 0x400, 0x600, 0x700)
        after12 = hp.patch_vendor_hardware(buf, mpidrs=mpidrs_12g, ram_gib=12)
        self.assertEqual(after12['ram_gib'], 12)
        self.assertEqual(after12['dram_base'], 0x80000000)
        self.assertEqual(after12['dram_size'], 0xA6F600000)
        self.assertEqual(after12['darwinboot_memory_size'], 0x26F600000)
        self.assertEqual(after12['mpidrs'], mpidrs_12g)
        self.assertEqual(after12['cluster_types'], (ord('E'), ord('P'), ord('P'), ord('P'), ord('P'), ord('P')))
        self.assertIn('outside-bs=0', after12['boot_args'])
        self.assertIn('outside-splash-tail=0', after12['boot_args'])
        self.assertLess(len(after12['boot_args'].encode('utf-8')), hp.BOOT_ARGS_LIMIT)

        # Patch to edge case where both E-cores are enabled (0x000, 0x100) and back to 8G
        mpidrs_2e = (0x0, 0x100, 0x300, 0x400, 0x600, 0x700)
        after8 = hp.patch_vendor_hardware(buf, mpidrs=mpidrs_2e, ram_gib=8)
        self.assertEqual(after8['ram_gib'], 8)
        self.assertEqual(after8['dram_size'], 0x980000000)
        self.assertEqual(after8['darwinboot_memory_size'], 0x180000000)
        self.assertEqual(after8['mpidrs'], mpidrs_2e)
        self.assertEqual(after8['cluster_types'], (ord('E'), ord('E'), ord('P'), ord('P'), ord('P'), ord('P')))
        self.assertNotIn('outside-bs=0', after8['boot_args'])
        self.assertNotIn('outside-splash-tail=0', after8['boot_args'])

    def test_generate_and_upgrade_with_12g_profile(self):
        if not (BF_STAGE / 'images/vendor.template').is_file():
            self.skipTest('bf0838d stage not present')
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            manifest = json.loads((BF_STAGE / 'template.json').read_text(encoding='utf8'))
            mpidrs_12g = (0x0, 0x200, 0x300, 0x400, 0x600, 0x700)
            with patch.object(tool, 'BASE', BF_STAGE), patch('personalize.BASE', BF_STAGE):
                tool.generate(
                    tmp,
                    100 * tool.GIB,
                    'TestPass123456',
                    manifest,
                    'TEST0001',
                    mpidrs=mpidrs_12g,
                    ram_gib=12,
                )
                self.assertEqual((tmp / 'boot.img').read_bytes(), (BF_STAGE / 'uefi-build/boot-12g.img').read_bytes())
                v_gen = (tmp / 'vendor_boot.img').read_bytes()
                info = hp.inspect_vendor_hardware(v_gen)
                self.assertEqual(info['ram_gib'], 12)
                self.assertEqual(info['mpidrs'], mpidrs_12g)
                self.assertIn('outside-bs=0', info['boot_args'])

                up_dir = tmp / 'up'
                up_dir.mkdir()
                v_up = tool.build_upgraded_vendor(up_dir, v_gen, 'TEST0001', mpidrs=mpidrs_12g, ram_gib=12)
                info_up = hp.inspect_vendor_hardware(v_up)
                self.assertEqual(info_up['ram_gib'], 12)
                self.assertEqual(info_up['mpidrs'], mpidrs_12g)
                self.assertIn('outside-splash-tail=0', info_up['boot_args'])


if __name__ == '__main__':
    unittest.main()
