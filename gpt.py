"""TB710FU UFS LUN0. Validate both GPT copies and plan changes without device I/O."""
from dataclasses import dataclass
import struct
from uuid import UUID, uuid4
from zlib import crc32

from layout import BLOCK as B, GIB, ROOT_BYTES, plan, require as check

G = GIB // B
ALIGN = (1 << 20) // B
MIN, KEEP = 22, 32
DEFAULT_ESP = 512
ESP_MIN, ESP_MAX = 260, 2048
ZERO = bytes(16)
ANDROID = UUID('1b81e7e6-f50d-419b-a739-2aeef8da3335').bytes_le
LINUX = UUID('0fc63daf-8483-4772-8e79-3d69d8477de4').bytes_le
EFI = UUID('c12a7328-f81f-11d2-ba4b-00a0c93ec93b').bytes_le
HEADER = struct.Struct('<8s4I4Q16sQ3I')
ROW = struct.Struct('<16s16sQQQ72s')


def up(n):
    return (n + ALIGN - 1) // ALIGN * ALIGN


def down(n):
    return n // ALIGN * ALIGN


def capacity(blocks, reserve_mib=1024):
    start, pages = plan(blocks * B, ROOT_BYTES, 4 * GIB, reserve_mib)
    return pages, start


@dataclass(frozen=True)
class Entry:
    number: int
    first: int
    last: int
    kind: bytes
    uid: bytes
    flags: int = 0

    @property
    def blocks(self):
        return self.last + 1 - self.first

    @property
    def size(self):
        return self.blocks * B

    @property
    def node(self):
        return f'sda{self.number}'


