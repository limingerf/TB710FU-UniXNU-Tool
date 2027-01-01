"""Assign ownership to the fresh build from build_tablet.py, never to a device."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tablet import ACCOUNT, Seed, tag, require


def seal(directory, output):
    raw = (directory/'input.dbr').read_bytes()
    disk = Seed(raw)
    owners = json.loads((directory/'owners.json').read_bytes())
    by_id = {n[0]:name for name,n in owners.items()}
    require(len(owners) == len(by_id) and all(o >= 9924 for o in by_id), 'Unexpected inode map')
    slot = disk.enrollment_page()
    request_id = owners['Library/Application Support/org.unixnu.OPDUnlock/pending.json'][0]
    found = []
    seen = set()

    def visit(node):
        require(node not in seen, 'Repeated node')
        seen.add(node)
        page = disk.page(disk.nodes[node][1])
        level, = struct.unpack_from('<H',page,34)
        rows = list(disk.entries(node))
        if level:
            for _,value in rows:
                visit(struct.unpack('<Q',value)[0])
            return
        changed = False
        for i,(key,value) in enumerate(rows):
            kind, obj = tag(key)
            if obj == request_id and kind == 8:
                found.append(struct.unpack_from('<QQ',value))
            if kind != 3 or obj not in by_id:
                continue
            path = by_id.pop(obj)
            _,uid,gid,mode = owners[path]
            user = path.startswith('Users/tb710fu/Library/')
            require((uid,gid) == ((501,20) if user else (0,0)) and
                    path.startswith(('Applications/OPDTouchControl.app','Library/','Users/tb710fu/Library/','usr/local/bin'))
                    and mode in (0o600,0o644,0o700,0o755), 'Unexpected file metadata '+path)
            owner, group, bits = struct.unpack_from('<IIH',value,72)
            require((owner,group) in ((99,99),(501,20),(0,0)) and bits & 0o7777 == mode,
                    'Unexpected disk ownership '+path)
            rows[i] = (key,value[:72] + struct.pack('<II',uid,gid) + value[80:])
            changed = True
        if changed:
            disk.save(node,rows)

    visit(1028)
    require(not by_id and found == [(4096,slot)], 'Missing inodes or enrollment extent')
    # Run the longest supported customization against a throwaway copy.
    test = Seed(disk.raw)
    require(list(test.accounts('a'*31,bytes(275))) == [4891], 'Unexpected account layout')
    with output.open('xb') as f:
        f.write(disk.raw)
    print('Verified',len(owners),'inodes,',len(seen),'nodes, request page',slot)
    print(hashlib.sha256(disk.raw).hexdigest(),output)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('build',type=Path)
    p.add_argument('output',type=Path)
    args = p.parse_args()
    seal(args.build,args.output)
