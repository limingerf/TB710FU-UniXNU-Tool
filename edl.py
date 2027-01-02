"""TB710FU rebuild only. The Windows 9008 session is started from an authorized Android job.

No standalone EDL entry, rawprogram input, LUN selection, boot chain, provisioning or slot commands.
"""
from contextlib import contextmanager
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from gpt import GPT
from layout import BLOCK, MIB, digest, require
from rootfs import sha
from transport import BASE, run

DIRECTORY = BASE/'firmware/edl'
PROGRAMMER = 'xbl_s_devprg_ns.melf'
DRIVER = 'QDLoader-9008.cab'
FILES = {
    PROGRAMMER: 'ad4689b1c52458250d46829ee46a89ec974e69f8e82eee8d4950427919e0b9eb',
    'QSaharaServer.exe': '42a5cdd3daa1798099625962a569a72656f28dd7d408be0e532bb12ee35ec4aa',
    'fh_loader.exe': 'dea55ec366c9b9a85c6b16b91b6796d8bace3c834850d7307ae17cacb91c5145',
    'xerces-c_3_1.dll': '0f7917d4b7308668a4c63b3cd1603b94c9fe944c0f93ea9810df2121fc8ea01d',
    DRIVER: '47b5301dce3e1639c10b8071b381227ce5237fa87973ff0282893d4e03e52fe5',
}
RESET_SIZE = 64*MIB
SECTORS = RESET_SIZE//BLOCK
DEVICE = re.compile(r'USB\\VID_05C6&PID_9008(?:&[A-Z0-9_]+)*\\[^|\r\n]+', re.I)
PORT = re.compile(r'COM[1-9][0-9]{0,3}')
PROBE = r"""
$ErrorActionPreference = 'Stop'
Get-CimInstance -ClassName Win32_PnPEntity -Filter "PNPDeviceID LIKE 'USB\\VID_05C6&PID_9008%'" |
    Where-Object { $_.Present -eq $true } |
    ForEach-Object {
        if ($_.ConfigManagerErrorCode -eq 0 -and $_.Name -match '\((COM\d+)\)') {
            Write-Output ($Matches[1] + '|' + $_.PNPDeviceID)
        } else { Write-Output 'NO_DRIVER' }
    }
"""


def verify_files(directory=DIRECTORY):
    for name,expected in FILES.items():
        path = directory/name
        require(path.is_file() and not path.is_symlink() and digest(path)==expected,
                '缺少匹配的 TB710FU 9008 组件或摘要不符 '+name+'。请重新解压工具包')
    return dict(FILES)


def check_layout(old, new):
    """Only the known LUN0 geometry. Job.layout_check separately regenerates the entire target GPT."""
    require(old.user!=new.user and old.user.first==new.user.first==5105064
            and old.user.number==new.user.number==14 and old.user.uid==new.user.uid
            and not (old.user.flags or new.user.flags) and min(old.user.blocks,new.user.blocks)>SECTORS,
            '9008 仅支持 TB710FU 原始起点的 userdata 边界重建')
    require(old.total==new.total and old.guid==new.guid and old.num==new.num and old.num in (32,128)
            and old.high==new.high==old.total-6 and old.low==new.low==6
            and [a for a,_ in new.writes()]==[old.total-5,old.total-1,2,1],
            '9008 主备 GPT 位置不匹配')
    for name,first,count in (('persist',904,8192),('metadata',4990376,SECTORS)):
        p = old.parts.get(name)
        require(p and (p.first,p.blocks)==(first,count) and new.parts.get(name)==p,
                '9008 不支持当前分区位置 '+name)
    require(all(old.parts.get(k)==new.parts.get(k) for k in old.parts.keys()|new.parts.keys()
                if k not in ('userdata','unixnu','esp')) and (not old.esp or old.esp==new.esp)
            and new.esp and new.mac, '9008 方案包含不允许的分区变化')


def check_inputs(old,new):
    check_layout(old,new)
    verify_files()
    require(os.name=='nt', '离线重建仅支持 Windows x64')
    require(shutil.disk_usage(tempfile.gettempdir()).free>=256*MIB,'电脑系统临时目录剩余不足 256 MiB')