class GPT:
    def __init__(self, total, front, back):
        self.total = total
        check(68 < total <= 0xffffffff and 3*B <= len(front) <= 34*B
              and 2*B <= len(back) <= 34*B and len(front) % B == len(back) % B == 0,
              '需要 LUN0 4 KiB 逻辑扇区的主备 GPT')
        check(front[510:512] == b'\x55\xaa' and front[450] == 238 and not any(front[462:510])
              and struct.unpack_from('<II', front, 454) in ((1, total-1), (1, 0xffffffff)),
              '保护 MBR 异常')
        self.raw = (front, back)
        self.positions = []
        copies = []
        for i, buf in enumerate(self.raw):
            hpos = len(buf) - B if i else B
            h = buf[hpos:hpos+B]
            magic, rev, length, crc, res, here, alt, low, high, guid, lba, num, stride, cs = HEADER.unpack_from(h)
            check(magic == b'EFI PART' and rev == 65536 and length == 92 and res == 0 and
                  crc32(h[:16]+bytes(4)+h[20:92]) == crc, 'GPT 头或 CRC 错误')
            check((here, alt) == ((total-1, 1) if i else (1, total-1)) and
                  stride == ROW.size and 1 <= num <= 128 and guid != ZERO, 'GPT 结构异常')
            blocks = (num + 31) // 32
            check((high < lba <= total-1-blocks if i else lba == 2)
                  and 2 + blocks <= low <= high < total-1-blocks, '不支持的 GPT 布局')
            pos = (lba - total) * B + len(buf) if i else lba * B
            check(0 <= pos <= len(buf) - blocks * B, 'GPT 分区表超出备份')
            self.positions.append((hpos, pos, here, lba))
            rows = buf[pos:pos+ROW.size*num]
            check(crc32(rows) == cs, 'GPT 分区表 CRC 错误')
            copies.append((rows, low, high, guid, num))
        check(copies[0] == copies[1], '主备 GPT 不一致，禁止开始新任务')
        self.rows, self.low, self.high, self.guid, self.num = copies[0]
        self.nblocks = blocks
        self.parts = {}
        ids, names = set(), set()
        for j in range(num):
            row = self.rows[j*128:(j+1)*128]
            kind, uid, first, last, flags, label = ROW.unpack(row)
            if kind == ZERO:
                check(not any(row), '空闲 GPT 项有残留')
                continue
            name = label.decode('utf-16le').rstrip('\0')
            check(name and '\0' not in name and name.casefold() not in names and uid not in ids
                  and uid != ZERO and low <= first <= last <= high, 'GPT 名称、GUID 或分区范围异常')
            names.add(name.casefold())
            ids.add(uid)
            self.parts[name] = Entry(j+1, first, last, kind, uid, flags)
        end = low - 1
        for p in sorted(self.parts.values(), key=lambda item: item.first):
            check(p.first > end, 'GPT 分区重叠')
            end = p.last
        self.user = self.parts.get('userdata')
        self.mac = self.parts.get('unixnu')
        self.esp = self.parts.get('esp')
        check(self.user and self.user.kind == ANDROID and {'metadata', 'super'} <= self.parts.keys(),
              '未识别 TB710FU 的 LUN0 布局')
        check('unixnu' not in names or self.mac, 'unixnu 分区名大小写不匹配')
        check(not self.mac or (self.mac.kind == LINUX and not self.mac.flags
              and self.mac.first > self.user.last), 'unixnu 的类型、属性或位置异常')
        systems = [k for k, p in self.parts.items() if p.kind == EFI]
        check(systems == (['esp'] if self.esp else []) and ('esp' not in names or self.esp)
              and (not self.esp or not self.esp.flags), 'ESP 必须唯一，名为 esp 且类型为 EFI System')
        if self.esp:
            check(ESP_MIN << 20 <= self.esp.size <= ESP_MAX << 20, '既有 ESP 大小不在支持范围')
        self.free_ids = sorted(set(range(1, num+1)) - {p.number for p in self.parts.values()})

    @classmethod
    def from_files(cls, front, back):
        first, last = front.read_bytes(), back.read_bytes()
        check(len(first) >= 2*B, '主 GPT 备份不完整')
        return cls(struct.unpack_from('<Q', first, B+32)[0]+1, first, last)

    def writes(self):
        """Write only table sectors and headers, secondary before primary. Never write LBA 0."""
        output = []
        for buf, (h, pos, here, lba) in reversed(list(zip(self.raw, self.positions))):
            output.extend([(lba, buf[pos:pos+self.nblocks*B]), (here, buf[h:h+B])])
        return output

    def _edit(self, changes):
        rows = bytearray(self.rows)
        for name, entry in changes.items():
            j = (entry.number-1)*128
            old = self.parts.get(name)
            if old:
                check(old.number == entry.number and old.kind == entry.kind and old.uid == entry.uid
                      and old.flags == entry.flags, '禁止更改已有分区标识')
                struct.pack_into('<QQ', rows, j+32, entry.first, entry.last)
            else:
                check(entry.number in self.free_ids and not any(rows[j:j+128]), '分区表项已被占用')
                ROW.pack_into(rows, j, entry.kind, entry.uid, entry.first, entry.last,
                              entry.flags, name.encode('utf-16le'))
        out = []
        for raw, (h, pos, _, _) in zip(self.raw, self.positions):
            buf = bytearray(raw)
            buf[pos:pos+len(rows)] = rows
            struct.pack_into('<I', buf, h+88, crc32(rows))
            struct.pack_into('<I', buf, h+16, 0)
            struct.pack_into('<I', buf, h+16, crc32(buf[h:h+92]))
            out.append(bytes(buf))
        result = GPT(self.total, *out)
        check(result.parts == {**self.parts, **changes}, 'GPT 复核出现计划外分区变化')
        return result

    def bounds(self, esp_mib=None):
        """Whole GiB available to unixnu, with existing ESP and unrelated partitions fixed."""
        cost = self._esp_cost(esp_mib)
        stop = down(min([self.high+1] + [p.first for name, p in self.parts.items()
                                        if p.first > self.user.last and name != 'unixnu']))
        if self.mac:
            check(self.mac.first < stop and self.mac.last < stop+ALIGN,
                  'unixnu 前有其他分区，请保留目前布局或单独迁移')
        free = max(0, (stop - up(self.user.last+1) - cost) // G)
        maximum = max(0, (stop - up(self.user.first+KEEP*G) - cost) // G)
        return free, maximum, stop

    def _esp_cost(self, mib):
        if self.esp:
            check(mib is None or self.esp.size == mib << 20, '已有 ESP 将原样复用，不能调整其容量')
            return 0
        mib = DEFAULT_ESP if mib is None else mib
        check(type(mib) is int and ESP_MIN <= mib <= ESP_MAX,
              f'新 ESP 须为 {ESP_MIN}–{ESP_MAX} MiB')
        return mib * ALIGN

    def propose(self, gib=None, mode='free', esp_mib=None, *, old_reserve=1024):
        """Free and rebuild are for new installs. Migrate never moves an existing Data window."""
        check(mode in ('free', 'rebuild', 'keep', 'migrate'), '分区模式错误')
        cost = self._esp_cost(esp_mib)
        check(len(self.free_ids) >= int(not self.mac) + int(not self.esp), 'GPT 没有足够空表项')
        ids = iter(self.free_ids)
        changes = {}
        reserve = 1024
        if mode == 'migrate':
            check(self.mac and not self.esp and gib is None, '迁移需要已有 unixnu 且没有 ESP，不能同时调整容量')
            check(self.mac.last == max(e.last for e in self.parts.values()), '迁移只支持末尾的 unixnu')
            start = up(self.mac.last+1)
            end = down(self.high+1)
            reserve = old_reserve
            if end - start < cost:
                # Keep both Data endpoints. Round the new ESP start up, never steal a Data block.
                check(old_reserve == 1024, '没有足够空闲空间，旧日志预留也无法安全裁剪')
                release = 512 if esp_mib is None else max(0, (start + cost - end) // ALIGN)
                check(0 < release <= old_reserve - 512, '迁移须为日志和导出区保留至少 512 MiB')
                reserve -= release
                mac = self.mac
                changes['unixnu'] = Entry(mac.number, mac.first, mac.last-release*ALIGN,
                                           mac.kind, mac.uid, mac.flags)
                start = up(changes['unixnu'].last+1)
                if esp_mib is None:
                    cost = min(cost, end-start)
            check(ESP_MIN*ALIGN <= cost <= end-start, '旧 Data 后没有足够的连续对齐空间')
            capacity(changes.get('unixnu', self.mac).blocks, reserve)
        elif mode == 'keep':
            reserve = old_reserve
            check(self.mac and gib is None, '复用布局需要已有 unixnu，勿指定新容量')
            capacity(self.mac.blocks, reserve)
            if self.esp:
                return Plan(self, self, mode, reserve)
            start = up(self.mac.last+1)
            check(start + cost <= down(self.high+1), 'unixnu 后无足够空间。保留 Data 请用迁移模式')
        else:
            free, maximum, end = self.bounds(esp_mib)
            rebuild = mode == 'rebuild'
            check(type(gib) is int and MIN <= gib <= (maximum if rebuild else free),
                  f'unixnu 至少 {MIN} GiB。保留 Android 上限 {free} GiB，重建上限 {maximum} GiB')
            check(not rebuild or gib > free or self.mac, '空间充足，请使用保留 Android 模式')
            first = end - cost - gib*G if rebuild else up(self.user.last+1)
            if rebuild:
                user = self.user
                check(user.flags == 0 and first-user.first >= KEEP*G and first != user.last+1,
                      'userdata 受保护、剩余不足或无需重建')
                changes['userdata'] = Entry(user.number, user.first, first-1, user.kind, user.uid)
            number, uid = (self.mac.number, self.mac.uid) if self.mac else (next(ids), uuid4().bytes_le)
            changes['unixnu'] = Entry(number, first, first+gib*G-1, LINUX, uid)
            capacity(gib*G)
            start = end-cost
        if not self.esp:
            changes['esp'] = Entry(next(ids), start, start+cost-1, EFI, uuid4().bytes_le)
        result = self._edit(changes)
        return Plan(self, result, mode, reserve)


@dataclass(frozen=True)
class Plan:
    before: GPT
    after: GPT
    mode: str
    reserve_mib: int

    @property
    def changed(self):
        return self.before.writes() != self.after.writes()

    @property
    def formats_android(self):
        return self.before.user != self.after.user

    @property
    def new_esp(self):
        return self.before.esp is None

    def describe(self):
        result = {}
        for name in ('userdata', 'unixnu', 'esp'):
            old, new = self.before.parts.get(name), self.after.parts[name]
            result[name] = dict(node=new.node, first=new.first, last=new.last,
                                before_bytes=old.size if old else 0, bytes=new.size)
        return result
