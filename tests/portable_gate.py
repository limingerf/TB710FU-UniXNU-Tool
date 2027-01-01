"""Smoke test inside the isolated portable Python, no adb, USB or unit-test framework required."""
import subprocess
import shlex

import tb710fu_tool
import transport
import edl


def smoke():
    calls = []
    props = {'getprop ro.product.device':'TB710FU', 'getprop ro.product.model':'TB710FU',
             'getprop ro.boot.slot_suffix':'_a','getprop ro.bootmode':'unknown',
             'getprop sys.boot_completed':'1'}
    def fake(*args,**kwargs):
        if args[1:]==('devices',):
            return 'List of devices attached\nTEST0001\tdevice\n'
        assert args[1:5]==('-s','TEST0001','shell','-T')
        cmd = args[-1]
        if cmd in props:
            return props[cmd]
        parts = shlex.split(cmd)
        assert parts[:2]==['su','-c']
        calls.append(parts[2])
        return {'id -u':'0','bootctl get-current-slot 2>/dev/null || true':'0',
                'cat /sys/firmware/fdt':b'', 'cat /proc/meminfo':'MemTotal: 11800000 kB'}[parts[2]]
    def forbidden(*args,**kwargs):
        raise AssertionError('no processes or USB commands allowed')
    assert len(edl.verify_files())==5
    old,launch = transport.run,subprocess.run
    transport.run,subprocess.run = fake,forbidden
    try:
        for op in ('install','partition','migrate','update-uefi','update-kernel','restore-esp','resume','fastboot-esp'):
            calls.clear()
            try:
                tb710fu_tool.main([op,'--apply'])
            except ValueError as exc:
                assert '核心表' in str(exc) and 'cat /sys/firmware/fdt' in calls, (op,str(exc))
            else:
                raise AssertionError(op+' allowed an unreadable FDT')
    finally:
        transport.run,subprocess.run = old,launch
    print('FDT GATE OK')


if __name__=='__main__':
    smoke()
