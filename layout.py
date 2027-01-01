import hashlib
import struct
import zlib

BLOCK = 4096
GIB = 1 << 30
RESERVE = 262144
GUARD = 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def identity(blob):
    magic, version, block, size, count = struct.unpack_from('<8sIIQQ', blob)
    require((magic, version, block) == (b'DBRDISK1', 1, BLOCK) and
            2 * GIB < size <= 1024 * GIB and size % BLOCK == 0 and
            0 < count <= 65536 and len(blob) <= 1 << 28, '非法 Data 种子')
    checksum = hashlib.sha256(b'SHNGSEED2' + struct.pack('<Q', size))
    cursor = 32 + 16 * count
    end = 0
    for index in range(count):
        start, length = struct.unpack_from('<QQ', blob, 32 + index * 16)
        require(start >= end and start + length <= size and length and
                (start | length) % BLOCK == 0 and cursor + length <= len(blob), '种子区间错误')
        if not index:
            magic, block, blocks = struct.unpack_from('<4sIQ', blob, cursor + 32)
            require(start == 0 and magic == b'NXSB' and block == BLOCK and
                    0 < blocks <= size // BLOCK, 'APFS 超出虚拟磁盘容量')
        end = start + length
        for offset in range(start, end, BLOCK):
            page = blob[cursor:cursor + BLOCK]
            if page != bytes(BLOCK):
                checksum.update(struct.pack('<Q', offset // BLOCK))
                checksum.update(page)
            cursor += BLOCK
    require(cursor == len(blob), '种子尾部异常')
    return size, checksum.hexdigest()


def window(pages):
    return 1 + (pages + 32767) // 32768 + pages


def plan(total, root, seed):
    require(0 < total <= 1024 * GIB and total % BLOCK == 0 and
            root > 0 and seed > 2 * GIB and seed % BLOCK == 0, '容量无效')
    limit = total // BLOCK - RESERVE
    available = limit - (root + BLOCK - 1) // BLOCK - GUARD
    pages = (available - 1) * 32768 // 32769
    require(pages >= seed // BLOCK, '空间不足，不能截断 Data 种子')
    return limit - window(pages), pages


def metadata(pages, seed_hash):
    seed = bytes.fromhex(seed_hash)
    require(len(seed) == 32 and 0 < pages <= 1 << 28, '非法 SHNGDATA 参数')
    prefix = struct.pack('<8sIIQ32sI', b'SHNGDATA', 1, 64, pages, seed, 1)
    return (prefix + struct.pack('<I', zlib.crc32(prefix))).ljust((window(pages) - pages) * BLOCK, b'\0')
