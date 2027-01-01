"""TB710FU hardware detection (FDT CPU binning & RAM) and vendor_boot ADT/TOML patcher."""
from dataclasses import dataclass
import hashlib
import re
import struct

from layout import require

ALL_SM8650_MPIDRS = (0x000, 0x100, 0x200, 0x300, 0x400, 0x500, 0x600, 0x700)
E_CORE_MPIDRS = frozenset((0x000, 0x100))
EXPECTED_CPU_COUNT = 6

DRAM_BASE = 0x80000000
RAM_PROFILES = {
    8: {
        'dram_size': 0x980000000,
        'darwinboot_memory_size': 0x180000000,
        'extra_args': (),
    },
    12: {
        'dram_size': 0xA6F600000,
        'darwinboot_memory_size': 0x26F600000,
        'extra_args': ('outside-bs=0', 'outside-splash-tail=0'),
    },
}
MANAGED_RAM_ARGS = frozenset(('outside-bs', 'outside-splash-tail'))
BOOT_ARGS_LIMIT = 1020

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9


@dataclass(frozen=True)
class HardwareInfo:
    ram_gib: int
    ram_detail: str
    mpidrs: tuple[int, ...]
    disabled_mpidrs: tuple[int, ...]
    fdt_sha256: str


# ------------------------- Validation & Formatting -------------------------

def validate_mpidrs(mpidrs) -> tuple[int, ...]:
    vals = tuple(sorted(int(x) for x in mpidrs))
    require(len(vals) == EXPECTED_CPU_COUNT, f'期望 {EXPECTED_CPU_COUNT} 个启用核心，实际检测到 {len(vals)} 个')
    require(len(set(vals)) == EXPECTED_CPU_COUNT, f'检测到重复 CPU MPIDR：{[hex(x) for x in vals]}')
    invalid = [x for x in vals if x not in ALL_SM8650_MPIDRS]
    require(not invalid, f'存在非 SM8650 范围的 CPU MPIDR：{[hex(x) for x in invalid]}')
    return vals


def disabled_for_mpidrs(mpidrs: tuple[int, ...]) -> tuple[int, ...]:
    enabled = set(validate_mpidrs(mpidrs))
    return tuple(x for x in ALL_SM8650_MPIDRS if x not in enabled)


def format_mpidrs(mpidrs) -> str:
    return ', '.join(f'0x{x:x}' for x in mpidrs)


def parse_mpidrs_arg(text: str) -> tuple[int, ...]:
    parts = [p.strip() for p in text.replace(';', ',').split(',') if p.strip()]
    try:
        vals = [int(p, 0) for p in parts]
    except ValueError as exc:
        raise ValueError(f'无法解析 MPIDR 列表：{text}') from exc
    return validate_mpidrs(vals)


# ------------------------- Minimal Pure-Python FDT Parser -------------------------

def _align4(n: int) -> int:
    return (n + 3) & ~3


def _fdt_cstr(blob: bytes, off: int) -> str:
    end = blob.find(b'\0', off)
    require(end >= off, 'FDT 字符串表未以 NUL 结尾')
    return blob[off:end].decode('ascii', 'replace')


