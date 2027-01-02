"""Build or accept one boot_a using the device's existing AVB boot delegation."""
import base64
import hashlib
import json
from pathlib import Path
import struct
import zlib

from layout import BLOCK, MIB, require
from rootfs import sha
from tools import avbtool as avb
from uefi import check_profile as profile
from uefi.prepare_esp import PAGE, SHIM, boot_image, check_boot, stock_inputs
from uefi.tb710fu_android import image_layout

CATALOG = Path(__file__).resolve().parent/'firmware/boot-signatures.json'
CATALOG_SHA = '1f067ce8dd8d26eecb6746ebcd56215078d928a92c4f6976b48d733f48ca17e9'
BOOT_SIZE = 96*MIB
SIZES = dict(boot_a=BOOT_SIZE, vbmeta_a=65536, init_boot_a=8*MIB,
             vendor_boot_a=96*MIB, dtbo_a=24*MIB)


def signed_blob(raw, *, top=False):
    header = avb.AvbVBMetaHeader(raw[:256])
    start = 256 + header.authentication_data_block_size
    end = start + header.auxiliary_data_block_size
    require(header.algorithm_type == 2 and header.flags in ((0, 1) if top else (0,)) and end <= len(raw)
            and avb.verify_vbmeta_signature(header, raw[:end]),
            'AVB 签名、校验策略或长度不匹配。需要本机已签名并启用校验的启动链')
    key = start + header.public_key_offset
    desc = start + header.descriptors_offset
    require(key+header.public_key_size <= end and desc+header.descriptors_size <= end,
            'AVB 描述符越界')
    return (header, raw[key:key+header.public_key_size],
            avb.parse_descriptors(raw[desc:desc+header.descriptors_size]))


def descriptor(items, name, kind):
    candidates = [x for x in items if getattr(x, 'partition_name', None) == name]
    require(len(candidates) == 1 and isinstance(candidates[0], kind) and candidates[0].flags == 0,
            f'缺少唯一的 {name} AVB 描述符，保留现有启动链')
    return candidates[0]


def check_hash(data, desc):
    require(0 < desc.image_size <= len(data) and desc.hash_algorithm == 'sha256', 'AVB 镜像范围异常')
    h = hashlib.sha256(desc.salt)
    h.update(memoryview(data)[:desc.image_size])
    require(h.digest() == desc.digest, f'{desc.partition_name} 与当前 AVB 描述不匹配')


def boot_info(boot):
    require(len(boot) == BOOT_SIZE and boot[:8] == b'ANDROID!' and boot[-64:-60] == b'AVBf',
            'boot_a 需要完整的 96 MiB Android v4 签名镜像')
    footer = avb.AvbFooter(boot[-64:])
    start, size = footer.vbmeta_offset, footer.vbmeta_size
    require(footer.version_major == 1 and BLOCK < footer.original_image_size == start
            and start % BLOCK == 0 and size >= 256 and start+size <= len(boot)-BLOCK,
            'boot_a AVB 尾部布局异常')
    header, key, items = signed_blob(boot[start:start+size])
    desc = descriptor(items, 'boot', avb.AvbHashDescriptor)
    require(desc.image_size == start, 'boot_a AVB 覆盖长度异常')
    check_hash(boot, desc)
    props = [(d.key, d.value.decode('utf8')) for d in items if isinstance(d, avb.AvbPropertyDescriptor)]
    require(len(props)+1 == len(items) and not header.public_key_metadata_size, '未知 boot_a AVB 扩展')
    return header, key, props, boot[:start]


