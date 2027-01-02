"""Run in the isolated portable runtime. No external process or USB access allowed."""
import subprocess
import shlex

import edl
import tb710fu_tool
import transport
import twrp


def smoke():
    # Windows portable Python cannot fall back to a system-installed LZ4 package.
    import lz4.frame
    import lz4.block
    import struct
    from uefi.tb710fu_android import decode_kernel
    image = bytearray(128)
    struct.pack_into('<I',image,4,0x1400000f)
    image[56:60] = b'ARM\x64'
    packed = lz4.block.compress(bytes(image),store_size=False)
    assert decode_kernel(lz4.frame.compress(bytes(image)))==image
    assert decode_kernel(b'\x02\x21\x4c\x18'+struct.pack('<I',len(packed))+packed)==image
    calls = []
    props = {'getprop ro.product.device':'TB710FU', 'getprop ro.product.model':'TB710FU',
             'getprop ro.boot.slot_suffix':'_a','getprop ro.bootmode':'unknown',
             'getprop sys.boot_completed':'1','getprop ro.twrp.boot':'1','getprop ro.twrp.version':'3.7.1_16-Lenovo Xiaoxin Pad Pro GT',
             'getprop ro.twrp.fastbootd':'0','test -x /system/bin/twrp && echo OK':'OK'}
    def fake(*args,**kwargs):
        if args[1:]==('devices',):
            return 'List of devices attached\nTEST0001\t'+('recovery' if recovery else 'device')+'\n'
        assert args[1:5]==('-s','TEST0001','shell','-T')
        cmd = args[-1]
        if cmd in props:
            return props[cmd]
        if not recovery:
            parts = shlex.split(cmd)
            assert parts[:2]==['su','-c']
            cmd = parts[2]
        assert 'su ' not in cmd
        calls.append(cmd)
        return {'id -u':'0','bootctl get-current-slot 2>/dev/null || true':'0',
                'cat /sys/firmware/fdt':b'', 'cat /proc/meminfo':'MemTotal: 11800000 kB'}[cmd]
    def forbidden(*args,**kwargs):
        raise AssertionError('no processes or USB commands allowed')
    assert len(edl.verify_files())==5 and twrp.inspect()['bytes']==100*1024*1024
    old,launch = transport.run,subprocess.run
    transport.run,subprocess.run = fake,forbidden
    try:
        for recovery in (False,True):
            for locked in (True,False):
                props[transport.LOCK_QUERY] = ('BEGIN\n1\nlocked\ngreen\nEND' if locked else
                                               'BEGIN\n0\nunlocked\norange\nEND')
                for op in ('install','partition','migrate','update-uefi','update-kernel','restore-esp','resume','fastboot-esp'):
                    calls.clear()
                    try:
                        tb710fu_tool.main([op,'--apply']+(['--twrp'] if recovery else []))
                    except ValueError as exc:
                        if locked:
                            assert '解锁' in str(exc) and not calls, (op,str(exc))
                        else:
                            assert '核心表' in str(exc) and 'cat /sys/firmware/fdt' in calls, (op,str(exc))
                    else:
                        raise AssertionError(op+' allowed a locked device or unreadable FDT')
    finally:
        transport.run,subprocess.run = old,launch
    print('FDT GATE OK')


if __name__=='__main__':
    smoke()
