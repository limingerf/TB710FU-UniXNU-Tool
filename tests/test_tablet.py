"""Fresh image enrollment and interruption checks. Never operate on a real device."""
import hashlib
import json
import os
import plistlib
import struct
import unittest

import enrollment
from hardware_profile import HardwareInfo, disabled_for_mpidrs
from layout import BLOCK, identity, metadata
from personalize import ADT, SEED, personalize, template
import tablet
from tests.disk import table


def account_record(seed, obj, overlay):
    oid,block,_ = tablet.RECORDS[obj]
    inode, = [v for k,v in seed.entries(oid) if tablet.tag(k)==(3,obj)]
    size = struct.unpack_from('<Q',inode,len(inode)-40)[0]
    return plistlib.loads(overlay.get(block,seed.page(block))[:size])


class Enrollment(unittest.TestCase):
    def test_invalid_account_and_pin(self):
        for name in ('','1user','User','a'*32,'root','shared','a/b','a\n','user@host','名字','guest'):
            with self.assertRaises(ValueError):
                tablet.validate_name(name)
        for pin in (None, '000', '123456789', '0000\n', '１２３４','a123'):
            with self.assertRaises(ValueError):
                enrollment.validate_login('tablet','test-password',pin,True)
        for password in ('short','with\nnewlines','过'*86):
            with self.assertRaises(ValueError):
                enrollment.validate_login('tablet',password,None,False)
        with self.assertRaises(ValueError):
            enrollment.validate_login('tablet','test-password','0012',False)

    @unittest.skipUnless(tablet.ASSET.exists(),'Requires the separately built tablet seed')
    def test_apfs_account_indexes(self):
        raw = tablet.verify()
        for name in ('a','a'*31,'bi','touch_pad-x','admin','tb710fu'):
            seed = tablet.Seed(raw)
            overlay = seed.accounts(name,b'X'*275)
            record = account_record(seed,tablet.ACCOUNT,overlay)
            self.assertEqual(record['name'],[name])
            self.assertEqual(record['home'],['/Users/'+name])
            self.assertEqual(record['uid'],['501'])
            self.assertEqual(record['ShadowHashData'],[b'X'*275])
            for obj in (tablet.ADMIN,tablet.STAFF):
                group = account_record(seed,obj,overlay)
                self.assertEqual(group['users'],['root',name])
                self.assertIn(record['generateduid'][0],group['groupmembers'])
            parent = {struct.unpack('<Q',v)[0]:k for k,v in seed.entries(1874)}
            for directory,nodes,leaf,inode in ((9716,(1967,1969,1975),name+'.plist',tablet.ACCOUNT),
                                               (9922,(1981,),name,tablet.HOME)):
                rows = []
                for oid in nodes:
                    items = list(seed.entries(oid))
                    self.assertEqual(items[0][0],parent[oid])
                    rows.extend((k,v) for k,v in items if tablet.tag(k)==(9,directory))
                hashes = [struct.unpack_from('<I',k,8)[0]>>10 for k,v in rows]
                self.assertEqual(hashes,sorted(hashes))
                key = tablet.directory_key(directory,leaf)
                self.assertEqual(struct.unpack_from('<Q',dict(rows)[key])[0],inode)

    @unittest.skipUnless(tablet.ASSET.exists(),'Requires the separately built tablet seed')
    def test_credentials_only_on_persistent_pages(self):
        ids = (0,512,768,1024,1536,1792)
        hw = HardwareInfo(12,'mock',ids,disabled_for_mpidrs(ids),'')
        part = table().propose(64,'rebuild',512).after.mac
        previous = None
        password = 'test-synthetic-独立'
        for pin in (None,'001247','001247'):
            files = template()
            _,meta,pages = personalize(files,'TEST0001',hw,password,part,username='qa_tablet',pin=pin)
            size,seed_id = identity(files[SEED])
            self.assertEqual(meta,metadata(size//BLOCK,seed_id))
            seed = tablet.Seed(files[SEED])
            rec = account_record(seed,tablet.ACCOUNT,{})
            self.assertEqual(rec['ShadowHashData'],[bytes(275)])
            self.assertEqual(seed.page(seed.enrollment_page()),tablet.REQUEST)
            rec = account_record(seed,tablet.ACCOUNT,pages)
            shadow = plistlib.loads(rec['ShadowHashData'][0])['SALTED-SHA512-PBKDF2']
            self.assertEqual(shadow['entropy'],hashlib.pbkdf2_hmac(
                'sha512',password.encode(),shadow['salt'],shadow['iterations'],128))
            self.assertEqual(len(pages),1+int(pin is not None))
            self.assertNotIn(password.encode(),files[SEED])
            for page in pages.values():
                self.assertNotIn(password.encode(),page)
                self.assertNotIn(page,files[SEED])
            if pin:
                doc = json.loads(pages[seed.enrollment_page()])
                self.assertEqual(doc['platform'],enrollment.platform_uuid(files[ADT]))
                self.assertEqual(doc['pinSlot']['pinLength'],6)
                self.assertNotEqual(previous,doc['pinSlot']['ciphertext'])
                previous = doc['pinSlot']['ciphertext']

    @unittest.skipUnless(os.name == 'nt','Windows DPAPI')
    def test_resume_requires_original_metadata(self):
        pages = {4891:os.urandom(BLOCK),106981:os.urandom(BLOCK)}
        meta,data = enrollment.prepare_pages(metadata(1<<20,'aa'*32),pages)
        self.assertNotIn(pages[4891],data)
        self.assertEqual(enrollment.open_pages(meta,data),pages)
        wrong = meta[:-1]+b'\1'
        with self.assertRaises(ValueError):
            enrollment.open_pages(wrong,data)
        with self.assertRaises(ValueError):
            enrollment.open_pages(meta,data[:-4])


if __name__ == '__main__':
    unittest.main()