def _parse_fdt_nodes(fdt: bytes) -> dict:
    require(len(fdt) >= 40, 'FDT 数据过短')
    magic, totalsize, off_struct, off_strings, _, _, _, _, size_strings, size_struct = struct.unpack_from('>10I', fdt, 0)
    require(magic == FDT_MAGIC, f'非法 FDT 魔数 (0x{magic:08x})')
    require(40 <= totalsize <= len(fdt), 'FDT totalsize 超界')
    require(off_struct + size_struct <= totalsize and off_strings + size_strings <= totalsize, 'FDT 区段超界')

    strings = fdt[off_strings:off_strings + size_strings]
    pos = off_struct
    end = off_struct + size_struct
    root = None
    stack: list[dict] = []

    while pos < end:
        token = struct.unpack_from('>I', fdt, pos)[0]
        pos += 4
        if token == FDT_NOP:
            continue
        if token == FDT_BEGIN_NODE:
            nul = fdt.find(b'\0', pos, end)
            require(nul >= pos, 'FDT 节点名损坏')
            name = fdt[pos:nul].decode('ascii', 'replace')
            pos = _align4(nul + 1)
            node = {'name': name, 'props': {}, 'children': []}
            if stack:
                stack[-1]['children'].append(node)
            else:
                require(root is None, 'FDT 存在多个根节点')
                root = node
            stack.append(node)
        elif token == FDT_END_NODE:
            require(stack, 'FDT END_NODE 不匹配')
            stack.pop()
        elif token == FDT_PROP:
            require(stack and pos + 8 <= end, 'FDT PROP 位置异常')
            plen, nameoff = struct.unpack_from('>II', fdt, pos)
            pos += 8
            require(pos + plen <= end and nameoff < len(strings), 'FDT PROP 长度超界')
            pname = _fdt_cstr(strings, nameoff)
            pval = fdt[pos:pos + plen]
            pos = _align4(pos + plen)
            stack[-1]['props'][pname] = pval
        elif token == FDT_END:
            break
        else:
            raise ValueError(f'未知 FDT token: 0x{token:x}')

    require(root is not None and not stack, 'FDT 结构不完整')
    return root


def _prop_strings(val: bytes | None) -> list[str]:
    if not val:
        return []
    parts = val.split(b'\0')
    if parts and parts[-1] == b'':
        parts = parts[:-1]
    return [p.decode('ascii', 'replace') for p in parts]


def _node_enabled(node: dict) -> bool:
    status = _prop_strings(node['props'].get('status'))
    if not status:
        return True
    return status[0] in ('okay', 'ok')


def parse_fdt_cpus(fdt: bytes) -> tuple[int, ...]:
    """Return sorted enabled CPU MPIDRs from a device's live FDT."""
    root = _parse_fdt_nodes(fdt)
    buses = [c for c in root['children'] if c['name'] == 'cpus']
    require(len(buses) == 1, 'FDT 缺少唯一的 /cpus 节点')
    cpus_node = buses[0]
    addr_cells = struct.unpack('>I', cpus_node['props']['#address-cells'])[0] if '#address-cells' in cpus_node['props'] else 1
    require(addr_cells in (1, 2), f'不支持的 /cpus #address-cells={addr_cells}')

    enabled: list[int] = []
    for child in cpus_node['children']:
        if _prop_strings(child['props'].get('device_type')) != ['cpu']:
            continue
        if not _node_enabled(child):
            continue
        reg = child['props'].get('reg', b'')
        cell_bytes = addr_cells * 4
        require(len(reg) == cell_bytes, f'CPU 节点 {child["name"]} 的 reg 长度异常 ({len(reg)})')
        mpidr = struct.unpack('>I' if addr_cells == 1 else '>Q', reg)[0]
        enabled.append(mpidr)
    return validate_mpidrs(enabled)


def _sum_reg_sizes(node: dict, addr_cells: int, size_cells: int) -> int:
    reg = node['props'].get('reg', b'')
    stride = (addr_cells + size_cells) * 4
    if not reg or stride == 0 or len(reg) % stride != 0:
        return 0
    total = 0
    for off in range(0, len(reg), stride):
        sz_bytes = reg[off + addr_cells * 4:off + stride]
        total += int.from_bytes(sz_bytes, 'big')
    return total


