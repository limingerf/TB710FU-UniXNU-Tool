import os, hashlib, struct, plistlib, subprocess, sys
from pathlib import Path
from layout import BLOCK,GIB,identity,metadata,require,plan
from hardware_profile import patch_vendor_hardware

ROOT_BYTES=17603493888
BASE=Path(__file__).resolve().parent

def locate(v,start,length):
    # mtools FAT32 volume, inside Android vendor boot
    b=4096
    require(v[b+82:b+87]==b'FAT32' and v[b+11:b+17]==bytes.fromhex('000202200002'),'FAT32')
    fat=b+32*512
    size=struct.unpack_from('<I',v,b+36)[0]*512
    data=fat+size*2
    require(v[fat:fat+size]==v[fat+size:data] and (start-data)%1024==0,'FAT')
    n=(start-data)//1024+2
    indexes=[]
    seen=set()
    while n<0xffffff8:
        require(2<=n<size//4 and n not in seen and len(indexes)*1024<length,'cluster chain')
        seen.add(n)
        indexes.append(data+(n-2)*1024)
        n=struct.unpack_from('<I',v,fat+n*4)[0]&0xfffffff
    require(len(indexes)==(length+1023)//1024,'seed chain')
    return indexes

def readseed(v,ix,length):
    return b''.join(v[i:i+1024] for i in ix)[:length]

def putseed(v,ix,blob):
    for j,i in enumerate(ix):
        v[i:i+1024]=blob[j*1024:j*1024+1024].ljust(1024,b'\0')

def generate(folder,total,password,manifest,serial,*,mpidrs=None,ram_gib=8,boot_src=None):
    require(len(password)>=10 and '\0' not in password,'密码至少 10 个字符')
    v=bytearray((BASE/'images/vendor.template').read_bytes())
    index=manifest['serial']
    require(len(serial)==8 and serial.isascii() and serial.isalnum() and
            v[index:index+8]==bytes(8),'需要 8 位 TB710FU 序列号')
    v[index:index+8]=serial.encode('ascii')
    length=manifest['packed']
    ix=locate(v,manifest['start'],length)
    d=bytearray(readseed(v,ix,length))
    pos=manifest['shadow']
    require(d[pos:pos+275]==bytes(275),'模板异常')
    salt=os.urandom(32)
    h=hashlib.pbkdf2_hmac('sha512',password.encode(),salt,50000,128)
    shadow=plistlib.dumps({'SALTED-SHA512-PBKDF2':dict(entropy=h,iterations=50000,salt=salt)},fmt=plistlib.FMT_BINARY)
    require(len(shadow)==275,'密码记录长度异常')
    d[pos:pos+275]=shadow
    offset,pages=plan(total,ROOT_BYTES,4*GIB)
    struct.pack_into('<Q',d,16,pages*BLOCK)
    putseed(v,ix,d)
    size,seed=identity(readseed(v,ix,length))
    require(size==pages*BLOCK and d==readseed(v,ix,length),'种子回读失败')
    patch_vendor_hardware(v,mpidrs=mpidrs,ram_gib=ram_gib)
    (folder/'vendor_boot.img').write_bytes(v)
    if boot_src is None:
        cand=BASE/f'uefi-build/boot-{ram_gib}g.img'
        if cand.is_file():
            boot_src=cand
        elif ram_gib==8:
            boot_src=BASE/'uefi-build/boot.img'
        else:
            require(False,f'未找到 {ram_gib} GiB 专用 UEFI 镜像 (uefi-build/boot-{ram_gib}g.img)')
    (folder/'boot.img').write_bytes(Path(boot_src).read_bytes())
    env=dict(os.environ,OPENSSL_CONF='NUL')
    exe=BASE/'tools/openssl/openssl.exe'
    def call(*args):
        subprocess.run(args,cwd=folder,env=env,check=True,stdin=subprocess.DEVNULL)
    def avb(*args):
        call(sys.executable,'-B',BASE/'tools/avbtool.py',*args)
    key=BASE/'tools/testkey_rsa4096.pem'
    temp_key=None
    try:
        if not key.is_file():
            temp_key=folder/'install.pem'
            call(exe,'genrsa','-out',temp_key,'4096')
            key=temp_key
        avb('add_hash_footer','--image','vendor_boot.img','--partition_name','vendor_boot',
            '--algorithm','SHA256_RSA4096','--partition_size',str(96<<20),'--key',key,'--salt',os.urandom(32).hex())
        avb('make_vbmeta_image','--output','vbmeta.img','--algorithm','SHA256_RSA4096','--flags','2',
            '--include_descriptors_from_image','boot.img','--include_descriptors_from_image','vendor_boot.img','--key',key)
        for image in ['vendor_boot.img','vbmeta.img']:
            avb('verify_image','--image',image,'--key',key)
    finally:
        if temp_key is not None:
            temp_key.unlink(missing_ok=True)
    return offset,metadata(pages,seed)
