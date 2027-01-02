import hashlib
import struct
import zlib

BLOCK = 4096
GIB = 1 << 30
ROOT_BYTES = 17603493888
ROOT_SHA = "35b1c581c7074c626b4b3750af93901a988425e42671f1aaeafd7fd6e13de199"
MIB = 1 << 20
GUARD = 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def identity(blob):
    require(len(blob) >= 32, "种子文件不完整")
    magic, version, block, size, count = struct.unpack_from('<8sIIQQ', blob)
    require((magic, version, block) == (b'DBRDISK1', 1, BLOCK) and
            2 * GIB < size <= 1024 * GIB and size % BLOCK == 0 and
            0 < count <= 65536 and len(blob) <= 1 << 28, '非法 Data 种子')
    checksum = hashlib.sha256(b'SHNGSEED2' + struct.pack('<Q', size))
    cursor = 32 + 16 * count
    require(cursor <= len(blob), "种子区间表越界")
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


def plan(total, root, seed, reserve_mib=1024):
    require(0 < total <= 1024 * GIB and total % BLOCK == 0 and
            root > 0 and seed > 2 * GIB and seed % BLOCK == 0, '容量无效')
    require(type(reserve_mib) is int and 512 <= reserve_mib <= 1024, "日志预留必须为 512–1024 MiB")
    limit = total // BLOCK - reserve_mib * MIB // BLOCK
    available = limit - (root + BLOCK - 1) // BLOCK - GUARD
    pages = (available - 1) * 32768 // 32769
    require(pages >= seed // BLOCK, '空间不足，不能截断 Data 种子')
    return limit - window(pages), pages


def metadata(pages, seed_hash):
    seed = bytes.fromhex(seed_hash)
    require(len(seed) == 32 and 0 < pages <= 1 << 28, '非法 SHNGDATA 参数')
    prefix = struct.pack('<8sIIQ32sI', b'SHNGDATA', 1, 64, pages, seed, 1)
    return (prefix + struct.pack('<I', zlib.crc32(prefix))).ljust((window(pages) - pages) * BLOCK, b'\0')


def data_range(partition, pages, reserve_mib):
    """Absolute 4 KiB LBAs, end exclusive. XNU's 16 KiB page size does not enter here."""
    require(512 <= reserve_mib <= 1024 and 0 < pages <= 1 << 28, '存储几何参数异常')
    end = partition.last+1-reserve_mib*MIB//BLOCK
    start = end-window(pages)
    require(start >= partition.first+ROOT_BYTES//BLOCK+GUARD, 'Data 与根镜像隔离区重叠')
    return start, end


def verify_data(header, seed, old, old_reserve, new, new_reserve):
    size, seed_hash = identity(seed)
    pages = size // BLOCK
    first, end = data_range(old, pages, old_reserve)
    require((first, end) == data_range(new, pages, new_reserve), '新旧 Data 绝对位置不一致，拒绝迁移')
    require(len(header) == BLOCK and zlib.crc32(header[:60]) == struct.unpack_from('<I', header, 60)[0],
            'SHNGDATA 头 CRC 错误')
    require(struct.unpack_from('<8sIIQ32s', header) == (b'SHNGDATA', 1, 64, pages, bytes.fromhex(seed_hash)),
            'SHNGDATA 容量或种子身份不匹配')
    return first, end