def unit_record(g,serial,contents):
    """Select one read-only factory sector with an exact serial. Never store the calibration partition."""
    p = g.parts.get('persist')
    require(p and (p.first,p.blocks)==(904,8192) and len(contents)==p.size
            and re.fullmatch(r'[A-Za-z0-9]{8}',serial) and len(set(serial))>=3
            and serial.lower() not in ('12345678','abcdefgh','unknown0'), '无法确认出厂标识分区或序列号')
    pattern = rb'(?<![a-zA-Z0-9])'+serial.encode('ascii')+rb'(?![a-zA-Z0-9])'
    for hit in re.finditer(pattern,contents):
        index = hit.start()//BLOCK
        if (hit.end()-1)//BLOCK==index:
            page = contents[index*BLOCK:(index+1)*BLOCK]
            return dict(lba=p.first+index,sha256=sha(page))
    raise ValueError('出厂记录中没有与 ADB 序列号匹配的完整标识，禁止进入 9008')


def parse_ports(output):
    rows = [x.strip() for x in output.splitlines() if x.strip()]
    require(len(rows)<=1,'检测到多个 9008 接口，请只连接目标平板')
    if not rows:
        return None
    port,_,instance = rows[0].partition('|')
    require(PORT.fullmatch(port) and DEVICE.fullmatch(instance),
            '未识别到正常的 Qualcomm 9008 串口。请在设备管理器安装 firmware/edl 里的 QDLoader 驱动')
    return port,instance


def port():
    path = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    return parse_ports(run(str(path),'-NoProfile','-NonInteractive','-Command',PROBE,timeout=20))


