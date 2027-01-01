"""Validate the optional macOS desktop payload independently of the root and ESP."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import plistlib
import tempfile
import zipfile

from layout import require

BASE = Path(__file__).resolve().parent
OPD_BUILD = 'ui584c'
OPD_COMMIT = '0b148075d6b8469d8d907352f48ca58a08876c90'
OPD_PROGRAM = 'd94c328f19b355d3a99af40a29dd3924b1a6fce434be3cf7ecd3bab1d8d7c642'
OPD_ZIP = 'fa0231728f458353ab9dd5c802b1867684559eb824a1cb67990c57f2db7f2393'
CONTENTS = 'OPDTouchControl.app/Contents/'
NAME = 'OPD-14-'+OPD_BUILD
FILE = BASE/'macOS'/(NAME+'.zip')
SCRIPTS = {
    'install.sh':'75d1e5e6fad0b1acc0e6c4d5f67adc74d0eced0de3d5bb04472f2342134755df',
    'org.unixnu.opd-touch-ui.plist':'e5abf71b0c5b8366c03f496c848ba68c90a96a481e9d0920ce005383380ede90',
}


def validate(files):
    require(sha256(files['OPDTouchControl.zip']).hexdigest()==OPD_ZIP,'OPD 应用包版本不符')
    with zipfile.ZipFile(BytesIO(files['OPDTouchControl.zip'])) as z:
        require(z.testzip() is None and plistlib.loads(z.read(CONTENTS+'Info.plist'))['CFBundleVersion']=='14'
                and sha256(z.read(CONTENTS+'MacOS/OPDTouchControl')).hexdigest()==OPD_PROGRAM,
                'OPD 控制板主程序与安装回执不符')
    for name,expected in SCRIPTS.items():
        require(sha256(files[name]).hexdigest()==expected,'OPD 安装文件版本不符 '+name)
    require(files['PROGRAM.sha256']==(OPD_PROGRAM+'\n').encode('ascii'), 'OPD 程序摘要不一致')
    checks = ''.join(sha256(files[n]).hexdigest()+'  '+n+'\n'
                     for n in ['OPDTouchControl.zip','PROGRAM.sha256',*SCRIPTS])
    return checks.encode('ascii')


def verify(file=FILE):
    with zipfile.ZipFile(file) as z:
        required = {'OPDTouchControl.zip','Install-OPD.command','PROGRAM.sha256','SHA256SUMS',*SCRIPTS}
        require(z.testzip() is None and len(z.namelist())==len(required) and
                set(z.namelist())=={NAME+'/'+k for k in required}, 'OPD 配套包文件不完整')
        files = {n:z.read(NAME+'/'+n) for n in required}
        require(validate(files)==files['SHA256SUMS'] and
                (z.getinfo(NAME+'/Install-OPD.command').external_attr>>16)&0o111,'OPD 安装入口或摘要异常')
    return OPD_PROGRAM


def build(application, source):
    files = {'OPDTouchControl.zip':Path(application).read_bytes(),
             'PROGRAM.sha256':(OPD_PROGRAM+'\n').encode('ascii'),
             'Install-OPD.command':(FILE.parent/'Install-OPD.command').read_bytes().replace(b'\r\n',b'\n')}
    for name in SCRIPTS:
        files[name] = (Path(source)/name).read_bytes().replace(b'\r\n',b'\n')
    files['SHA256SUMS'] = validate(files)
    with tempfile.TemporaryDirectory(dir=FILE.parent) as td:
        tmp = Path(td)/FILE.name
        with zipfile.ZipFile(tmp,'w') as z:
            for name,data in sorted(files.items()):
                item = zipfile.ZipInfo(NAME+'/'+name,date_time=(2027,1,1,0,0,0))
                item.create_system = 3
                item.external_attr = (0o100755 if name.endswith(('.command','.sh')) else 0o100644)<<16
                z.writestr(item,data,compress_type=zipfile.ZIP_DEFLATED)
        verify(tmp)
        tmp.replace(FILE)
    print('已核对控制板、主程序与安装脚本',FILE)


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--application',required=True,type=Path)
    parser.add_argument('--source',required=True,type=Path)
    o = parser.parse_args()
    build(o.application,o.source)
