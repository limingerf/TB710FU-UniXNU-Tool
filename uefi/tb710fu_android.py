#!/usr/bin/env python3
"""Extract just the TB710FU ESP kernel. Never copy a boot header or ramdisk to the ESP."""
import argparse
import hashlib
from pathlib import Path
import struct
import zlib

PAGE = 4096
SHIM = "f7ee5e091c70ece86710bcc99256974a66b41134b5b07d77ceea2cfa9f758d16"
LEGACY_SPAN = 36 << 20
LIMIT = 0x9B000000 - 0x90000000  # End of RAM_Low0 minus the direct load address.
MAGIC = b"ANDROID!"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def image_layout(head, size):
    """Mirror TbAndroidImageLayout. Return direct entry offset and required bytes."""
    require(len(head) >= 64 and 68 <= size <= LIMIT and head[56:60] == b"ARM\x64",
            "expected a raw arm64 Image within RAM_Low0")
    # A signed UEFI boot_a also has an arm64 header. Never chain the Mu loader back to itself.
    if len(head) >= 192:
        require(hashlib.sha256(head[:192]).hexdigest() != SHIM,
                "检测到 UEFI BootShim，不能用作 Android 内核")
    code0, code1, _, image_size = struct.unpack_from("<IIQQ", head)
    offset, branch = (0, code0) if (code0 & 0xfc000000) == 0x14000000 else (4, code1)
    require((branch & 0xfe000000) == 0x14000000, "missing forward arm64 B instruction")
    target = offset + ((branch & 0x01ffffff) << 2)
    require(64 <= target <= size - 4, "arm64 branch outside kernel data")
    require(not image_size or target + 4 <= image_size <= LIMIT, "invalid arm64 image_size")
    span = max(LEGACY_SPAN, size, image_size)
    return offset, (span + PAGE - 1) & -PAGE


def boot_header(head, length):
    """Locate the kernel as in AOSP mkbootimg. Only v4 can supply the UEFI template."""
    require(len(head) >= 44 and head[:8] == MAGIC, "missing Android boot header")
    size, = struct.unpack_from("<I", head, 8)
    version, = struct.unpack_from("<I", head, 40)
    require(version <= 4 and size, "unsupported boot version or missing Android kernel")
    if version < 3:
        ramdisk, = struct.unpack_from("<I", head, 16)
        page, = struct.unpack_from("<I", head, 36)
        header_size = (1632, 1648, 1660)[version]
        require(len(head) >= header_size and page >= header_size and (page & (page - 1)) == 0,
                "invalid legacy Android boot page")
        if version:
            require(struct.unpack_from("<I", head, 1644)[0] == header_size, "invalid legacy header size")
    else:
        page = PAGE
        ramdisk, _, header_size = struct.unpack_from("<3I", head, 12)
        require(len(head) >= page and header_size == (1580 if version == 3 else 1584),
                "invalid Android boot v3/v4 header")
    signature = struct.unpack_from("<I", head, 1580)[0] if version == 4 else 0
    end = page + size
    for part in (ramdisk, signature):
        if part:
            end = ((end + page - 1) & -page) + part
    require(end <= length, "truncated Android boot image")
    return version, page, size, ramdisk, signature


def _lz4(data):
    try:
        import lz4.block
        import lz4.frame
    except ImportError as exc:
        raise ValueError("compressed Android kernel needs the optional Python lz4 package") from exc
    if data.startswith(b"\x04\x22\x4d\x18"):
        dec = lz4.frame.LZ4FrameDecompressor()
        image = dec.decompress(data, max_length=LIMIT + 1)
        require(dec.eof and not dec.unused_data, "unexpected Android LZ4 frame")
        return image

    # Linux Image.lz4 uses legacy blocks of at most 8 MiB. Some builders
    # append the little-endian uncompressed size after the last block.
    image = bytearray()
    pos = 4
    while pos < len(data):
        require(len(data) - pos >= 4, "truncated LZ4 block size")
        size, = struct.unpack_from("<I", data, pos)
        pos += 4
        if pos == len(data) and size == len(image):
            break
        require(0 < size <= len(data) - pos and len(image) < LIMIT, "invalid LZ4 block")
        try:
            block = lz4.block.decompress(data[pos:pos+size],
                                         uncompressed_size=min(8 << 20, LIMIT - len(image)))
        except lz4.block.LZ4BlockError as exc:
            raise ValueError("invalid Android LZ4 block") from exc
        require(block, "empty Android LZ4 block")
        image.extend(block)
        pos += size
    return bytes(image)


def decode_kernel(data):
    try:
        return _decode(data)
    except (zlib.error, RuntimeError) as exc:
        raise ValueError("Android 内核压缩数据损坏") from exc


def _decode(data):
    if data.startswith(b"\x1f\x8b"):
        dec = zlib.decompressobj(31)
        data = dec.decompress(data, LIMIT + 1)
        require(dec.eof and not dec.unused_data and not dec.unconsumed_tail, "unexpected Android gzip layout")
    elif data.startswith((b"\x02\x21\x4c\x18", b"\x04\x22\x4d\x18")):
        data = _lz4(data)
    image_layout(data, len(data))
    return data


def read_kernel(path):
    with path.open("rb") as source:
        length = path.stat().st_size
        head = source.read(PAGE)
        if head.startswith(MAGIC):
            _, offset, size, _, _ = boot_header(head, length)
            source.seek(offset)
        else:
            source.seek(0)
            size = length
        # Allow compression overhead without reading a whole padded partition.
        require(size <= LIMIT + (2 << 20), "oversized Android kernel input")
        data = source.read(size)
        require(len(data) == size, "short Android kernel read")
    return decode_kernel(data)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path, help="boot v0-v4, Image, Image.gz or Image.lz4")
    cli.add_argument("output", type=Path, help="new ANDROID.IMG file")
    args = cli.parse_args()
    try:
        kernel = read_kernel(args.source)
        entry, span = image_layout(kernel, len(kernel))
        with args.output.open("xb") as dest:
            require(dest.write(kernel) == len(kernel), "short ANDROID.IMG write")
        print(f"Image {len(kernel)} bytes, entry +{entry}, reservation {span} bytes")
        if entry == 0:
            print("Entry +0 requires an updated first-stage launcher.")
    except (ValueError, OSError, RuntimeError, zlib.error) as exc:
        cli.error(str(exc))