def verify_chain(boot, vbmeta, siblings):
    """The authority is the existing signed vbmeta_a, never a bundled or generated key."""
    require(len(vbmeta) == SIZES['vbmeta_a'], 'vbmeta_a 分区尺寸错误')
    _, _, items = signed_blob(vbmeta, top=True)
    chain = descriptor(items, 'boot', avb.AvbChainPartitionDescriptor)
    header, key, properties, body = boot_info(boot)
    require(chain.public_key == key and chain.rollback_index_location > 0,
            'boot_a 与 vbmeta_a 委派的公钥不符，不能替换启动链')
    for label in ('vendor_boot', 'init_boot', 'dtbo'):
        data = siblings[label+'_a']
        require(len(data) == SIZES[label+'_a'], label+'_a 分区大小不匹配')
        check_hash(data, descriptor(items, label, avb.AvbHashDescriptor))
    return header, key, properties, body


def android_ok(image):
    return image_layout(image, len(image))


def carrier_fd(body):
    """Identify the Mu payload first. Its BootShim is itself an arm64 Image header."""
    if len(body) < PAGE+2 or body[:8] != b'ANDROID!' or body[PAGE:PAGE+2] != b'\x1f\x8b':
        return None
    length = struct.unpack_from('<I', body, 8)[0]
    if not (0 < length <= len(body)-PAGE and struct.unpack_from('<I',body,40)[0] == 4):
        return None
    decoder = zlib.decompressobj(31)
    try:
        payload = decoder.decompress(memoryview(body)[PAGE:PAGE+length], 3*MIB+193)
    except zlib.error as exc:
        raise ValueError('boot_a 的 gzip 数据损坏') from exc
    if sha(payload[:192]) != SHIM:
        return None
    require(decoder.eof and not decoder.unused_data and len(payload) == 3*MIB+192,
            '已检测到 UEFI BootShim，但固件长度或压缩数据异常')
    return payload[192:]


def resident(boot, ram):
    """Accept a compatible earlier A-slot ESP launcher. Do not require the latest FD for ESP updates."""
    _, _, _, body = boot_info(boot)
    fd = carrier_fd(body)
    require(fd is not None, 'boot_a 并非兼容的独立 UEFI 载体，请按首次安装处理')
    maps = profile.ram_profile.verify_maps(fd, Path(profile.__file__).with_name('MemoryMapLib.c'), ram)
    modules = profile.files(profile.inner_volume(fd))
    require(maps['raw_tables'] == 1 and maps['nested_tables'] == 3 and
            {profile.MENU, profile.DARWIN, profile.HANDOFF} <= modules.keys() and
            not profile.B_ONLY.intersection(modules) and
            profile.wide(r'\EFI\TB710FU\MENU.EFI') in modules[profile.MENU] and
            profile.wide(r'\EFI\BOOT\BOOTAA64.EFI') not in modules[profile.MENU] and
            'DARWINBOOT: LZMA kernel'.encode('utf-16le') in modules[profile.DARWIN],
            'A 槽未包含与内存规格相符的 ESP + DarwinBoot 加载器')
    return sha(fd)


def sign_image(path, source, key):
    """Use the bundled Android avbtool. No changes to vbmeta_a or its trust policy."""
    old, expected, props, _ = boot_info(source)
    require(key.is_file(), '首次安装需提供与现有 vbmeta_a 匹配的签名密钥或已签名 boot_a')
    require(avb.RSAPublicKey(str(key)).encode() == expected, '指定签名密钥与设备当前 boot_a 公钥不一致')
    avb.Avb().add_hash_footer(
        image_filename=str(path), partition_size=BOOT_SIZE, dynamic_partition_size=False,
        partition_name='boot', hash_algorithm='sha256', salt=sha(path.read_bytes()),
        chain_partitions_use_ab=None, chain_partitions_do_not_use_ab=None,
        algorithm_name='SHA256_RSA4096', key_path=str(key), public_key_metadata_path=None,
        rollback_index=old.rollback_index, flags=0, rollback_index_location=old.rollback_index_location,
        props=[k+':'+v for k,v in props], props_from_file=None, kernel_cmdlines=None,
        setup_rootfs_from_kernel=None, include_descriptors_from_image=None, calc_max_image_size=False,
        signing_helper=None, signing_helper_with_files=None, release_string=None,
        append_to_release_string=None, output_vbmeta_image=None, do_not_append_vbmeta_image=False,
        print_required_libavb_version=False, use_persistent_digest=False, do_not_use_ab=False)


