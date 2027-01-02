"""Personalize only the pinned, unmounted TB710FU Data seed, never a live APFS volume.

The sanitized seed is unencrypted and has a single volume, one uncompressed
block per account plist, and no snapshots. All edits stay inside the existing
allocations. See the Apple File System Reference (j_inode_val_t, j_drec_hashed_key_t,
btree_node_phys_t). Reject other layouts, including upgraded user volumes.
"""
import hashlib
from pathlib import Path
import plistlib
import re
import struct
import uuid

from layout import BLOCK, identity, require

BASE = Path(__file__).resolve().parent
ASSET = BASE/'firmware/opd-data.dbr'
ASSET_SHA = 'dcb79aaf4466f5a6d7b54a6f83debd5a198f8b25a5387990cc49f053e7bea016'
OLD = 'tb710fu'
ACCOUNT, HOME, ADMIN, STAFF = 9782, 9923, 9681, 9687
RECORDS = {ACCOUNT: (1972, 4891, 'tb710fu.plist'), ADMIN: (1965, 4793, 'admin.plist'),
           STAFF: (1965, 4799, 'staff.plist'), HOME: (1981, None, OLD)}
REQUEST = b'{"template":"TB710FU-OPD-ENROLL-v1"}'.ljust(BLOCK, b' ')
MASK = (1 << 60) - 1


def validate_name(name):
    require(isinstance(name,str) and re.fullmatch('[a-z][a-z0-9_-]{0,30}', name)
            and name not in {'root','daemon','nobody','guest','shared','loginwindow'},
            '用户名需以小写英文字母开头，共 1–31 位，可用小写字母、数字、下划线和连字符，不能用系统保留名')
    return name


def checksum(page):
    lo = hi = 0
    for (word,) in struct.iter_unpack('<I',page[8:]):
        lo += word
        hi += lo
    div = 0xffffffff
    low = div - (lo+hi) % div
    return struct.pack('<II',low,div - (lo+low) % div)


def directory_key(parent, name):
    # This seed uses case-insensitive hashed DRECs. Only portable ASCII names enter here.
    crc = 0xffffffff
    for b in name.lower().encode('utf-32le'):
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    raw = name.encode('ascii') + b'\0'
    return struct.pack('<QI', (9<<60)|parent, (crc<<10)&0xfffffc00 | len(raw)) + raw


def tag(key):
    value, = struct.unpack_from('<Q',key)
    return value >> 60, value & MASK


