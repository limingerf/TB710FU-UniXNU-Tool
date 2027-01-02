"""Sparse imitation of TB710FU storage for real transaction and power-loss tests."""
from contextlib import contextmanager
from pathlib import Path
import struct
import edl
from uuid import UUID
import zlib

from gpt import B, GPT, HEADER, ROW, ANDROID, LINUX
from layout import ROOT_BYTES
from offline import Offline
from transport import DISK, SIZES


def table(*, total=61390848, free=0, usernum=14, extra=None, count=32, start=5105064):
    b = bytearray(34*B)
    b[510:512] = b'\x55\xaa'
    b[450] = 238
    struct.pack_into('<II',b,454,1,total-1)
    rows = bytearray(count*128)
    parts = {8:('super',9608,4990343,LINUX),11:('metadata',4990376,5006759,LINUX),
             usernum:('userdata',start,total-6-free,ANDROID)}
    parts.update(extra or {})
    for num,(name,a,z,kind) in parts.items():
        ROW.pack_into(rows,(num-1)*128,kind,UUID(int=300+num).bytes_le,a,z,0,name.encode('utf-16le'))
    back = bytearray(34*B)
    for buf,here,alt,hpos,begin,off in ((b,1,total-1,B,2,2*B),(back,total-1,1,33*B,total-5,29*B)):
        buf[off:off+len(rows)] = rows
        HEADER.pack_into(buf,hpos,b'EFI PART',65536,92,0,0,here,alt,6,total-6,UUID(int=1234).bytes_le,
                         begin,count,128,zlib.crc32(rows))
        struct.pack_into('<I',buf,hpos+16,zlib.crc32(buf[hpos:hpos+92]))
    return GPT(total,bytes(b),bytes(back))


def f2fs(blocks,uid):
    data = bytearray(2*B)
    for off in (1024,5120):
        struct.pack_into('<I',data,off,0xF2F52010)
        struct.pack_into('<I',data,off+16,12)
        struct.pack_into('<Q',data,off+36,blocks-(blocks%512))
        data[off+108:off+124] = uid
    return bytes(data)


