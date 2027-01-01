"""TB710FU hardware detection (FDT CPU binning & RAM) and ESP Apple device tree patcher."""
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
    },
    12: {
        'dram_size': 0xA6F600000,
        'darwinboot_memory_size': 0x26F600000,
    },
}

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
    require(40 <= totalsize == len(fdt) <= 16 << 20, 'FDT 标头长度与实际读取长度不符')
    require(40 <= off_struct and off_struct % 4 == size_struct % 4 == 0
            and off_struct + size_struct <= off_strings and size_strings > 0, 'FDT 结构区无效')
    require(off_struct + size_struct <= totalsize and off_strings + size_strings <= totalsize, 'FDT 区段超界')

    strings = fdt[off_strings:off_strings + size_strings]
    pos = off_struct
    end = off_struct + size_struct
    root = None
    ended = False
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
            require(pname not in stack[-1]['props'], 'FDT 重复属性')
            stack[-1]['props'][pname] = pval
        elif token == FDT_END:
            ended = True
            break
        else:
            raise ValueError(f'未知 FDT token: 0x{token:x}')

    require(ended and root is not None and not stack, 'FDT 结构不完整')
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
    seen = set()
    for child in cpus_node['children']:
        if _prop_strings(child['props'].get('device_type')) != ['cpu']:
            continue
        status = child['props'].get('status', b'okay\0')
        require(status in (b'okay\0', b'ok\0', b'disabled\0', b'fail\0') or
                re.fullmatch(rb'fail-[A-Za-z0-9_-]+\x00', status), 'CPU 节点状态异常，无法确认核心表')
        reg = child['props'].get('reg', b'')
        cell_bytes = addr_cells * 4
        require(len(reg) == cell_bytes, f'CPU 节点 {child["name"]} 的 reg 长度异常 ({len(reg)})')
        mpidr = struct.unpack('>I' if addr_cells == 1 else '>Q', reg)[0]
        require(mpidr in ALL_SM8650_MPIDRS and mpidr not in seen, 'CPU 节点 MPIDR 非法或重复')
        seen.add(mpidr)
        if _node_enabled(child):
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

    if not total_bytes:
        return None
    gib_float = total_bytes / (1 << 30)
    require(5.5 <= gib_float <= 8.5 or 9.5 <= gib_float <= 12.5, '无法区分 8 / 12 GiB 内存规格')
    ram_gib = 12 if gib_float > 9.0 else 8
    return ram_gib, f'{ram_gib} GiB (FDT System RAM 约 {gib_float:.2f} GiB)'


def detect_ram_gib_from_meminfo(meminfo_text: str) -> tuple[int, str]:
    m = re.search(r'^MemTotal:\s+(\d+)\s+kB', meminfo_text, re.MULTILINE)
    require(m is not None, '无法从 /proc/meminfo 解析 MemTotal')
    kib = int(m.group(1))
    gib_float = kib / (1024 * 1024)
    require(4.0 <= gib_float <= 20.0, f'MemTotal 数值异常 ({gib_float:.2f} GiB)')
    require(5.5 <= gib_float <= 8.5 or 9.5 <= gib_float <= 12.5, '无法区分 8 / 12 GiB 内存规格')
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
    if meminfo_text and 'MemTotal:' in meminfo_text:
        require(detect_ram_gib_from_meminfo(meminfo_text)[0] == ram_gib, 'FDT 和内核内存读数冲突')
    return HardwareInfo(
        ram_gib=ram_gib,
        ram_detail=ram_detail,
        mpidrs=mpidrs,
        disabled_mpidrs=disabled,
        fdt_sha256=hashlib.sha256(fdt).hexdigest(),
    )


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
        require(pname not in props, 'ADT 重复属性')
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