class Seed:
    def __init__(self, raw):
        identity(raw)
        self.raw = bytearray(raw)
        self.pos, self.nodes = {}, {}
        count, = struct.unpack_from('<Q',raw,24)
        cursor = 32 + 16*count
        for i in range(count):
            offset, size = struct.unpack_from('<QQ',raw,32+16*i)
            for block in range(offset//BLOCK,(offset+size)//BLOCK):
                self.pos[block] = cursor
                oid, xid, kind, subtype = struct.unpack_from('<QQII',raw,cursor+8)
                if subtype == 14 and kind in (2,3):
                    # Only the newest reachable catalog nodes of the pinned build are used.
                    self.nodes[oid] = max(self.nodes.get(oid,(0,0)),(xid,block))
                cursor += BLOCK

    def page(self, block):
        off = self.pos[block]
        return bytes(self.raw[off:off+BLOCK])

    def write(self, block, page):
        require(len(page) == BLOCK, 'Data 页长度错误')
        off = self.pos[block]
        self.raw[off:off+BLOCK] = page

    def entries(self, oid):
        pg = self.page(self.nodes[oid][1])
        flags, level, count, start, size = struct.unpack_from('<HHIHH',pg,32)
        require(pg[:8] == checksum(pg) and flags in (0,1,2) and not start and
                count*8 <= size < BLOCK-56 and level <= 2, 'APFS 目录节点结构或校验和异常')
        end = BLOCK - (40 if flags & 1 else 0)
        for i in range(count):
            ko, ks, vo, vs = struct.unpack_from('<4H',pg,56+8*i)
            k, v = 56+size+ko, end-vo
            require(ks >= 8 and vs and k+ks <= v and v+vs <= end, 'APFS 目录记录越界')
            yield pg[k:k+ks], pg[v:v+vs]

    def save(self, oid, rows):
        block = self.nodes[oid][1]
        pg = bytearray(self.page(block))
        flags,level,count = struct.unpack_from('<HHI',pg,32)
        require(len(rows) == count and flags in (0,2) and level <= 1,
                '禁止调整 APFS 树层数或节点条目数')
        table = count*8
        occupied = sum(len(key)+len(val) for key,val in rows)
        free = BLOCK-56-table-occupied
        require(free >= 0, 'APFS 目录节点空间不足')
        pg[40:] = bytes(BLOCK-40)
        ko = vo = 0
        for i,(key,value) in enumerate(rows):
            k = 56+table+ko
            vo += len(value)
            struct.pack_into('<4H',pg,56+8*i,ko,len(key),vo,len(value))
            pg[k:k+len(key)] = key
            pg[BLOCK-vo:BLOCK-vo+len(value)] = value
            ko += len(key)
        struct.pack_into('<8H',pg,40,0,table,ko,free,0xffff,0,0xffff,0)
        pg[:8] = checksum(pg)
        self.write(block, pg)
        require(list(self.entries(oid)) == rows, 'APFS 目录回读不符')

    def rename(self, parent, children, target, old, new):
        parts = [list(self.entries(oid)) for oid in children]
        rows = [row for part in parts for row in part]
        ids = [i for i,(k,v) in enumerate(rows) if tag(k) == (9,parent)]
        require(ids and ids == list(range(min(ids),max(ids)+1)), 'APFS 目录分布不匹配')
        oldkey, newkey = directory_key(parent,old), directory_key(parent,new)
        keys = {rows[i][0]:i for i in ids}
        require(len(keys) == len(ids) and oldkey in keys and (oldkey == newkey or newkey not in keys),
                '用户名与系统账户或已有目录重名')
        i = keys[oldkey]
        require(struct.unpack_from('<Q',rows[i][1])[0] == target, 'APFS 目录指向其他对象')
        if newkey == oldkey:
            return
        rows[i] = (newkey,rows[i][1])
        rows[ids[0]:ids[-1]+1] = sorted((rows[j] for j in ids),
            key=lambda r:(struct.unpack_from('<I',r[0],8)[0] >> 10,r[0][12:].lower()))
        first = {}
        for oid,part in zip(children,parts):
            updated,rows = rows[:len(part)],rows[len(part):]
            if updated[0][0] != part[0][0]:
                first[oid] = (part[0][0],updated[0][0])
            if updated != part:
                self.save(oid,updated)
        if first:
            index = list(self.entries(1874))
            for i,(key,val) in enumerate(index):
                child, = struct.unpack('<Q',val)
                if child in first:
                    before,after = first.pop(child)
                    require(i > 0 and key == before,'APFS 目录分隔键不一致')
                    index[i] = (after,val)
            require(not first,'缺少 APFS 目录索引')
            self.save(1874,index)

    def inode(self, obj, name=None, size=None):
        oid, block, old = RECORDS[obj]
        rows = list(self.entries(oid))
        inode, = [i for i,(key,_) in enumerate(rows) if tag(key) == (3,obj)]
        key, val = rows[inode]
        count, used = struct.unpack_from('<HH',val,92)
        pos = 96 + 4*count
        require(pos+used == len(val) and count == (1 if block is None else 2), 'APFS 文件属性异常')
        header = bytearray(val[:pos])
        data = bytearray()
        length = None
        for j in range(count):
            kind, _, n = struct.unpack_from('<BBH', val,96+4*j)
            part = bytearray(val[pos:pos+n])
            pos += (n+7)&~7
            if kind == 4:
                require(part == old.encode()+b'\0','APFS 账户文件名不匹配')
                if name is not None:
                    part = name.encode('ascii')+b'\0'
            elif kind == 8:
                length, alloc = struct.unpack_from('<QQ',part)
                require(n == 40 and alloc == BLOCK and 0 < length < BLOCK,'账户文件分布异常')
                if size is not None:
                    require(0 < size < BLOCK,'账户文件过长')
                    struct.pack_into('<Q',part,0,size)
                    struct.pack_into('<Q',part,24,size)
            else:
                raise ValueError('出现不支持的 APFS 文件属性')
            struct.pack_into('<H',header,98+4*j,len(part))
            data += part.ljust((len(part)+7)&~7,b'\0')
        if block is not None:
            ex, = [v for k,v in rows if tag(k) == (8,obj)]
            require(struct.unpack_from('<QQ',ex) == (BLOCK,block) and length, '账户记录块不匹配')
        if size is not None or name is not None:
            struct.pack_into('<H',header,94,len(data))
            rows[inode] = (key,bytes(header+data))
            self.save(oid,rows)
        return length

    def accounts(self, name, shadow):
        validate_name(name)
        require(len(shadow) == 275,'系统密码记录格式错误')
        guid = str(uuid.uuid4()).upper()
        pages = {}
        for obj in (ACCOUNT,ADMIN,STAFF):
            block = RECORDS[obj][1]
            record = plistlib.loads(self.page(block)[:self.inode(obj)])
            if obj == ACCOUNT:
                previous, = record['generateduid']
                require(record['uid'] == ['501'] and record['ShadowHashData'] == [bytes(275)]
                        and record['home'] == ['/Users/'+OLD], '管理员模板未脱敏或格式错误')
                for attr in ('name','realname','_writers_hint','_writers_passwd','_writers_realname'):
                    require(record[attr] == [OLD],'账户名记录不匹配')
                    record[attr] = [name]
                record['home'] = ['/Users/'+name]
                record['generateduid'] = [guid]
            else:
                record['users'][record['users'].index(OLD)] = name
                record['groupmembers'][record['groupmembers'].index(previous)] = guid
            blob = plistlib.dumps(record,fmt=plistlib.FMT_BINARY)
            self.write(block,blob.ljust(BLOCK,b'\0'))
            self.inode(obj,name+'.plist' if obj == ACCOUNT else None,len(blob))
            if obj == ACCOUNT:
                record['ShadowHashData'] = [shadow]
                with_hash = plistlib.dumps(record,fmt=plistlib.FMT_BINARY)
                require(len(with_hash) == len(blob), '账户页长度改变')
                pages[block] = with_hash.ljust(BLOCK,b'\0')
        self.inode(HOME,name)
        self.rename(9716,(1967,1969,1975),ACCOUNT,OLD+'.plist',name+'.plist')
        self.rename(9922,(1981,),HOME,OLD,name)
        return pages

    def enrollment_page(self):
        require(self.raw.count(REQUEST) == 1,'缺少唯一的 OPD 初始化页')
        off = self.raw.index(REQUEST)
        block, = [b for b,p in self.pos.items() if p == off]
        return block


def verify(path=ASSET):
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == ASSET_SHA, '平板 Data 模板与发布版本不同')
    return raw
