"""Build public boot_a AVB records for exact source images that already delegate to this key."""
import argparse
from base64 import b64encode
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile

import bootchain as boot
from firmware import Firmware
from layout import require
from rootfs import sha


def read_chain(source):
    parts = {}
    with ZipFile(source) as z:
        for name, size in boot.SIZES.items():
            entries = [f for f in z.infolist() if Path(f.filename).name==name[:-2]+'.img']
            require(len(entries)==1 and 0<entries[0].file_size<=size, '缺少唯一有效的镜像 '+name)
            blob = z.read(entries[0])
            if name=='vbmeta_a':
                blob = blob.ljust(size,b'\0')
            require(len(blob)==size, '启动镜像大小错误 '+name)
            parts[name] = blob
    return parts


def make_entry(parts, fw, key):
    original = parts['boot_a']
    header, android = boot.stock_inputs(original)
    unsigned = boot.boot_image(header,fw.shim,fw.fd)
    with tempfile.TemporaryDirectory() as tmp:
        kernel, signed = boot.prepare_boot(parts,fw,Path(tmp),key=key)
    require(kernel==android,'本机 Android 内核发生变化')
    footer = boot.avb.AvbFooter(signed[-64:])
    meta = signed[footer.vbmeta_offset:footer.vbmeta_offset+footer.vbmeta_size]
    item = dict(unsigned=sha(unsigned), signed=sha(signed), vbmeta=b64encode(meta).decode('ascii'),
                footer=b64encode(signed[-64:]).decode('ascii'))
    # Nothing from another partition or the stock Android kernel goes into the catalog.
    require(boot.attach_signature(unsigned,item)==signed,'回读签名不一致')
    return item


def build(sources, key, destination):
    catalog = {}
    profiles = [Firmware.load(ram) for ram in (8,12)]
    for source in sources:
        parts = read_chain(source)
        stock = sha(parts['boot_a'])
        require(stock not in catalog, '重复的引导来源')
        catalog[stock] = {str(fw.ram):make_entry(parts,fw,key) for fw in profiles}
        print(source.name,stock[:12],'8 / 12 GiB OK',flush=True)
    data = (json.dumps(catalog,indent=2,sort_keys=True)+'\n').encode('ascii')
    require(not destination.exists() or destination.read_bytes()==data,
            '该路径已有不同的签名清单，请另选输出路径')
    if not destination.exists():
        with destination.open('xb') as f:
            f.write(data)
    print('SHA-256',sha(data),'bytes',len(data))


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--stock-zip',required=True,nargs='+',type=Path,help='已委派给所选签名者的完整启动链样本')
    cli.add_argument('--key',type=Path,default=Path(__file__).resolve().parent/'tools/testkey_rsa4096.pem')
    cli.add_argument('--output',type=Path,default=boot.CATALOG)
    opt = cli.parse_args()
    build(opt.stock_zip,opt.key,opt.output)