def parse_fdt_ram_gib(fdt: bytes) -> tuple[int, str] | None:
    """Infer 8 or 12 GiB from FDT /memory nodes (or ddr-regions if present)."""
    root = _parse_fdt_nodes(fdt)
    addr_cells = struct.unpack('>I', root['props']['#address-cells'])[0] if '#address-cells' in root['props'] else 2
    size_cells = struct.unpack('>I', root['props']['#size-cells'])[0] if '#size-cells' in root['props'] else 2

    total_bytes = 0
    for child in root['children']:
        is_mem = (
            child['name'] == 'memory'
            or child['name'].startswith('memory@')
            or _prop_strings(child['props'].get('device_type')) == ['memory']
        )
        if is_mem and _node_enabled(child):
            total_bytes += _sum_reg_sizes(child, addr_cells, size_cells)

    if total_bytes < (4 << 30):
        return None
    gib_float = total_bytes / (1 << 30)
    ram_gib = 12 if gib_float > 9.0 else 8
    return ram_gib, f'{ram_gib} GiB (FDT System RAM 约 {gib_float:.2f} GiB)'


def detect_ram_gib_from_meminfo(meminfo_text: str) -> tuple[int, str]:
    m = re.search(r'^MemTotal:\s+(\d+)\s+kB', meminfo_text, re.MULTILINE)
    require(m is not None, '无法从 /proc/meminfo 解析 MemTotal')
    kib = int(m.group(1))
    gib_float = kib / (1024 * 1024)
    require(4.0 <= gib_float <= 20.0, f'MemTotal 数值异常 ({gib_float:.2f} GiB)')
    ram_gib = 12 if gib_float > 9.0 else 8
    return ram_gib, f'{ram_gib} GiB (/proc/meminfo MemTotal 约 {gib_float:.2f} GiB)'


def detect_hardware_from_blobs(fdt: bytes, meminfo_text: str | None = None) -> HardwareInfo:
    mpidrs = parse_fdt_cpus(fdt)
    disabled = disabled_for_mpidrs(mpidrs)
    ram = parse_fdt_ram_gib(fdt)
    if ram is None:
        require(meminfo_text is not None, '无法从 FDT 或 /proc/meminfo 判断物理内存容量')
        ram = detect_ram_gib_from_meminfo(meminfo_text)
    ram_gib, ram_detail = ram
    return HardwareInfo(
        ram_gib=ram_gib,
        ram_detail=ram_detail,
        mpidrs=mpidrs,
        disabled_mpidrs=disabled,
        fdt_sha256=hashlib.sha256(fdt).hexdigest(),
    )


# ------------------------- FAT32 In-Image File Patching -------------------------

@dataclass(frozen=True)
class FatFileRef:
    dir_entry_offset: int
    first_cluster: int
    file_size: int
    cluster_size: int
    cluster_offsets: tuple[int, ...]


def _fat32_geom(v: bytes | bytearray) -> tuple[int, int, int, int, int]:
    b = 4096
    require(len(v) > b + 512 and v[b + 82:b + 87] == b'FAT32', 'vendor_boot FAT32 头部异常')
    bps, spc, rsvd, nfats = struct.unpack_from('<HBHB', v, b + 11)
    fatsz = struct.unpack_from('<I', v, b + 36)[0]
    root_cl = struct.unpack_from('<I', v, b + 44)[0]
    require(bps == 512 and spc >= 1 and nfats == 2 and fatsz > 0, 'FAT32 几何参数异常')
    fat_off = b + rsvd * bps
    fat_bytes = fatsz * bps
    data_off = fat_off + nfats * fat_bytes
    require(v[fat_off:fat_off + fat_bytes] == v[fat_off + fat_bytes:data_off], 'FAT32 主备 FAT 表不一致')
    return fat_off, fat_bytes, data_off, bps * spc, root_cl


def _fat32_chain(v: bytes | bytearray, first_cluster: int) -> tuple[int, tuple[int, ...]]:
    fat_off, fat_bytes, data_off, clsz, _ = _fat32_geom(v)
    max_cl = fat_bytes // 4
    n = first_cluster
    offsets: list[int] = []
    seen: set[int] = set()
    while n < 0x0FFFFFF8:
        require(2 <= n < max_cl and n not in seen, 'FAT32 簇链异常')
        seen.add(n)
        offsets.append(data_off + (n - 2) * clsz)
        n = struct.unpack_from('<I', v, fat_off + n * 4)[0] & 0x0FFFFFFF
    return clsz, tuple(offsets)


