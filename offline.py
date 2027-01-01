"""Local-only inspection of GPT backups and ESP inputs. Contains no ADB or device writer."""
from pathlib import Path
import hashlib
import json
from types import SimpleNamespace
import tempfile
import zipfile

from bootchain import SIZES
import espfs
import firmware
from gpt import GPT
from hardware_profile import HardwareInfo, disabled_for_mpidrs
from layout import BLOCK, require
from personalize import ADT, CONFIG, SEED, config_info
from rootfs import sha
from transport import PARTS, SERIAL, slot_status


def offline_gpt(folder):
    folder = Path(folder)
    for first,last in [('gpt_main0.bin','gpt_backup0.bin'),('live_gpt_main0.bin','live_gpt_backup0.bin'),
                       ('after-main.bin','after-backup.bin'),('before-main.bin','before-backup.bin')]:
        if (folder/first).is_file() and (folder/last).is_file():
            return GPT.from_files(folder/first, folder/last)
    raise ValueError('未找到成对的 gpt_main0.bin、gpt_backup0.bin 或本工具备份')


class Offline:
    offline = True
    def __init__(self, folder, hw, serial, stock_zip=None):
        require(SERIAL.fullmatch(serial), '离线模式需要合法设备标识')
        self.folder, self.hw, self.serial, self.stock_zip = Path(folder),hw,serial,stock_zip
        self.g = offline_gpt(folder)
        self.total = self.g.total

    def snapshot(self):
        return self.g

    def hardware(self):
        return self.hw

    def status(self):
        path = self.folder/'gpt_main4.bin'
        if path.exists():
            raw = path.read_bytes()
            numbers = [1+i for i in range((len(raw)-2*BLOCK)//128)
                       if raw[2*BLOCK+i*128+56:2*BLOCK+i*128+128].decode('utf-16le').rstrip('\0')=='boot_a']
            require(len(numbers)==1,'离线 LUN4 记录不唯一')
            return slot_status(raw,numbers[0])
        return dict(active='未读取',successful='未读取',unbootable='未读取',retries='未知')

    def part(self,name,entry=None,*,idle=False):
        require(name in PARTS or (entry and self.g.parts[name]==entry),'离线分区参数无效')
        return self.folder/(name+'.img')

    def read_part(self,name):
        require(name in PARTS, '未知启动分区')
        if self.stock_zip and name in SIZES:
            with zipfile.ZipFile(self.stock_zip) as package:
                names = [s for s in package.namelist() if Path(s).name == name[:-2]+'.img']
                require(len(names)==1 and package.getinfo(names[0]).file_size <= PARTS[name], name+' 离线输入不唯一或过大')
                raw = package.read(names[0])
        else:
            raw = self.part(name).read_bytes()
        if name=='vbmeta_a':
            raw = raw.ljust(PARTS[name],b'\0')
        require(len(raw)==PARTS[name],name+' 长度不符')
        return raw

    def read(self,pos,count,path):
        with Path(path).open('rb') as f:
            f.seek(pos*BLOCK)
            data = f.read(count*BLOCK)
        require(len(data) == count*BLOCK, '离线分区副本不完整 '+str(path))
        return data

    def dump(self,path,first,count,output):
        with output.open('xb') as out:
            for pos in range(0,count,8192):
                out.write(self.read(first+pos,min(8192,count-pos),path))

    def hash_blocks(self,path,pos,count):
        h = hashlib.sha256()
        for off in range(0,count,8192):
            h.update(self.read(pos+off,min(8192,count-off),path))
        return h.hexdigest()

    def tmp_free(self):
        return 512

    def preflight(self,before,after,*,recovery=False):
        require(before.writes()==self.snapshot().writes(),'GPT 备份已变化')


def patch_esp(source,output,ram, *, profile=firmware.PROFILE, kernel=False, kernel_only=False):
    """Stage an update from a full, known ESP copy. Does not require Recovery or fastboot."""
    from hardware_profile import inspect_adt
    source, output = Path(source),Path(output)
    require(source.is_file() and not output.exists(), '请指定原始 ESP 和一个新输出目录')
    fw = firmware.Firmware.load(ram,profile)
    with espfs.volume(source) as fs:
        info = inspect_adt(fs.read(ADT))
        hw = HardwareInfo(ram,'ESP',info['mpidrs'],disabled_for_mpidrs(info['mpidrs']),'')
        require(not (kernel and kernel_only), '请选择一种 ESP 更新范围')
        files = firmware.existing_apps(fs,hw,fw,kernel=firmware.load_kernel(profile) if kernel or kernel_only else None,
                                       kernel_only=kernel_only)
        seed = sha(fs.read(SEED))
        reserve = config_info(fs.read(CONFIG))[1]
        android = sha(fs.read(firmware.ANDROID))
        entry = SimpleNamespace(size=source.stat().st_size,first=espfs.u32(fs.raw,28))
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp)/'stage'
        folder.mkdir()
        report = espfs.stage(folder/'esp.img',entry,files,source)
        with espfs.volume(folder/'esp.img') as result:
            require(sha(result.read(SEED))==seed and sha(result.read(firmware.ANDROID))==android and
                    config_info(result.read(CONFIG))[1]==reserve,'离线更新意外改变 Data 或 Android')
        report.update(ram_gib=ram, source_sha256=espfs.digest(source), android_sha256=android,
                      kernel_only=kernel_only,
                      reserve_mib=reserve, mainline=firmware.MAINLINE, hardware_tested=False, offline=True,
                      menu_sha256=sha(files[firmware.MENU]) if firmware.MENU in files else None)
        (folder/'result.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
        folder.rename(output)
    return report
