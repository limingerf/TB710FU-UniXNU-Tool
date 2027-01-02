"""File-only coverage for the seven raw parts of the 27.3 Zstandard stream."""
import ctypes as ct
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import rootfs


class SplitRootTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        folder = self.base/'root_image'
        folder.mkdir()
        self.paths = tuple(folder/n for n in rootfs.PART_NAMES)
        # Split inside a frame header and its payload, with no decompressor reset.
        self.raw = bytes(range(256))*2048
        lib = ct.CDLL(str(rootfs.BASE/'tools/libzstd.dll') if rootfs.sys.platform=='win32' else 'libzstd.so.1')
        lib.ZSTD_compress.argtypes = [ct.c_void_p,ct.c_size_t,ct.c_void_p,ct.c_size_t,ct.c_int]
        lib.ZSTD_compress.restype = ct.c_size_t
        out = ct.create_string_buffer(len(self.raw)+8192)
        n = lib.ZSTD_compress(out,len(out),self.raw,len(self.raw),3)
        self.assertTrue(64<n<len(out))
        self.compressed = out[:n]
        offsets = (0,2,7,11,n//4,n//2,n-3,n)
        specs = []
        for path,a,b in zip(self.paths,offsets,offsets[1:]):
            piece = self.compressed[a:b]
            path.write_bytes(piece)
            specs.append((len(piece),rootfs.sha(piece)))
        self.enterContext(patch.object(rootfs,'PART_SPECS',tuple(specs)))

    def test_stream_across_parts_and_reopen_from_later_selection(self):
        self.assertEqual(rootfs.find_root_image(base=self.base),self.paths[0])
        self.assertEqual(rootfs.find_root_image(self.paths[-1]),self.paths[0].resolve())
        image = rootfs.Root(self.paths[-1],1,log=lambda _:None)
        self.assertEqual(b''.join(image._stream()),self.raw)
        self.assertEqual(b''.join(image._stream()),self.raw)
        self.assertEqual(set(self.paths[0].parent.iterdir()),set(self.paths))

    def test_incomplete_set_never_falls_back_to_another_image(self):
        self.paths[0].unlink()
        (self.base/'images').mkdir()
        (self.base/'images'/rootfs.ZST_NAME).write_bytes(self.compressed)
        with self.assertRaisesRegex(ValueError,r'缺少.*\.001'):
            rootfs.find_root_image(base=self.base)

    def test_truncated_or_changed_part_names_the_download_to_replace(self):
        original = self.paths[3].read_bytes()
        self.paths[3].write_bytes(original[:-1])
        with self.assertRaisesRegex(ValueError,r'\.004 大小'):
            rootfs.find_root_image(base=self.base)
        self.paths[3].write_bytes(original)
        image = rootfs.Root(self.paths[0],1,log=lambda _:None)
        self.paths[3].write_bytes(bytes(len(original)))
        with self.assertRaisesRegex(ValueError,r'\.004'):
            list(image._stream())

    def test_single_file_and_split_input_are_ambiguous(self):
        full = self.paths[0].with_name(rootfs.ZST_NAME)
        full.write_bytes(self.compressed)
        with self.assertRaisesRegex(ValueError,'多份'):
            rootfs.find_root_image(base=self.base)
        self.assertEqual(rootfs.find_root_image(full),full.resolve())
        self.assertEqual(b''.join(rootfs._zstd(full)),self.raw)