def signature_catalog():
    """Only accept the pinned, public AVB records from this release."""
    if not CATALOG.exists():
        return {}
    require(CATALOG.is_file() and not CATALOG.is_symlink() and CATALOG.stat().st_size <= MIB,
            '启动签名清单无效')
    data = CATALOG.read_bytes()
    require(sha(data)==CATALOG_SHA, '启动签名清单与当前发行版本不一致')
    return json.loads(data)


def attach_signature(unsigned, entry):
    """Reassemble the signed image. The caller must still verify it against the tablet's vbmeta."""
    require(sha(unsigned)==entry['unsigned'], '待签名镜像与当前固件、内存规格不符')
    meta = base64.b64decode(entry['vbmeta'],validate=True)
    tail = base64.b64decode(entry['footer'],validate=True)
    require(256<=len(meta)<=65536 and len(tail)==64 and len(unsigned)+len(meta)<BOOT_SIZE-BLOCK,
            '已签名记录长度不符')
    footer = avb.AvbFooter(tail)
    require(footer.vbmeta_offset==footer.original_image_size==len(unsigned) and footer.vbmeta_size==len(meta),
            '引导签名偏移不一致')
    image = (unsigned+meta).ljust(BOOT_SIZE-64,b'\0')+tail
    require(sha(image)==entry['signed'], '已签名镜像摘要不符')
    return image


def prepare_boot(parts, fw, work, *, key=None, signed=None, allow_unsigned=False, android_kernel=None):
    """Return the Android Image and a verified carrier or an offline signing request."""
    boot = parts['boot_a']
    old, signer, props, signed_body = verify_chain(boot, parts['vbmeta_a'], parts)
    require(carrier_fd(signed_body) is None, '当前 boot_a 已是 UEFI 载体，不能当作 Android 内核')
    header, android = stock_inputs(signed_body, android_kernel)
    unsigned = boot_image(header, fw.shim, fw.fd)
    check_boot(unsigned, header, fw.shim, fw.fd)
    require(not (key and signed), '签名密钥与已签名镜像二选一')
    image = None
    if not key and not signed:
        entry = signature_catalog().get(sha(boot),{}).get(str(fw.ram))
        if entry and entry['unsigned']==sha(unsigned):
            image = attach_signature(unsigned,entry)
    if not key and not signed and image is None:
        # Only a key already delegated by an intact, signed vbmeta_a can be used.
        for rel in ('private/boot_a.pem', 'tools/testkey_rsa4096.pem'):
            candidate = Path(__file__).resolve().parent/rel
            if candidate.is_file() and avb.RSAPublicKey(str(candidate)).encode() == signer:
                key = candidate
                break
    if not key and not signed and image is None:
        require(allow_unsigned, '缺少本机 boot_a 签名。先导出待签名文件，或指定匹配现有启动链的密钥')
        (work/'boot_a.unsigned.img').write_bytes(unsigned)
        return android, None
    if signed:
        image = Path(signed).read_bytes()
    elif image is None:
        output = work/'boot_a.signed.img'
        output.write_bytes(unsigned)
        sign_image(output, boot, Path(key))
        image = output.read_bytes()
    new, public, new_props, body = verify_chain(image, parts['vbmeta_a'], parts)
    require(public == signer and props == new_props and new.rollback_index == old.rollback_index
            and new.rollback_index_location == old.rollback_index_location, 'boot_a 签名或回滚策略发生变化')
    check_boot(body, header, fw.shim, fw.fd)
    require(resident(image, fw.ram) == sha(fw.fd), 'boot_a 固件版本不匹配')
    return android, image