def fat32_find_file(v: bytes | bytearray, short_path: str) -> FatFileRef:
    """Find a file in vendor_boot's FAT32 volume by 8.3 short path (e.g. EFI/UNIXNU/UNIXNU~1.TOM)."""
    _, _, _, _, cur_cl = _fat32_geom(v)
    parts = [p.upper() for p in short_path.strip('/').split('/') if p]
    require(parts, '空 FAT32 路径')

    for depth, target in enumerate(parts):
        clsz, offsets = _fat32_chain(v, cur_cl)
        found = None
        for cl_off in offsets:
            for pos in range(cl_off, cl_off + clsz, 32):
                ent = v[pos:pos + 32]
                if ent[0] == 0:
                    break
                if ent[0] == 0xE5 or ent[11] == 0x0F:
                    continue
                name = bytes(ent[0:8]).decode('ascii', 'replace').strip()
                ext = bytes(ent[8:11]).decode('ascii', 'replace').strip()
                fname = f'{name}.{ext}' if ext else name
                if fname.upper() == target:
                    attr = ent[11]
                    fcl = (struct.unpack_from('<H', ent, 20)[0] << 16) | struct.unpack_from('<H', ent, 26)[0]
                    fsize = struct.unpack_from('<I', ent, 28)[0]
                    found = (pos, attr, fcl, fsize)
                    break
            if found:
                break
        require(found is not None, f'FAT32 中找不到 {short_path} (缺失 {target})')
        pos, attr, fcl, fsize = found
        is_last = depth == len(parts) - 1
        if is_last:
            require((attr & 0x10) == 0, f'FAT32 目标是目录而非文件：{short_path}')
            f_clsz, f_offsets = _fat32_chain(v, fcl)
            require(fsize <= len(f_offsets) * f_clsz, f'FAT32 文件大小超出簇链：{short_path}')
            return FatFileRef(pos, fcl, fsize, f_clsz, f_offsets)
        require((attr & 0x10) != 0, f'FAT32 路径中间节点不是目录：{target}')
        cur_cl = fcl
    raise ValueError(f'FAT32 路径解析失败：{short_path}')


def fat32_read_file(v: bytes | bytearray, ref: FatFileRef) -> bytes:
    raw = b''.join(bytes(v[off:off + ref.cluster_size]) for off in ref.cluster_offsets)
    return raw[:ref.file_size]


def fat32_write_file(v: bytearray, ref: FatFileRef, data: bytes) -> FatFileRef:
    cap = len(ref.cluster_offsets) * ref.cluster_size
    require(len(data) <= cap, f'写入数据 ({len(data)} B) 超出已分配 FAT32 簇容量 ({cap} B)')
    for idx, off in enumerate(ref.cluster_offsets):
        chunk = data[idx * ref.cluster_size:(idx + 1) * ref.cluster_size]
        v[off:off + ref.cluster_size] = chunk.ljust(ref.cluster_size, b'\0')
    struct.pack_into('<I', v, ref.dir_entry_offset + 28, len(data))
    return FatFileRef(ref.dir_entry_offset, ref.first_cluster, len(data), ref.cluster_size, ref.cluster_offsets)


# ------------------------- Apple Device Tree (ADT) Patching -------------------------

