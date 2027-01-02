"""Rebuild the signed v1.0.0 image with its original platform binaries and source device files.

Requires Python lz4, the tagged device repository, AOSP mkbootimg android-16.0.0_r1
and the original verified release in firmware/recovery. Does not run any device code.
The independent full Linux source build is tools/build_twrp.sh.
"""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import lz4.block

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import twrp
from layout import digest, require
from rootfs import sha

AOSP = '808ecd09666ffe0ff5800f02af693abce56eb395'
FRAME = bytes.fromhex('02214c18')
CHUNK = 8 << 20


def git(tree,*args):
    return subprocess.check_output(['git','-C',str(tree),*args])


def source_files(tree):
    # Use raw Git blobs so Windows line endings cannot change files in the ramdisk.
    entries = {}
    for line in git(tree,'ls-tree','-r',twrp.COMMIT,'recovery/root','recovery.fstab').decode().splitlines():
        _mode,kind,key,name = line.split(maxsplit=3)
        require(kind=='blob','Unexpected device source entry')
        target = ('system/etc/recovery.fstab' if name=='recovery.fstab' else name.removeprefix('recovery/root/'))
        require(target not in entries,'Duplicate device source path')
        entries[target] = key
    require(len(entries)==491,'Incomplete topaz source tree')
    batch = subprocess.check_output(['git','-C',str(tree),'cat-file','--batch'],
                                    input=''.join(k+'\n' for k in entries.values()).encode())
    start = 0
    for path,key in entries.items():
        end = batch.index(b'\n',start)
        oid,kind,length = batch[start:end].decode().split()
        require(oid==key and kind=='blob','Git object mismatch')
        entries[path] = batch[end+1:end+1+int(length)]
        start = end+2+int(length)
    require(start==len(batch),'Truncated Git object stream')
    return entries


def unpack(frame):
    require(frame[:4]==FRAME,'Expected legacy LZ4')
    pos = 4
    out = bytearray()
    while pos<len(frame):
        size, = struct.unpack_from('<I',frame,pos)
        pos += 4
        out.extend(lz4.block.decompress(frame[pos:pos+size],uncompressed_size=CHUNK))
        pos += size
    require(pos==len(frame) and len(out)==188852992,'Unexpected v1 ramdisk length')
    return out


def repack(cpio,overlay):
    pos = 0
    seen = set()
    while pos<len(cpio):
        require(cpio[pos:pos+6]==b'070701','Expected newc header')
        length = int(cpio[pos+54:pos+62],16)
        n = int(cpio[pos+94:pos+102],16)
        pos += 110
        name = cpio[pos:pos+n-1].decode()
        if name=='TRAILER!!!':
            break
        require(name not in seen,'Duplicate newc entry')
        seen.add(name)
        pos = (pos+n+3)&~3
        if name in overlay:
            content = overlay.pop(name)
            require(len(content)==length,'Device file size changed '+name)
            cpio[pos:pos+length] = content
        pos = (pos+length+3)&~3
    require(not overlay and len(seen)==1342,'Incomplete device overlay')
    frame = bytearray(FRAME)
    for pos in range(0,len(cpio),CHUNK):
        block = lz4.block.compress(cpio[pos:pos+CHUNK],mode='high_compression',compression=12,store_size=False)
        frame.extend(struct.pack('<I',len(block)))
        frame.extend(block)
    return frame


def rebuild(tree,mkbootimg,out):
    image = twrp.image()
    length, = struct.unpack_from('<I',image,12)
    cpio = unpack(image[4096:4096+length])
    files = source_files(tree)
    count = len(files)
    frame = repack(cpio,files)
    require(frame==image[4096:4096+length],'Rebuilt ramdisk differs from the release')
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder/'ramdisk.lz4').write_bytes(frame)
        # Always run just the two sources from the pinned AOSP commit.
        for name in ('mkbootimg.py','gki/generate_gki_certificate.py'):
            (folder/name).parent.mkdir(parents=True,exist_ok=True)
            (folder/name).write_bytes(git(mkbootimg,'show',AOSP+':'+name))
        subprocess.run([sys.executable,'-B','mkbootimg.py','--ramdisk','ramdisk.lz4',
                        '--header_version','4','--pagesize','4096','--os_version','99.87.36',
                        '--os_patch_level','2099-12-31','--output','body.img'],check=True,cwd=folder)
        body = (folder/'body.img').read_bytes()
    footer = twrp.bootchain.avb.AvbFooter(image[-64:])
    require(len(body)==footer.original_image_size and body==image[:len(body)],
            'Refusing to reuse the release signature on a different image')
    with out.open('xb') as f:
        f.write(body)
        f.write(image[len(body):])
    require(digest(out)==twrp.IMAGE_SHA,'Full image mismatch')
    print(json.dumps(dict(device=twrp.COMMIT,mkbootimg=AOSP,source_entries=count,
                          platform='original v1.0.0 platform binaries',ramdisk_sha256=sha(frame),
                          body_bytes=len(body),body_sha256=sha(body),image_sha256=digest(out),
                          size=out.stat().st_size,hardware_access=False),indent=2))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('device_tree',type=Path)
    parser.add_argument('mkbootimg_tree',type=Path)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    rebuild(args.device_tree,args.mkbootimg_tree,args.output)
