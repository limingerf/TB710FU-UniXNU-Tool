#!/usr/bin/env python3
"""Prepare only the macOS ADT and arguments. No device, partition or boot image I/O."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import tempfile
import time
import tomllib

LOW, HIGH = 0x80000000, 0x880000000
TOP = {8: 0xA00000000, 12: 0xAEF600000}
BASE, SIZE, WINDOW = 'dram-base', 'dram-size', 'darwinboot-memory-size'
EXCLUDED, OUTSIDE = 'darwinboot-memory-excluded', 'darwinboot-memory-outside'
KEPT = 'darwinboot-memory-outside-kept'
GUARDS = struct.pack('<6Q', 0xA6100000, 0xF00000, 0xD0000000, 0x10000, HIGH, 0x200000)
FLAGS = ('outside-bs=0', 'outside-splash-tail=0')
UNSUPPORTED = {'memory-outside', 'outside-unused-pil', 'window-auto', 'payload-disk-outside', 'data-reset'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def publish_stage(stage, output):
    """Publish a complete directory. Windows scanners can briefly hold a new EFI file."""
    delays = iter((0.05, 0.10, 0.20, 0.40, 0.80))
    while True:
        require(not output.exists() and not output.is_symlink(), 'use a new output directory')
        try:
            stage.rename(output)
            return
        except OSError as exc:
            delay = next(delays, None)
            if delay is None or getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            time.sleep(delay)


def chosen(blob):
    """Locate properties in the real root child, never by byte-pattern search."""
    nodes = []
    def walk(pos, depth):
        require(depth <= 32 and pos+8 <= len(blob), 'bad ADT node')
        n, children = struct.unpack_from('<II', blob, pos)
        pos += 8
        props = {}
        for _ in range(n):
            require(pos+36 <= len(blob), 'short property')
            key, length = struct.unpack_from('<32sI', blob, pos)
            require(b'\0' in key, 'bad key')
            key = key.split(b'\0', 1)[0].decode('ascii')
            require(key not in props, 'duplicate property '+key)
            require(pos+36+length <= len(blob), 'invalid length')
            props[key] = (pos, blob[pos+36:pos+36+length])
            pos += 36 + ((length+3) & ~3)
        if depth == 1 and props.get('name', (None,None))[1] == b'chosen\0':
            nodes.append(props)
        else:
            require(not {BASE, SIZE, WINDOW, EXCLUDED, OUTSIDE, KEPT}.intersection(props),
                    'misplaced memory property')
        for _ in range(children):
            pos = walk(pos, depth+1)
        return pos
    require(walk(0, 0) == len(blob) and len(nodes) == 1, 'invalid /chosen')
    return nodes[0]


def memory_tree(blob, ram):
    """Only accept the requested board's bounded high bank. Retain CPU and identity data."""
    props = chosen(blob)
    require({BASE, SIZE, WINDOW, EXCLUDED, OUTSIDE, KEPT} <= props.keys(), 'missing memory slots')
    require('darwinboot-loader-inputs' not in props and
            props.get('darwinboot-memory-floor', (None, bytes(8)))[1] in (bytes(8), struct.pack('<Q',HIGH)),
            'unsupported loader inputs or floor')
    top = TOP[ram]
    for k in (BASE, SIZE, WINDOW):
        require(len(props[k][1]) == 8, 'bad width '+k)
    start, span, window = (struct.unpack('<Q', props[k][1])[0] for k in (BASE, SIZE, WINDOW))
    require(start in (LOW, HIGH) and start+span == top and window == top-HIGH,
            f'need the {ram} GiB board ADT with the matching high window')
    for k in (EXCLUDED, OUTSIDE):
        require(props[k][1] == bytes(1024), 'expected 64 empty range pairs '+k)
    require(props[KEPT][1] in (GUARDS[:32], GUARDS), 'unknown guards, retain and review them first')
    changes = {BASE:struct.pack('<Q', LOW), SIZE:struct.pack('<Q', top-LOW), KEPT:GUARDS}
    out = bytearray(blob)
    for key in sorted(changes,key=lambda k: props[k][0],reverse=True):
        pos, old = props[key]
        value = changes[key]
        out[pos+32:pos+36+len(old)] = struct.pack('<I',len(value))+value
    after = chosen(out)
    require({k:bytes(v) for k,(_,v) in after.items()} ==
            {k:changes.get(k,v) for k,(_,v) in props.items()}, 'ADT readback')
    return bytes(out)


def memory_config(blob):
    doc = tomllib.loads(blob.decode('utf8'))
    entries = [e for e in doc['entry'] if e['id'] == doc['boot']['default']]
    require(len(entries) == 1 and entries[0]['type'] == 'xnu' and entries[0].get('enabled',True),
            'expected an enabled XNU default')
    entry = entries[0]
    old = entry['args']
    args = old.split()
    for key in UNSUPPORTED:
        require(all(t.partition('=')[0] != key for t in args), 'unsupported option '+key)
    for flag in FLAGS:
        supplied = [t for t in args if t.partition('=')[0] == flag.partition('=')[0]]
        require(supplied in ([], [flag]), 'conflicting or repeated '+flag)
        if not supplied:
            args.append(flag)
    removed = []
    if len(' '.join(args).encode('ascii')) >= 1020:
        # Only the two explicit diagnostic defaults may be removed.
        removed = [a for a in args if a in ('serial=3', 'debug=0x14e')]
        args = [a for a in args if a not in removed]
    new = ' '.join(args)
    require(len(new.encode('ascii')) < 1020, 'boot arguments exceed safe limit, no truncation')
    matches = list(re.finditer(rb'(?m)^[ \t]*args[ \t]*=[ \t]*"('+re.escape(old.encode('ascii'))+rb')"',blob))
    require(len(matches) == 1, 'need a unique, literal XNU args line')
    a,b = matches[0].span(1)
    out = blob[:a] + new.encode('ascii') + blob[b:]
    entry['args'] = new
    require(tomllib.loads(out.decode('utf8')) == doc, 'config readback')
    return out, dict(before=len(old), after=len(new), flags=list(FLAGS), removed=removed)


def prepare_pair(adt, toml, ram):
    tree = memory_tree(adt,ram)
    cfg, args = memory_config(toml)
    results = dict(ram_gib=ram, arguments=args, files={
        key:dict(bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest())
        for key,blob in (('kernel.macho.adt',tree), ('unixnu.toml',cfg))})
    return tree, cfg, results


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--ram', type=int, required=True, choices=(8,12))
    cli.add_argument('--adt', type=Path, required=True)
    cli.add_argument('--toml', type=Path, required=True)
    cli.add_argument('--output', type=Path, required=True)
    args = cli.parse_args()
    tree,cfg,report = prepare_pair(args.adt.read_bytes(),args.toml.read_bytes(),args.ram)
    require(not args.output.exists() and not args.output.is_symlink(), 'use a new output directory')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        stage = Path(tmp)/'UniXNU'
        (stage/'Payloads').mkdir(parents=True)
        (stage/'Payloads/kernel.macho.adt').write_bytes(tree)
        (stage/'unixnu.toml').write_bytes(cfg)
        publish_stage(stage, args.output)
    print(json.dumps(report,indent=2))
