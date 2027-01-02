"""Only offline data. Check changes to interrupted updates and pre-signed records."""
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bootchain
import jobs
from layout import BLOCK, MIB
from rootfs import sha


class InterruptedESP(unittest.TestCase):
    def test_in_flight_chunk(self):
        old,new = b'o'*(4*BLOCK),b'n'*(4*BLOCK)
        for k in range(5):
            start = k*BLOCK
            self.assertTrue(jobs.interrupted_chunk(new[:start]+old[start:],old,new))
        self.assertFalse(jobs.interrupted_chunk(new[:1]+old[1:],old,new))
        self.assertFalse(jobs.interrupted_chunk(old[:BLOCK]+new[BLOCK:],old,new))
        self.assertFalse(jobs.interrupted_chunk(b'x'*len(new),old,new))

    def test_external_change_in_downstream_chunk(self):
        old = bytes(3*MIB)
        new = b'h'*MIB+b'x'*MIB+b'y'*MIB
        area = SimpleNamespace(size=len(old))
        plan = SimpleNamespace(after=SimpleNamespace(esp=area))
        with TemporaryDirectory() as temp:
            base = Path(temp)
            (base/'esp-before.img').write_bytes(old)
            (base/'esp-new.img').write_bytes(new)
            job = jobs.Job(base,dict(chunk_mib=1),plan,print)
            def check(blob):
                read = lambda start,count,path:blob[start*BLOCK:(start+count)*BLOCK]
                mock = SimpleNamespace(part=lambda *a,**k:None,read=read,
                                       hash_blocks=lambda path,start,count:sha(read(start,count,path)))
                job._check_esp_resume(mock)
            check(old)
            check(new)
            check(old[:MIB]+new[MIB:2*MIB+BLOCK]+old[2*MIB+BLOCK:])
            # New header before the tail, arbitrary data, or an out-of-order tail.
            for other in (new[:MIB]+old[MIB:],old[:-1]+b'z',old[:2*MIB]+new[2*MIB:]):
                with self.assertRaisesRegex(ValueError,'计划外'):
                    check(other)


class PublicBootRecords(unittest.TestCase):
    def test_corrupt_catalog_is_not_a_signing_fallback(self):
        with TemporaryDirectory() as temp, patch.object(bootchain,'CATALOG',Path(temp)/'file.json'):
            self.assertEqual(bootchain.signature_catalog(),{})
            bootchain.CATALOG.write_text('{}')
            with self.assertRaisesRegex(ValueError,'签名清单'):
                bootchain.signature_catalog()

    def test_detached_metadata_bound_to_inputs_and_length(self):
        unsigned = b'a'*BLOCK
        meta = b'm'*256
        footer = bootchain.avb.AvbFooter()
        footer.vbmeta_offset = footer.original_image_size = len(unsigned)
        footer.vbmeta_size = len(meta)
        encode = lambda b:b64encode(b).decode('ascii')
        with patch.object(bootchain,'BOOT_SIZE',4*BLOCK):
            full = (unsigned+meta).ljust(4*BLOCK-64,b'\0')+footer.encode()
            row = dict(unsigned=sha(unsigned),signed=sha(full),vbmeta=encode(meta),footer=encode(footer.encode()))
            self.assertEqual(bootchain.attach_signature(unsigned,row),full)
            with self.assertRaises(ValueError):
                bootchain.attach_signature(b'b'*BLOCK,row)
            footer.vbmeta_offset += BLOCK
            for bad in (dict(row,vbmeta=encode(b'x'*256)),dict(row,footer=encode(footer.encode())),
                        dict(row,signed=sha(b''))):
                with self.assertRaises(ValueError):
                    bootchain.attach_signature(unsigned,bad)