class Disk(Offline):
    """Device API double. All reads and writes target this test's temporary directory."""
    offline = False

    def __init__(self, folder, hw, g, *, parts=None, stock_zip=None):
        self.folder, self.hw, self.g = Path(folder),hw,g
        self.folder.mkdir(exist_ok=True)
        self.serial = 'TEST0001'
        self.stock_zip, self.total = stock_zip,g.total
        self.front,self.back = bytearray(g.raw[0].ljust(34*B,b'\0')),bytearray(g.raw[1].rjust(34*B,b'\0'))
        self.trace = []
        self.disconnect = None
        self.chunk_count = 0
        self.boot_ready = True
        self.parts = parts or {}
        self.old_files = {}
        self.userdata = f2fs(g.user.blocks,b'1'*16)
        self.written = set()
        self.unit = self.serial.encode().ljust(B,b'\0')
        self.erased = set()

    def verify(self):
        pass

    def status(self):
        return dict(active=True,successful=self.boot_ready,unbootable=False,retries=4)

    def snapshot(self):
        return GPT(self.total,bytes(self.front),bytes(self.back))

    def part(self,name,entry=None,*,idle=False):
        if entry:
            assert self.g.parts[name] == entry, 'stale kernel mapping '+name
        return self.folder/(name+'.img')

    def read_part(self,name):
        if name in self.written:
            return self.part(name).read_bytes()
        if name in self.parts:
            return self.parts[name]
        if name not in self.old_files:
            self.old_files[name] = super().read_part(name)
        return self.old_files[name]

    def read(self,pos,count,path=DISK):
        if path==DISK:
            if self.g.mac and self.g.mac.first<=pos and pos+count<=self.g.mac.last+1:
                return self.read(pos-self.g.mac.first,count,self.part('unixnu'))
            off = pos if pos<34 else pos-self.total+34
            raw = self.front if pos<34 else self.back
            return bytes(raw[off*B:(off+count)*B])
        if path.stem=='userdata':
            return self.userdata[pos*B:(pos+count)*B]
        if path.stem in SIZES:
            return self.read_part(path.stem)[pos*B:(pos+count)*B]
        if not path.exists():
            return bytes(count*B)
        with path.open('rb') as f:
            f.seek(pos*B)
            data = f.read(count*B)
        return data.ljust(count*B,b'\0')

    def preflight(self,before,after,*,recovery=False):
        assert before.writes()==self.g.writes()
        assert self.boot_ready

    def userdata_node(self,g):
        return self.part('userdata',g.user)

    def factory_id(self,g):
        return edl.unit_record(g,self.serial,self.unit.ljust(8192*B,b'\0'))

    @contextmanager
    def edl_session(self,plan,unit,log):
        assert plan.formats_android
        self.event('edl')
        yield VirtualPort(self,plan)

    def wait_android(self,expected,log,*,reset=False):
        assert reset and self.g.writes()==expected.writes()
        self.event('authorized')
        return self

    def remap(self,expected,allow_reboot,log):
        self.g = self.snapshot()
        assert self.g.writes() == expected.writes()
        self.event('remap')
        return self

    def event(self,kind):
        self.trace.append(kind)
        if self.disconnect==kind or (self.disconnect=='esp-*' and kind.startswith('esp-')):
            self.disconnect = None
            raise ConnectionError('simulated USB disconnect after '+kind)

    @contextmanager
    def writer(self,directory,g,*,gpt_only=False,boot=False):
        assert g.user==self.g.user, 'Android may not move the userdata boundary'
        def write(name,pos,data):
            assert len(data)%B==0
            if gpt_only:
                assert name=='gpt' and (pos,data) in g.writes()
                start = pos if pos<34 else pos-self.total+34
                raw = self.front if pos<34 else self.back
                raw[start*B:start*B+len(data)] = data
                self.event('gpt-'+str(pos))
            else:
                assert name in ('esp','unixnu') or (boot and name=='boot_a')
                assert pos*B+len(data)<=(SIZES[name] if name in SIZES else g.parts[name].size)
                path = self.part(name)
                with path.open('r+b' if path.exists() else 'wb') as f:
                    if name=='esp':
                        f.truncate(g.esp.size)
                    f.seek(pos*B)
                    f.write(data)
                self.written.add(name)
                if name=='unixnu' and pos*B < ROOT_BYTES:
                    self.chunk_count += 1
                self.event(name+'-'+str(pos))
        yield write


class VirtualPort:
    """The rebuild's offline LUN0. Crucially, there is no connection to ADB or a physical COM port."""
    def __init__(self, disk, plan):
        self.d,self.p = disk,plan
        self.wipe = {plan.before.user.first,plan.before.parts['metadata'].first}

    def read(self,pos,count):
        if (pos,count)==(904,1):
            return self.d.unit
        if pos in self.d.erased:
            assert count==edl.SECTORS
            return bytes(edl.RESET_SIZE)
        return self.d.read(pos,count)

    def write(self,pos,data):
        if pos in self.wipe:
            assert pos not in self.d.erased and data==bytes(edl.RESET_SIZE)
            self.d.erased.add(pos)
            self.d.event('erase-'+str(pos))
            return
        assert self.d.erased==self.wipe and (pos,data) in self.p.after.writes()
        offset = pos if pos<34 else pos-self.d.total+34
        raw = self.d.front if pos<34 else self.d.back
        raw[offset*B:offset*B+len(data)] = data
        self.d.event('gpt-'+str(pos))

    def reset(self):
        self.d.g = self.d.snapshot()
        assert self.d.g.writes()==self.p.after.writes()
        self.d.userdata = f2fs(self.d.g.user.blocks,b'2'*16)
        self.d.event('format')