def _parse_adt_node(buf: bytes | bytearray, pos: int = 0) -> tuple[dict, int]:
    require(pos + 8 <= len(buf), 'ADT 节点头越界')
    nprops, nchildren = struct.unpack_from('<II', buf, pos)
    pos += 8
    props: dict[str, tuple[int, int]] = {}
    for _ in range(nprops):
        require(pos + 36 <= len(buf), 'ADT 属性头越界')
        pname = bytes(buf[pos:pos + 32]).split(b'\0', 1)[0].decode('ascii', 'replace')
        plen = struct.unpack_from('<I', buf, pos + 32)[0] & 0x7FFFFFFF
        val_off = pos + 36
        require(val_off + plen <= len(buf), f'ADT 属性 {pname} 长度越界')
        props[pname] = (val_off, plen)
        pos = val_off + _align4(plen)
    children: list[dict] = []
    for _ in range(nchildren):
        child, pos = _parse_adt_node(buf, pos)
        children.append(child)
    name_off, name_len = props.get('name', (0, 0))
    name = bytes(buf[name_off:name_off + name_len]).rstrip(b'\0').decode('ascii', 'replace') if name_len else ''
    return {'name': name, 'props': props, 'children': children}, pos


def _adt_child(node: dict, name: str) -> dict:
    matches = [c for c in node['children'] if c['name'] == name]
    require(len(matches) == 1, f'ADT 缺少唯一子节点：{name}')
    return matches[0]


def inspect_adt(adt_bytes: bytes) -> dict:
    root, end = _parse_adt_node(adt_bytes, 0)
    require(end == len(adt_bytes), 'ADT 解析长度不匹配')
    chosen = _adt_child(root, 'chosen')
    cpus = _adt_child(root, 'cpus')

    def read_u64(node: dict, key: str) -> int:
        off, ln = node['props'][key]
        require(ln == 8, f'ADT {key} 长度非 8 字节 ({ln})')
        return struct.unpack_from('<Q', adt_bytes, off)[0]

    dram_base = read_u64(chosen, 'dram-base')
    dram_size = read_u64(chosen, 'dram-size')
    mem_size = read_u64(chosen, 'darwinboot-memory-size')

    mpidrs: list[int] = []
    clusters: list[int] = []
    for i in range(EXPECTED_CPU_COUNT):
        cpu = _adt_child(cpus, f'cpu{i}')
        r_off, r_len = cpu['props']['reg']
        c_off, c_len = cpu['props']['cluster-type']
        require(r_len == 4 and c_len == 4, f'ADT cpu{i} reg/cluster-type 长度异常')
        mpidrs.append(struct.unpack_from('<I', adt_bytes, r_off)[0])
        clusters.append(struct.unpack_from('<I', adt_bytes, c_off)[0])

    ram_gib = None
    for candidate, cfg in RAM_PROFILES.items():
        if dram_base == DRAM_BASE and dram_size == cfg['dram_size'] and mem_size == cfg['darwinboot_memory_size']:
            ram_gib = candidate
            break

    return {
        'ram_gib': ram_gib,
        'dram_base': dram_base,
        'dram_size': dram_size,
        'darwinboot_memory_size': mem_size,
        'mpidrs': tuple(mpidrs),
        'cluster_types': tuple(clusters),
    }


def patch_adt(adt_bytes: bytes, *, mpidrs: tuple[int, ...] | None = None, ram_gib: int | None = None) -> bytes:
    buf = bytearray(adt_bytes)
    root, end = _parse_adt_node(buf, 0)
    require(end == len(buf), 'ADT 解析长度不匹配')

    if ram_gib is not None:
        require(ram_gib in RAM_PROFILES, f'不支持的内存配置：{ram_gib} GiB')
        cfg = RAM_PROFILES[ram_gib]
        chosen = _adt_child(root, 'chosen')
        db_off, db_len = chosen['props']['dram-base']
        ds_off, ds_len = chosen['props']['dram-size']
        ms_off, ms_len = chosen['props']['darwinboot-memory-size']
        require(db_len == 8 and ds_len == 8 and ms_len == 8, 'ADT /chosen 内存字段长度异常')
        require(struct.unpack_from('<Q', buf, db_off)[0] == DRAM_BASE, 'ADT dram-base 非 0x80000000')
        struct.pack_into('<Q', buf, ds_off, cfg['dram_size'])
        struct.pack_into('<Q', buf, ms_off, cfg['darwinboot_memory_size'])

    if mpidrs is not None:
        vals = validate_mpidrs(mpidrs)
        cpus = _adt_child(root, 'cpus')
        require([c['name'] for c in cpus['children']] == [f'cpu{i}' for i in range(EXPECTED_CPU_COUNT)],
                'ADT /cpus 子节点顺序不符合 cpu0..cpu5')
        for i, mpidr in enumerate(vals):
            cpu = cpus['children'][i]
            r_off, r_len = cpu['props']['reg']
            c_off, c_len = cpu['props']['cluster-type']
            require(r_len == 4 and c_len == 4, f'ADT cpu{i} reg/cluster-type 长度异常')
            struct.pack_into('<I', buf, r_off, mpidr)
            struct.pack_into('<I', buf, c_off, ord('E') if mpidr in E_CORE_MPIDRS else ord('P'))

    out = bytes(buf)
    check = inspect_adt(out)
    if ram_gib is not None:
        require(check['ram_gib'] == ram_gib, 'ADT 内存配置回读校验失败')
    if mpidrs is not None:
        require(check['mpidrs'] == validate_mpidrs(mpidrs), 'ADT CPU MPIDR 回读校验失败')
    return out


