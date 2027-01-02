"""Offline FAT32 staging. The device is never mounted, existing entries stay in place."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import mmap
from pathlib import Path
import re
import shutil
import struct

from layout import BLOCK, digest, require

EOC = 0x0fffffff
LABEL = b'TB710FU    '


def u16(buf, offset):
    return struct.unpack_from('<H', buf, offset)[0]


def u32(buf, offset):
    return struct.unpack_from('<I', buf, offset)[0]


def initialize(path, size, first):
    """Create a new 4Kn ESP. No formatting of an existing user volume."""
    count = size // BLOCK
    reserved = 32
    fat_secs = (count-reserved+2+1025)//1026
    clusters = count-reserved-2*fat_secs
    require(size % BLOCK == 0 and 65525 <= clusters < 0x0ffffff5
            and fat_secs*BLOCK >= (clusters+2)*4, 'ESP 容量无法创建合规的 4 KiB FAT32')
    boot = bytearray(BLOCK)
    struct.pack_into('<3s8sHBHBHHBHHHIIIHHIHH', boot, 0, b'\xeb\x58\x90', b'MSWIN4.1',
                     BLOCK, 1, reserved, 2, 0, 0, 248, 0, 63, 255, first, count, fat_secs, 0, 0, 2, 1, 6)
    struct.pack_into('<BBBI11s8s', boot, 64, 0x80, 0, 0x29, 0x710F0499, LABEL, b'FAT32   ')
    boot[510:512] = b'\x55\xaa'
    info = bytearray(BLOCK)
    struct.pack_into('<I', info, 0, 0x41615252)
    struct.pack_into('<3I12xI', info, 484, 0x61417272, clusters-1, 3, 0xaa550000)
    with path.open('xb') as f:
        f.truncate(size)
        for i in (0, 6):
            f.seek(i*BLOCK)
            f.write(boot+info)
        for i in (0, 1):
            f.seek((reserved+i*fat_secs)*BLOCK)
            f.write(struct.pack('<III', 0x0ffffff8, EOC, EOC))
        f.seek((reserved+2*fat_secs)*BLOCK)
        f.write(LABEL+b'\x08')


def checksum(short):
    n = 0
    for x in short:
        n = (((n >> 1) | (n << 7)) + x) & 255
    return n


def vfat_name(entries, short):
    if not entries:
        stem, ext = short[:8].rstrip(), short[8:].rstrip()
        return (stem + (b'.'+ext if ext else b'')).decode('cp437')
    chunks = []
    for i, row in enumerate(reversed(entries), 1):
        require(row[0] == i + (64 if i == len(entries) else 0) and row[13] == checksum(short)
                and not row[12] and not u16(row, 26), 'ESP 长文件名序列或校验和异常')
        chunks.append(row[1:11]+row[14:26]+row[28:])
    return b''.join(chunks).decode('utf-16le').rstrip('\uffff\0')


def vfat_entries(name, aliases):
    require(re.fullmatch(r'[a-zA-Z0-9._-]{1,160}', name) and name not in ('.', '..'), '非法 EFI 目标名')
    stem, dot, ext = name.upper().rpartition('.')
    if not dot:
        stem, ext = ext, ''
    short = (stem.ljust(8)+ext.ljust(3)).encode('ascii')
    if len(short) != 11 or '.' in stem or short in aliases:
        for number in range(1, 10000):
            suffix = '~'+str(number)
            alias = stem.replace('.', '')[:8-len(suffix)]+suffix
            short = (alias.ljust(8)+ext[:3].ljust(3)).encode('ascii')
            if short not in aliases:
                break
        else:
            raise ValueError('ESP 短文件名冲突')
    rows = []
    if name != vfat_name([], short):
        raw = name.encode('utf-16le')
        if len(raw) % 26:
            raw += b'\0\0'
            raw += b'\xff' * (-len(raw) % 26)
        for off in range(0, len(raw), 26):
            chunk = raw[off:off+26]
            flags = 64 if off+26 == len(raw) else 0
            rows.insert(0, struct.pack('<B10sBBB12sH4s', flags+off//26+1, chunk[:10], 15, 0,
                                       checksum(short), chunk[10:22], 0, chunk[22:]))
    return short, b''.join(rows)


def record(short, attr, cluster, size=0):
    # 2027-01-01, a valid fixed FAT timestamp for deterministic new entries.
    date = ((2027-1980) << 9) | 33
    return struct.pack('<11sBBB7HI', short, attr, 0, 0, 0, date, date, cluster >> 16, 0, date, cluster & 65535, size)


@dataclass
class Item:
    pos: int
    attr: int
    chain: tuple
    size: int


class Volume:
    def __init__(self, image, *, template=False):
        self.raw = image
        require(len(image) >= 512 and image[510:512] == b'\x55\xaa', '既有 ESP 无 FAT32 签名，拒绝格式化')
        sector, spc, reserved, copies, fixed, small, _, fat16 = struct.unpack_from('<HBHBHHBH', image, 11)
        total, sectors, flags, version, root, info, backup = struct.unpack_from('<IIHHIHH', image, 32)
        require(sector == (512 if template else BLOCK) and spc in (1,2,4,8,16,32,64,128)
                and sector*spc <= 65536 and copies == 2 and fixed == small == fat16 == version == 0
                and flags & 128 == 0 and 0 < info < backup and backup+info < reserved
                and total*sector == len(image) and sectors > 0, 'FAT32 几何参数与分区不匹配')
        require(image[:512] == image[backup*sector:backup*sector+512], 'FAT32 主备引导扇区不一致')
        self.info = (info*sector, (backup+info)*sector)
        self.bps, self.unit = sector, sector*spc
        start, length = reserved*sector, sectors*sector
        self.fats = (start, start+length)
        self.data = start+2*length
        self.count = (len(image)-self.data)//self.unit
        require(65525 <= self.count < 0x0ffffff5 and (self.count+2)*4 <= length
                and image[start:start+length] == image[start+length:self.data], 'FAT32 簇数或双 FAT 校验错误')
        require(self._next(0) >= 0x0ffffff8 and self._next(1) == EOC, 'FAT32 未干净卸载或含磁盘错误')
        self.items = {}
        self.aliases = {}
        self.used = set()
        self.last_free = 2
        self.items[''] = Item(-1, 16, self._chain(root), 0)
        self._visit('')
        for cluster in range(2, self.count+2):
            if cluster not in self.used:
                require(self._next(cluster) in (0, 0x0ffffff7), 'FAT32 存在未引用簇，请先检查原 ESP')

    def _at(self, n):
        return self.data+(n-2)*self.unit

    def _next(self, n):
        return u32(self.raw, self.fats[0]+4*n) & EOC

    def _set(self, n, value):
        for start in self.fats:
            offset = start + n*4
            struct.pack_into('<I', self.raw, offset, (u32(self.raw, offset) & 0xf0000000) | value)

    def _chain(self, n):
        result = []
        while n < 0x0ffffff8:
            require(2 <= n < self.count+2 and n not in self.used, 'FAT32 簇链交叉、越界或循环')
            self.used.add(n)
            result.append(n)
            n = self._next(n)
        require(result, 'FAT32 空簇链')
        return tuple(result)

    def _slots(self, folder):
        for cluster in self.items[folder].chain:
            start = self._at(cluster)
            yield from range(start, start+self.unit, 32)

    def _visit(self, folder):
        require(folder.count('/') < 32, 'FAT32 目录嵌套过深')
        aliases = self.aliases[folder] = set()
        pending = []
        for pos in self._slots(folder):
            row = bytes(self.raw[pos:pos+32])
            if not row[0]:
                break
            if row[0] == 229:
                pending.clear()
                continue
            if row[11] == 15:
                require(len(pending) < 20, '过长的 VFAT 文件名')
                pending.append(row)
                continue
            short = row[:11]
            require(short not in aliases, '重复的 FAT32 短文件名')
            aliases.add(short)
            name = vfat_name(pending, short)
            pending.clear()
            if row[11] & 8 or name in ('.', '..'):
                continue
            key = (folder+'/' if folder else '')+name.casefold()
            require(name and not set('/\\\0').intersection(name) and key not in self.items
                    and len(self.items) < 100000, 'FAT32 名称冲突或目录异常')
            cluster = (u16(row,20) << 16) | u16(row,26)
            size = u32(row,28)
            chain = self._chain(cluster) if cluster else ()
            if row[11] & 16:
                require(chain and not size, 'FAT32 目录记录异常')
            else:
                require((size+self.unit-1)//self.unit == len(chain), 'FAT32 文件长度与簇链不符')
            self.items[key] = Item(pos, row[11], chain, size)
            if row[11] & 16:
                self._visit(key)
        require(not pending, '孤立的 VFAT 文件名')

    def contains(self, path):
        return path.casefold() in self.items

    def read(self, path, limit=256 << 20):
        item = self.items.get(path.casefold())
        require(item and not item.attr & 16 and item.size <= limit, '缺少文件或长度异常 '+path)
        return b''.join(self.raw[self._at(n):self._at(n)+self.unit] for n in item.chain)[:item.size]

    def inventory(self):
        result = {}
        for key, item in self.items.items():
            h = sha256()
            remaining = item.size
            for n in item.chain:
                if not remaining:
                    break
                pos = self._at(n)
                h.update(self.raw[pos:pos+min(self.unit, remaining)])
                remaining -= min(self.unit, remaining)
            result[key] = (item.attr, item.size, h.hexdigest())
        return result

    def _allocate(self, count):
        allocated = []
        while len(allocated) < count:
            n = self.last_free
            require(n < self.count+2, 'ESP 空间不足，未写入设备')
            if not self._next(n):
                allocated.append(n)
            self.last_free += 1
        for i, n in enumerate(allocated):
            self._set(n, allocated[i+1] if i+1 < count else EOC)
            self.used.add(n)
        return tuple(allocated)

    def _add(self, folder, name, attr, chain, size):
        parent = self.items[folder]
        require(parent.attr & 16, 'ESP 文件与目录重名')
        aliases = self.aliases[folder]
        short, long = vfat_entries(name, aliases)
        raw = long + record(short, attr, chain[0], size)
        # Append past the live entries. Never recycle an unrelated deleted entry or its LFN.
        slots = []
        for pos in self._slots(folder):
            if slots or not self.raw[pos]:
                slots.append(pos)
        while len(slots)*32 < len(raw)+32:
            n, = self._allocate(1)
            self._set(parent.chain[-1], n)
            parent.chain += (n,)
            start = self._at(n)
            self.raw[start:start+self.unit] = bytes(self.unit)
            slots.extend(range(start, start+self.unit, 32))
        for i in range(len(raw)//32):
            pos = slots[i]
            self.raw[pos:pos+32] = raw[32*i:32*i+32]
        self.raw[slots[len(raw)//32]] = 0
        aliases.add(short)
        key = (folder+'/' if folder else '')+name.casefold()
        self.items[key] = Item(slots[len(raw)//32-1], attr, chain, size)
        return key

    def put(self, path, data):
        require(data and len(data) <= 256 << 20, 'ESP 文件为空或过大')
        parts = path.split('/')
        folder = ''
        for name in parts[:-1]:
            key = (folder+'/' if folder else '')+name.casefold()
            if key not in self.items:
                chain = self._allocate(1)
                pos = self._at(chain[0])
                parent = self.items[folder].chain[0] if folder else 0
                new = record(b'.          ', 16, chain[0])+record(b'..         ', 16, parent)
                self.raw[pos:pos+self.unit] = new.ljust(self.unit,b'\0')
                self._add(folder, name, 16, chain, 0)
                self.aliases[key] = set()
            require(self.items[key].attr & 16, 'ESP 文件占用了目录名')
            folder = key
        entry = self.items.get(path.casefold())
        needed = (len(data)+self.unit-1)//self.unit
        if entry:
            require(not entry.attr & 17, 'ESP 目标为只读文件或目录 '+path)
            if self.read(path) == data:
                return
            chain = entry.chain[:needed]+self._allocate(max(0, needed-len(entry.chain)))
            for n in entry.chain[needed:]:
                self._set(n, 0)
                self.used.remove(n)
                self.last_free = min(self.last_free, n)
                start = self._at(n)
                self.raw[start:start+self.unit] = bytes(self.unit)
            if entry.chain and len(entry.chain) < needed:
                self._set(entry.chain[-1], chain[len(entry.chain)])
            self._set(chain[-1], EOC)
            entry.chain, entry.size = chain, len(data)
            struct.pack_into('<H', self.raw, entry.pos+20, chain[0] >> 16)
            struct.pack_into('<HI', self.raw, entry.pos+26, chain[0] & 65535, len(data))
        else:
            chain = self._allocate(needed)
            self._add(folder, parts[-1], 32, chain, len(data))
        for i,n in enumerate(chain):
            pos = self._at(n)
            self.raw[pos:pos+self.unit] = data[i*self.unit:(i+1)*self.unit].ljust(self.unit,b'\0')

    def finish(self, *, update=True):
        free = 0
        hint = 0xffffffff
        for n in range(2, self.count+2):
            if not self._next(n):
                free += 1
                hint = min(n, hint)
        for offset in self.info:
            require(u32(self.raw,offset) == 0x41615252 and u32(self.raw, offset+484) == 0x61417272
                    and u32(self.raw,offset+508) == 0xaa550000, 'FAT32 FSInfo 签名异常')
            if update:
                struct.pack_into('<II', self.raw, offset+488, free, hint)
        return free*self.unit


@contextmanager
def volume(path: Path, writable=False):
    with path.open('r+b' if writable else 'rb') as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_WRITE if writable else mmap.ACCESS_READ) as mm:
            yield Volume(mm)
            if writable:
                mm.flush()


def stage(output, entry, files, original=None):
    """Read back the new image and prove that non-target files survived the merge."""
    require(not output.exists(), 'ESP 目标文件已存在')
    if original is not None:
        require(original.stat().st_size == entry.size, '备份 ESP 长度与 GPT 不符')
        with original.open('rb') as source, output.open('xb') as dest:
            shutil.copyfileobj(source, dest, 4 << 20)
    else:
        initialize(output, entry.size, entry.first)
    keys = {path.casefold() for path in files}
    require(len(keys) == len(files), 'ESP 清单中有重复文件名')
    with volume(output, True) as fat:
        before = fat.inventory()
        for path, data in files.items():
            fat.put(path, data)
        changed = [path for path, data in files.items()
                   if before.get(path.casefold(), (None,None,None))[2] != sha256(data).hexdigest()]
        free = fat.finish(update=bool(changed) or original is None)
    with volume(output) as fat:
        after = fat.inventory()
        for path, info in before.items():
            require(path in keys or info == after.get(path), 'ESP 无关文件发生变化 '+path)
        for path, data in files.items():
            require(fat.read(path) == data, 'ESP 合并回读失败 '+path)
    return dict(bytes=entry.size, sha256=digest(output), free=free, changed=changed, files={
        name: dict(bytes=len(data), sha256=sha256(data).hexdigest()) for name,data in files.items()
    }, preserved=sum(bool(k) and k not in keys and not v[0] & 16 for k, v in before.items()))
