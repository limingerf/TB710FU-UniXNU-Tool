"""Build a portable SHNGROOT v2 stream from a verified local image. No user or device inputs."""
import argparse
import ctypes as ct
import hashlib
import os
from pathlib import Path
import sys
import tempfile

from layout import MIB, ROOT_BYTES, ROOT_SHA, digest, require
from personalize import template, VROOT
from rootfs import BASE, Root

NAME = 'unixnu_minimal.apfs.zst'


class Buffer(ct.Structure):
    _fields_ = [('ptr',ct.c_void_p),('size',ct.c_size_t),('pos',ct.c_size_t)]


def compress(source, output, level=6, workers=4, log=print):
    """Compress one frame and check the full input digest before making it available."""
    lib = ct.CDLL(str(BASE/'tools/libzstd.dll') if sys.platform=='win32' else 'libzstd.so.1')
    size = ct.c_size_t
    ptr = ct.c_void_p
    for name, ret, args in (
        ('createCCtx',ptr,[]), ('freeCCtx',size,[ptr]),
        ('CCtx_setParameter',size,[ptr,ct.c_int,ct.c_int]),
        ('CCtx_setPledgedSrcSize',size,[ptr,ct.c_ulonglong]),
        ('compressStream2',size,[ptr,ct.POINTER(Buffer),ct.POINTER(Buffer),ct.c_int]),
        ('isError',ct.c_uint,[size]), ('getErrorName',ct.c_char_p,[size])):
        fn = getattr(lib,'ZSTD_'+name)
        fn.restype,fn.argtypes = ret,args

    def checked(rc):
        if lib.ZSTD_isError(rc):
            raise ValueError(lib.ZSTD_getErrorName(rc).decode('utf8','replace'))
        return rc

    ctx = lib.ZSTD_createCCtx()
    require(ctx,'Zstd 压缩器初始化失败')
    buffer = ct.create_string_buffer(4*MIB)
    total,checksum = 0,hashlib.sha256()
    try:
        checked(lib.ZSTD_CCtx_setParameter(ctx,100,level))
        checked(lib.ZSTD_CCtx_setParameter(ctx,201,1))
        if workers and lib.ZSTD_isError(lib.ZSTD_CCtx_setParameter(ctx,400,workers)):
            log('本机 Zstd 仅支持单线程压缩')
        checked(lib.ZSTD_CCtx_setPledgedSrcSize(ctx,ROOT_BYTES))
        for data in source._stream():
            data = bytes(data)
            total += len(data)
            require(total<=ROOT_BYTES,'输入超过已验证的根镜像大小')
            checksum.update(data)
            inp = Buffer(ct.cast(ct.c_char_p(data),ptr),len(data),0)
            last = total==ROOT_BYTES
            while True:
                dst = Buffer(ct.addressof(buffer),len(buffer),0)
                more = checked(lib.ZSTD_compressStream2(ctx,ct.byref(dst),ct.byref(inp),2 if last else 0))
                if dst.pos:
                    output.write(buffer[:dst.pos])
                if inp.pos==inp.size and (not last or more==0):
                    break
            if total%(1024*MIB)<len(data) or last:
                log(f'打包根镜像 {total/ROOT_BYTES:.1%}')
        require(total==ROOT_BYTES and checksum.hexdigest()==ROOT_SHA,'根镜像与 27.3 参考摘要不一致')
    finally:
        lib.ZSTD_freeCCtx(ctx)


def build(source,output,level=6,workers=4):
    output = output.resolve()
    require(not output.exists() and output.suffix.lower()=='.zst','需要新的 .zst 目标路径')
    require(1<=level<=19 and 0<=workers<=16,'压缩级别或线程数无效')
    image = Root(source,64,template()[VROOT])
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        tmp = Path(directory)/NAME
        with tmp.open('xb') as out:
            compress(image,out,level,workers)
            out.flush()
            os.fsync(out.fileno())
        Root(tmp,64).verify()
        checksum = digest(tmp)
        require(not output.exists(),'输出文件已存在')
        tmp.rename(output)
    print(output.name,output.stat().st_size,'SHA256',checksum)
    return checksum


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source',type=Path)
    cli.add_argument('--output',type=Path,default=BASE/'root_image'/NAME)
    cli.add_argument('--level',type=int,default=6)
    cli.add_argument('--workers',type=int,default=4)
    opt = cli.parse_args()
    build(opt.source,opt.output,opt.level,opt.workers)