# ------------------------- DarwinBoot unixnu.toml Patching -------------------------

def patch_unixnu_toml(toml_bytes: bytes, ram_gib: int) -> bytes:
    require(ram_gib in RAM_PROFILES, f'不支持的内存配置：{ram_gib} GiB')
    text = toml_bytes.decode('utf-8')
    m = re.search(r'^(args\s*=\s*")([^"]*)("\r?)$', text, re.MULTILINE)
    require(m is not None, 'unixnu.toml 中未找到 args = "..." 行')
    tokens = [tok for tok in m.group(2).split() if tok.split('=', 1)[0] not in MANAGED_RAM_ARGS]
    tokens.extend(RAM_PROFILES[ram_gib]['extra_args'])
    new_args = ' '.join(tokens)
    require(len(new_args.encode('utf-8')) < BOOT_ARGS_LIMIT, f'boot-args 超出 {BOOT_ARGS_LIMIT} 字节上限')
    updated = text[:m.start()] + m.group(1) + new_args + m.group(3) + text[m.end():]
    return updated.encode('utf-8')


# ------------------------- Combined vendor_boot Helpers -------------------------

ADT_FAT_PATH = 'EFI/UNIXNU/PAYLOADS/KERNEL~1.ADT'
TOML_FAT_PATH = 'EFI/UNIXNU/UNIXNU~1.TOM'


def inspect_vendor_hardware(vendor_bytes: bytes) -> dict:
    adt_ref = fat32_find_file(vendor_bytes, ADT_FAT_PATH)
    toml_ref = fat32_find_file(vendor_bytes, TOML_FAT_PATH)
    info = inspect_adt(fat32_read_file(vendor_bytes, adt_ref))
    toml_text = fat32_read_file(vendor_bytes, toml_ref).decode('utf-8', 'replace')
    m = re.search(r'^args\s*=\s*"([^"]*)"', toml_text, re.MULTILINE)
    info['boot_args'] = m.group(1) if m else ''
    return info


def patch_vendor_hardware(v: bytearray, *, mpidrs: tuple[int, ...] | None = None, ram_gib: int | None = None) -> dict:
    if mpidrs is not None or ram_gib is not None:
        adt_ref = fat32_find_file(v, ADT_FAT_PATH)
        adt_old = fat32_read_file(v, adt_ref)
        adt_new = patch_adt(adt_old, mpidrs=mpidrs, ram_gib=ram_gib)
        fat32_write_file(v, adt_ref, adt_new)
    if ram_gib is not None:
        toml_ref = fat32_find_file(v, TOML_FAT_PATH)
        toml_old = fat32_read_file(v, toml_ref)
        toml_new = patch_unixnu_toml(toml_old, ram_gib)
        fat32_write_file(v, toml_ref, toml_new)
    return inspect_vendor_hardware(bytes(v))
