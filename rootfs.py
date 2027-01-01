"""Pinned 27.3 root image. Validate the entire stream before any device mutation."""
import ctypes as ct
import hashlib
import struct
import sys
from pathlib import Path

from layout import BLOCK, GIB, MIB, ROOT_BYTES, ROOT_SHA, require

BASE = Path(__file__).resolve().parent
V1_BYTES = 17466130432
V2_HEADER = 'd93a00b589d64b7e0757aa40288aaa927a5364382ec5a0dd08faa3629d9a7d8b'
VROOT_SHA = '49da45a7bbc6360f50bb3efabae7dc0842513b701bbb1d297cd3bd333923cb68'
ROW = struct.Struct('<32sQQII32s40s')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def find_root_image(path=None, base=BASE):
    if path:
        p = Path(path).expanduser().resolve()
        require(p.is_file(), f'根镜像不存在，需提供原始 img 或 zst 文件，收到 {p}')
        return p
    choices = []
    for folder in (base / 'root_image', base / 'images'):
        if folder.exists():
            choices.extend(p for p in sorted(folder.iterdir()) if p.is_file() and
                           p.suffix.lower() in ('.zst', '.img', '.apfs') and p.name.startswith(('unixnu', 'userdata-root')))
    require(len(choices) <= 1, '检测到多份根镜像，请明确选择其中一个文件')
    if choices:
        return choices[0]
    # Local workspace layout. No lookup on external disks or online.
    original = base.parent / 'userdata-root.img'
    if original.is_file() and original.stat().st_size in (V1_BYTES, ROOT_BYTES):
        return original
    raise ValueError('缺少 27.3 根镜像。请放入 root_image 文件夹或手动选择 .zst / .img 文件')


def _v1_manifest(path, policies):
    """Add the three VROOT table descriptions, reusing the authenticated root policies."""
    require(sha(policies) == VROOT_SHA, 'VROOT 策略与 27.3 模板不匹配')
    with path.open('rb') as source:
        header = bytearray(source.read(BLOCK))
    require(len(header) == BLOCK and struct.unpack_from('<8sIIQ', header) == (b'SHNGROOT', 1, 3, V1_BYTES)
            and hashlib.sha256(header[:-32]).digest() == header[-32:], 'SHNGROOT v1 清单错误')
    groups = []
    end = V1_BYTES
    for i, name in enumerate((b'OS', b'SystemOS', b'App')):
        n, off, size, block, flags, checksum, _ = ROW.unpack_from(header, 24+i*128)
        start, length = struct.unpack_from('<QQ', policies, 32+i*16)
        pol = policies[start:start+length]
        require(n.rstrip(b'\0') == name and off % MIB == 0 and size % BLOCK == 0
                and block == 512 and flags == 1 and off+size <= V1_BYTES
                and struct.unpack_from('<QQ', pol, 16) == (BLOCK, size)
                and checksum == pol[56:88], '旧根镜像与签名策略不符')
        table_hash = pol[88:120]
        table_size = size // BLOCK * 32
        ROW.pack_into(header, 24+(i+3)*128, name+b'.vroot', end, table_size, BLOCK, 3, table_hash, bytes(40))
        groups.append((off, size, checksum, table_hash))
        end += (table_size+MIB-1)//MIB*MIB
    struct.pack_into('<IIQ', header, 8, 2, 6, end)
    header[-32:] = hashlib.sha256(header[:-32]).digest()
    require(end == ROOT_BYTES and sha(header) == V2_HEADER, 'SHNGROOT v2 清单与已验证布局不一致')
    return bytes(header), groups


def _tables(path, groups, log):
    out = bytearray()
    with path.open('rb') as source:
        for name, (at, length, expected, table_digest) in zip(('OS', 'SystemOS', 'App'), groups):
            source.seek(at)
            digest = hashlib.sha256()
            base = len(out)
            log(f'正在为 {name} 补齐 4 KiB 校验表，原文件保持不变')
            while length:
                data = memoryview(source.read(min(8*MIB, length)))
                require(len(data) and len(data) % BLOCK == 0, '生成校验表时发现短读')
                digest.update(data)
                for offset in range(0, len(data), BLOCK):
                    out.extend(hashlib.sha256(data[offset:offset+BLOCK]).digest())
                length -= len(data)
            require(digest.digest() == expected and hashlib.sha256(memoryview(out)[base:]).digest() == table_digest,
                    f'{name} 或其校验表与签名策略不符')
            out.extend(bytes(-len(out) % MIB))
    require(len(out) + V1_BYTES == ROOT_BYTES, '校验表长度异常')
    return out