def command(folder, exe, *args):
    p = subprocess.run([str(folder/exe),*args],cwd=folder,stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=180,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    require(p.returncode==0 and (exe!='fh_loader.exe' or
            (b'{All Finished Successfully}' in p.stdout and b'{ERROR:' not in p.stdout)),
            exe+' 未确认成功。已停止，不会自动重发或重启。请保留当前模式和本机任务目录')


def descriptor(write, first, blocks):
    # Filenames and attributes are internal constants. No ROM-supplied XML is executed.
    doc = ET.Element('data')
    ET.SubElement(doc, 'program' if write else 'read',
                  SECTOR_SIZE_IN_BYTES=str(BLOCK), file_sector_offset='0', sparse='false',
                  filename='out.bin' if write else 'in.bin', label='tb710fu',
                  num_partition_sectors=str(blocks), physical_partition_number='0',
                  start_sector=str(first), start_byte_hex=hex(first*BLOCK),
                  size_in_KB=str(blocks*(BLOCK//1024)), partofsingleimage='false')
    return b'<?xml version="1.0" ?>\n'+ET.tostring(doc,encoding='utf-8')


class Firehose:
    """Allowlisted reads and exact byte-for-byte writes for the already confirmed partition plan."""

    def __init__(self, folder, link, plan, unit):
        check_layout(plan.before,plan.after)
        self.folder,self.link = folder,link
        require(link and PORT.fullmatch(link[0]) and DEVICE.fullmatch(link[1]),'9008 端口无效')
        self.port = '\\\\.\\'+link[0]
        g = plan.after
        self.targets = dict(g.writes())
        self.targets[g.user.first] = self.targets[g.parts['metadata'].first] = bytes(RESET_SIZE)
        p = g.parts['persist']
        require(p.first<=unit['lba']<=p.last, '设备标识超出 persist')
        self.allowed = {(0,6),(g.total-5,5),(unit['lba'],1)}
        self.allowed.update((pos,len(b)//BLOCK) for pos,b in self.targets.items())

    def _send(self, *args):
        require(port()==self.link,'9008 端口或设备已变化，已停止')
        command(self.folder,'fh_loader.exe','--port='+self.port,
                '--memoryname=ufs','--zlpawarehost=1','--noprompt',*args)

    def read(self, first, count):
        require((first,count) in self.allowed,'9008 读取范围不在计划内')
        result = self.folder/'in.bin'
        require(not result.exists(),'9008 上一次读取未结束')
        (self.folder/'step.xml').write_bytes(descriptor(False,first,count))
        self._send('--sendxml=step.xml')
        require(result.is_file() and not result.is_symlink() and result.stat().st_size==count*BLOCK,
                '9008 回读缺失或长度不符')
        data = result.read_bytes()
        result.unlink()
        return data

    def write(self, first, data):
        require(first in self.targets and data==self.targets[first], '9008 禁止写入计划以外的数据')
        payload = self.folder/'out.bin'
        with payload.open('xb') as f:
            f.write(data)
        require(digest(payload)==sha(data),'9008 暂存文件校验失败')
        (self.folder/'step.xml').write_bytes(descriptor(True,first,len(data)//BLOCK))
        self._send('--sendxml=step.xml','--search_path=.')
        payload.unlink()

    def reset(self):
        self._send('--reset')


@contextmanager
def session(device, plan, unit, log):
    """Enter 9008 only after the caller has confirmed this Android rebuild."""
    check_inputs(plan.before,plan.after)
    require(not port(),'进入 9008 前请移除其他处于 9008 的设备')
    with tempfile.TemporaryDirectory(prefix='tb710fu-edl-') as temp:
        folder = Path(temp)
        for name in FILES:
            if name!=DRIVER:
                shutil.copyfile(DIRECTORY/name,folder/name)
                require(digest(folder/name)==FILES[name],'9008 工具暂存校验失败')
        device.verify()
        device.hardware()
        require(device.snapshot().writes()==plan.before.writes(),'进入 9008 前 GPT 变化')
        log('已验证解锁状态和本机核心表。正在进入 9008，若未自动进入请按设备说明手动进入。')
        run(*device.adb,'reboot','edl',timeout=30)
        deadline = time.monotonic()+100
        link = None
        while not link and time.monotonic()<deadline:
            time.sleep(2)
            link = port()
        require(link,'未检测到 9008 串口。尚未写入，请核对驱动和设备模式')
        channel = Firehose(folder,link,plan,unit)
        command(folder,'QSaharaServer.exe','-p',channel.port,'-s','13:'+PROGRAMMER)
        yield channel


def rebuild(channel,plan,expected,record,log):
    """One bounded reset sequence. A lost reply never authorizes an automatic second wipe."""
    old, new = plan.before, plan.after
    require(plan.mode=='rebuild' and plan.formats_android, '仅清空并重建 Android 可以进入 9008')
    check_layout(old,new)
    persist = old.parts['persist']
    require(persist.first<=expected['lba']<=persist.last, '设备标识超出 persist')
    def identify():
        require(sha(channel.read(expected['lba'],1))==expected['sha256'],
                '9008 设备与 ADB 检测的设备不一致，拒绝写入')
    def snapshot():
        return GPT(old.total,channel.read(0,6),channel.read(old.total-5,5))
    identify()
    require(snapshot().raw==(old.raw[0][:6*BLOCK],old.raw[1][-5*BLOCK:]),
            '9008 的主备 GPT 与 ADB 缓存不一致，拒绝写入')
    log('9008 同机标识和主备 GPT 已核对。仅清空 userdata 起始 64 MiB 和 metadata，随后更新 GPT')
    zeros = bytes(RESET_SIZE)
    record('edl-writing')
    operations = [(old.user.first,zeros),(old.parts['metadata'].first,zeros),*new.writes()]
    labels = ('userdata 起始区','metadata','备份分区表','备份表头','主分区表','主表头')
    for label,(first,blob) in zip(labels,operations,strict=True):
        identify()
        log('9008 正在写入并回读 '+label)
        channel.write(first,blob)
        require(channel.read(first,len(blob)//BLOCK)==blob,
                '9008 '+label+' 回读未通过，请保留当前模式，不要重复清空或重启')
    require(snapshot().writes()==new.writes(),'9008 主备 GPT 回读失败，未发送重启')
    identify()
    record('android')
    log('9008 已回读清空范围和新 GPT，正在重启。由 Android 按新边界创建文件系统')
    channel.reset()
