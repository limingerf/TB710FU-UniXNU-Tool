"""FDT regression tests from the upstream toolkit, plus current ESP checks."""
import struct
import unittest
from unittest.mock import patch

import hardware_profile as hp
from firmware import Firmware, PROFILE, load_kernel
from gpt import G
from layout import BLOCK, GIB, identity, metadata, verify_data
from personalize import ADT, CONFIG, SEED, config_info, personalize, template
from tests.disk import table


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


class TestAllInOne(unittest.TestCase):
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

    def test_fdt_conflicting_meminfo(self):
        fdt = build_test_fdt({m:'okay' for m in (0,512,768,1024,1536,1792)},[(0x80000000,8*GIB)])
        with self.assertRaises(ValueError):
            hp.detect_hardware_from_blobs(fdt,'MemTotal: 11000000 kB')
        with self.assertRaises(ValueError):
            hp.parse_fdt_cpus(fdt[:-5])

    def test_template_profiles_and_migration(self):
        import secrets
        old = table(extra={15:('unixnu',35176448,61390842,__import__('gpt').LINUX)},free=26214395)
        p = old.propose(mode='migrate')
        self.assertEqual(p.after.esp.size,511 << 20)
        self.assertEqual(p.after.esp.first,61259776)
        self.assertEqual(p.reserve_mib,512)
        for gb,cpus in [(8,(0,768,1024,1280,1536,1792)), (12,(0,512,768,1024,1536,1792))]:
            assets = template()
            self.assertNotIn('EFI/UniXNU/Payloads/kernel.macho',assets)
            hw = hp.HardwareInfo(gb,'mock',cpus,hp.disabled_for_mpidrs(cpus),'')
            # Geometry is also testable in a source-only checkout. Full tablet enrollment is
            # tested separately against the sealed OPD seed.
            with patch('tablet.verify',return_value=assets[SEED]):
                offset,meta,initial = personalize(assets,'TEST0001',hw,secrets.token_hex(10),old.mac)
            self.assertEqual(list(initial),[4891])
            info = hp.inspect_adt(assets[ADT])
            self.assertEqual((info['ram_gib'],info['mpidrs']),(gb,cpus))
            args,reserve = config_info(assets[CONFIG])
            self.assertLess(len(args),1020)
            self.assertTrue({'outside-bs=0','outside-splash-tail=0'} <= set(args.split()))
            self.assertEqual(reserve,1024)
            seed = assets[SEED]
            start,end = verify_data(meta[:BLOCK],seed,old.mac,1024,p.after.mac,512)
            self.assertEqual(start,old.mac.first+offset)
            self.assertEqual(end,old.mac.last+1-G)
            with self.assertRaises(ValueError):
                verify_data(meta[:BLOCK],seed,old.mac,1024,p.after.mac,1024)
            with self.assertRaises(ValueError):
                verify_data(bytes(BLOCK),seed,old.mac,1024,p.after.mac,512)
            with self.assertRaises(ValueError):
                verify_data(metadata(identity(seed)[0]//BLOCK,'00'*32)[:BLOCK],seed,old.mac,1024,p.after.mac,512)

    def test_reject_incompatible_persistence(self):
        cfg = template()[CONFIG]
        for extra in (b'data-reset=1',b'log-reserve=512 log-reserve=1024',b'log-reserve=0',
                      b'tb710fu-data-partition=userdata',b'tb710fu-root-partition=super'):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                config_info(cfg.replace(b'data-persist=2',b'data-persist=2 '+extra))

    @unittest.skipUnless((PROFILE/'kernel.macho.lzma').is_file(),'requires local build artifacts')
    def test_real_builds(self):
        fw8,fw12 = Firmware.load(8),Firmware.load(12)
        self.assertNotEqual(fw8.fd,fw12.fd)
        self.assertNotEqual(fw8.menu,fw12.menu)
        self.assertTrue(load_kernel())
        with self.assertRaises(ValueError):
            Firmware.load(8,PROFILE/'macos-esp-12gb')
