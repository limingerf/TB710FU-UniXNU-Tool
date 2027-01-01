"""TB710FU 4K GPT. No device I/O in this module."""
from dataclasses import dataclass
import struct
from uuid import UUID, uuid4
from zlib import crc32

B=4096
G=1<<18
ALIGN=256
ROOT=17603493888//B
MIN=22
KEEP=32  # conservative minimum GiB for rebuilt Android
ZERO=bytes(16)
ANDROID=UUID('1b81e7e6-f50d-419b-a739-2aeef8da3335').bytes_le
LINUX=UUID('0fc63daf-8483-4772-8e79-3d69d8477de4').bytes_le

def check(ok,why):
    if not ok: raise ValueError(why)

def capacity(blocks):
    pages=(blocks-G-ROOT-1024-1)*32768//32769
    check(pages>=4*G,'Data 不足 4 GiB，RC1 无法安装')
    return pages,blocks-G-1-pages-(pages+32767)//32768

@dataclass(frozen=True)
class Entry:
    number:int
    first:int
    last:int
    @property
    def blocks(self): return self.last-self.first+1

class GPT:
    def __init__(self,total,front,back):
        self.total=total
        self.raw=(front,back)
        check(68<total<=0xffffffff and len(front)==len(back)==34*B,'磁盘或备份长度错误')
        check(front[510:512]==b'\x55\xaa' and front[450]==238 and not any(front[462:510])
              and struct.unpack_from('<II',front,454) in ((1,total-1),(1,0xffffffff)),'保护 MBR 异常')
        entries=[]
        fields=[]
        for i,buf in enumerate(self.raw):
            h=buf[-B:] if i else buf[B:2*B]
            magic,rev,length,crc,res,here,alt,low,high,guid,lba,num,stride,cs=struct.unpack_from('<8s4I4Q16sQ3I',h)
            check(magic==b'EFI PART' and rev==65536 and length==92 and res==0 and
                  crc32(h[:16]+bytes(4)+h[20:92])==crc,'GPT 头或校验错误')
            check((here,alt)==((total-1,1) if i else (1,total-1)) and
                  stride==128 and 1<=num<=128 and guid!=ZERO,'GPT 结构异常')
            blocks=(num+31)//32
            check((high<lba<=total-1-blocks and lba>=total-34 if i else lba==2)
                  and 2+blocks<=low<=high<total-1-blocks,
                  '不支持的 GPT 布局')
            pos=(lba-total+34 if i else 2)*B
            if i:self.back_lba=lba
            rows=buf[pos:pos+128*num]
            check(crc32(rows)==cs,'GPT 分区表 CRC 不符')
            entries.append(rows)
            fields.append((low,high,guid,num))
        check(entries[0]==entries[1] and fields[0]==fields[1],'主备 GPT 不一致，请先恢复')
        self.rows=entries[0]
        self.low,self.high,self.guid,self.num=fields[0]
        self.nblocks=blocks
        self.parts={}
        ids=set()
        names=set()
        for j in range(self.num):
            r=self.rows[j*128:j*128+128]
            if r[:16]==ZERO:
                check(not any(r),'空闲 GPT 项仍有残留，已停止')
                continue
            name=r[56:].decode('utf-16le').rstrip('\0')
            uid=r[16:32]
            a,b=struct.unpack_from('<QQ',r,32)
            check(name and '\0' not in name and name.casefold() not in names and uid not in ids
                  and uid!=ZERO and low<=a<=b<=high,'GPT 分区重复或范围异常')
            names.add(name.casefold())
            ids.add(uid)
            self.parts[name]=Entry(j+1,a,b)
        end=low-1
        for part in sorted(self.parts.values(),key=lambda p:p.first):
            check(part.first>end,'GPT 分区重叠')
            end=part.last
        u=self.parts.get('userdata')
        check(u and u.number==14 and self.rows[13*128:13*128+16]==ANDROID
              and self.parts.get('metadata') and self.parts.get('super'),'不是已支持的 TB710FU userdata 布局')
        self.user=u
        self.mac=self.parts.get('unixnu')
        check(('unixnu' not in names or self.mac) and (not self.mac or self.mac.first>u.last),'unixnu 异常')
        if not self.mac:
            check(u.last==end and self.num>=15 and not any(self.rows[14*128:15*128]),
                  'userdata 后已有其他分区或 15 号项被占用')
        self.start=(u.last+ALIGN)//ALIGN*ALIGN
        self.stop=(high+1)//ALIGN*ALIGN
        self.free=max(0,(self.stop-self.start)//G)
        self.maximum=max(0,(self.stop-u.first-KEEP*G)//G)

    def create(self,gib,rebuild=False):
        check(not self.mac,'已有 unixnu，禁止覆盖或调整')
        return self._plan(gib,rebuild)

    def resize(self,gib,rebuild=False):
        check(self.mac and self.mac.number==15 and self.rows[14*128:14*128+16]==LINUX
              and not any(self.rows[14*128+48:14*128+56])
              and all(p.last<self.user.first for k,p in self.parts.items() if k not in ('userdata','unixnu')),
              '仅支持末尾连续排列的 sda14 userdata、sda15 unixnu，且 unixnu 须为普通 Linux 分区')
        return self._plan(gib,rebuild)

    def _plan(self,gib,rebuild):
        check(type(gib)==int and MIN<=gib<=(self.maximum if rebuild else self.free),'容量超出允许范围')
        check(self.mac or not rebuild or gib>self.free,'空闲区足够，请采用保留数据模式')
        rows=bytearray(self.rows)
        start=self.stop-gib*G if rebuild else self.start
        check(self.mac!=Entry(15,start,start+gib*G-1),'与当前分区完全相同，无需重分')
        if rebuild:
            check(start-self.user.first>=KEEP*G and start!=self.user.last+1,'无需改变 userdata，请选择保留 Android')
            struct.pack_into('<Q',rows,13*128+40,start-1)
        rows[14*128:15*128]=struct.pack('<16s16sQQQ72s',LINUX,uuid4().bytes_le,start,
                                         start+gib*G-1,0,'unixnu'.encode('utf-16le'))
        out=[]
        for i,raw in enumerate(self.raw):
            buf=bytearray(raw)
            pos=(self.back_lba-self.total+34 if i else 2)*B
            h=(33 if i else 1)*B
            buf[pos:pos+len(rows)]=rows
            struct.pack_into('<I',buf,h+88,crc32(rows))
            struct.pack_into('<I',buf,h+16,0)
            struct.pack_into('<I',buf,h+16,crc32(buf[h:h+92]))
            out.append(bytes(buf))
        result=GPT(self.total,*out)
        check(result.mac==Entry(15,start,start+gib*G-1) and start%ALIGN==0 and
              (result.mac.last+1)%ALIGN==0 and result.mac.last<=self.high,'新分区未对齐')
        allowed=set(range(14*128,15*128))
        if rebuild: allowed.update(range(13*128+40,13*128+48))
        check(all(a==b or j in allowed for j,(a,b) in enumerate(zip(self.rows,result.rows))),'其他 GPT 项变化')
        return result

    def writes(self):
        # Only entry blocks + header, never write the entire 34-sector backups.
        n=self.nblocks
        start=(self.back_lba-self.total+34)*B
        return [(self.back_lba,self.raw[1][start:start+n*B]),(self.total-1,self.raw[1][-B:]),
                (2,self.raw[0][2*B:(2+n)*B]),(1,self.raw[0][B:2*B])]