def _zstd(path):
    class Buffer(ct.Structure):
        _fields_ = [('ptr', ct.c_void_p), ('size', ct.c_size_t), ('pos', ct.c_size_t)]

    z = ct.CDLL(str(BASE / 'tools/libzstd.dll') if sys.platform == 'win32' else 'libzstd.so.1')
    for name, restype, args in [
        ('createDStream', ct.c_void_p, []),
        ('initDStream', ct.c_size_t, [ct.c_void_p]),
        ('DStreamInSize', ct.c_size_t, []),
        ('decompressStream', ct.c_size_t, [ct.c_void_p, ct.POINTER(Buffer), ct.POINTER(Buffer)]),
        ('isError', ct.c_uint, [ct.c_size_t]),
        ('freeDStream', ct.c_size_t, [ct.c_void_p]),
    ]:
        fn = getattr(z, 'ZSTD_' + name)
        fn.restype, fn.argtypes = restype, args
    ctx = z.ZSTD_createDStream()
    require(ctx, '无法创建 Zstd 解压器')
    out = ct.create_string_buffer(4*MIB)
    try:
        result = z.ZSTD_initDStream(ctx)
        require(not z.ZSTD_isError(result), 'Zstd 初始化失败')
        with path.open('rb') as stream:
            while data := stream.read(2*MIB):
                src = Buffer(ct.cast(ct.c_char_p(data), ct.c_void_p), len(data), 0)
                while src.pos < src.size:
                    dst = Buffer(ct.addressof(out), len(out), 0)
                    prev = src.pos
                    result = z.ZSTD_decompressStream(ctx, ct.byref(dst), ct.byref(src))
                    require(not z.ZSTD_isError(result) and (src.pos > prev or dst.pos), 'Zstd 根镜像损坏')
                    if dst.pos:
                        yield out[:dst.pos]
        require(result == 0, 'Zstd 根镜像被截断')
    finally:
        z.ZSTD_freeDStream(ctx)


class Root:
    """Preflight binds each chunk as well as the final image, including on USB resume."""
    def __init__(self, path: Path, chunk_mib: int, policies=None, log=print):
        require(type(chunk_mib) is int and 1 <= chunk_mib <= 256, '分块大小应为 1–256 MiB')
        self.path, self.chunk = path, chunk_mib*MIB
        self.header = self.tail = None
        self.hashes = []
        if path.suffix.lower() != '.zst':
            size = path.stat().st_size
            require(size in (V1_BYTES, ROOT_BYTES), '未压缩根镜像长度不符合 27.3')
            if size == V1_BYTES:
                require(policies, '转换旧根镜像需要匹配的 kernel.macho.vroot')
                self.header, groups = _v1_manifest(path, policies)
                self.tail = _tables(path, groups, log)

    def _stream(self):
        if self.path.suffix.lower() == '.zst':
            yield from _zstd(self.path)
            return
        with self.path.open('rb') as source:
            if self.header:
                yield self.header
                source.seek(BLOCK)
            while buf := source.read(8*MIB):
                yield buf
        if self.tail:
            yield self.tail

    def _chunks(self):
        offset = 0
        buffer = bytearray()
        for buf in self._stream():
            require(offset + len(buffer) + len(buf) <= ROOT_BYTES, '解压结果超过 27.3 根镜像长度')
            buffer.extend(buf)
            while len(buffer) >= self.chunk:
                data = bytes(memoryview(buffer)[:self.chunk])
                del buffer[:self.chunk]
                yield offset, data
                offset += len(data)
        require(offset+len(buffer) == ROOT_BYTES, '根镜像总长度不符')
        if buffer:
            yield offset, bytes(buffer)

    def verify(self, log=print):
        digest = hashlib.sha256()
        hashes = []
        for offset, data in self._chunks():
            if offset == 0:
                require(sha(data[:BLOCK]) == V2_HEADER, '无法识别 27.3 SHNGROOT v2 头')
            digest.update(data)
            hashes.append(sha(data))
            if offset % GIB < self.chunk:
                log(f'校验根镜像 {offset/ROOT_BYTES:.0%}')
        require(digest.hexdigest() == ROOT_SHA, '根镜像完整 SHA-256 不匹配，未授权写入')
        self.hashes = hashes
        log('根镜像与 27.3 原版 SHA-256 一致')
        return self

    def checked_chunks(self):
        require(self.hashes, '根镜像未预检')
        for idx, (offset, data) in enumerate(self._chunks()):
            require(sha(data) == self.hashes[idx], f'根镜像在预检后发生变化，分块 {idx+1}')
            yield offset, data, self.hashes[idx]
