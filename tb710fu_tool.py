"""TB710FU Android + macOS, fixed slot A and a single ESP. CLI and Windows frontend."""
import argparse
import getpass
import json
import sys

import enrollment
from pathlib import Path

from firmware import MENU_PROFILE, PROFILE, TOOL_VERSION
from hardware_profile import HardwareInfo, disabled_for_mpidrs, parse_mpidrs_arg
from layout import require
from offline import Offline, offline_gpt, patch_esp
from transport import Device, read_fdt
from workflow import Options, TITLES, choose_plan, describe_plan, confirm_message, run_action

VERSION = f'27.3 · ESP {TOOL_VERSION} · {MENU_PROFILE}'


def parser():
    p = argparse.ArgumentParser(description='TB710FU 单槽 ESP 工具箱 '+VERSION+
        '。仅支持已解锁的 A 槽。Android root 或 TWRP 必须能读取 /sys/firmware/fdt。',allow_abbrev=False)
    p.add_argument('action', nargs='?',choices=['gui',*TITLES,'fdt','patch-esp','fastboot-esp','twrp-install','assets','verify-package'],default='gui',
                   help='不指定操作时启动桌面工具箱。CLI 默认只读，写入需 --apply 和现场确认')
    intent = p.add_mutually_exclusive_group()
    intent.add_argument('--apply',action='store_true',help='执行设备写入或导出待签名 boot_a')
    intent.add_argument('--dry-run',action='store_true',help='只读，完整预检但不写平板')
    p.add_argument('--twrp',action='store_true',help='从已启动的 TWRP 读取本机 FDT 和操作，不刷入 Recovery')
    p.add_argument('--from-android',action='store_true',help='仅 twrp-install，从无 root 的 Android 开始。默认在 Bootloader Fastboot 开始')
    p.add_argument('--gib',type=int,help='unixnu 整 GiB 总量，不含 ESP')
    p.add_argument('--esp-mib',type=int,help='新 ESP 大小，默认 512 MiB。已有 ESP 自动复用')
    p.add_argument('--mode',choices=('free','rebuild','keep','migrate'),default='free',
                   help='使用未分配空间 / 重建 Android / 保留布局 / 预览迁移')
    p.add_argument('--reset-macos',action='store_true',help='允许重装已有 macOS，丢弃旧 Data')
    p.add_argument('--no-android-reboot',action='store_true',help='保留 Android 时，若映射未刷新则等手动重启。重建须进 9008')
    p.add_argument('--serial',help='限定设备序列号。离线模板生成时指定 8 位序列号')
    p.add_argument('--ram',type=int,choices=(8,12),help='离线内存规格，在线仅用于核对')
    p.add_argument('--root',type=Path,help='27.3 完整根镜像 .img / .zst，或 7 个分卷中的 .001')
    p.add_argument('--username',help='首次安装的 macOS 管理员短用户名，可在执行时输入')
    p.add_argument('--no-pin',action='store_true',help='首次安装使用系统密码和屏幕键盘，跳过 PIN 设置')
    p.add_argument('--firmware',type=Path,default=PROFILE,help='主线 macos-esp-*gb 和 A 槽内核目录')
    p.add_argument('--signed-boot',type=Path,help='本机签好的 96 MiB boot_a.img')
    p.add_argument('--avb-key',type=Path,help='与本机 vbmeta_a 已委派的 boot 公钥对应的密钥')
    p.add_argument('--charging',type=Path,help='同版 adsp.mbn 与 adsp_dtb.mbn 所在目录')
    p.add_argument('--android-kernel',type=Path,help='首次安装或旧双槽迁移可选。仅从匹配的 boot v0–v4、Image、gzip 或 LZ4 中提取内核')
    p.add_argument('--backup',type=Path,help='恢复用的备份目录或 Fastboot 同机上次写入回执目录')
    p.add_argument('--offline',type=Path,help='只读，从本地 GPT 与分区备份目录预检')
    p.add_argument('--mpidrs',help='仅限离线，指定 6 个 MPIDR，如 0,0x200,0x300,0x400,0x600,0x700')
    p.add_argument('--stock-zip',type=Path,help='离线使用含同版 Android 启动链的 ZIP')
    p.add_argument('--source-esp',type=Path,help='离线或 Fastboot 维护时使用的同机完整 FAT32 镜像')
    p.add_argument('--output',type=Path,help='patch-esp 输出到新的本地目录')
    scope = p.add_mutually_exclusive_group()
    scope.add_argument('--include-kernel',action='store_true',help='离线或 Fastboot 更新同时替换 A 槽内核')
    scope.add_argument('--kernel-only',action='store_true',help='离线或 Fastboot 只更新 A 槽内核，保留菜单')
    p.add_argument('--json',action='store_true',help='打印可机读的预检或分区结果')
    return p


def _confirm(job):
    print('\n最后核对\n'+confirm_message(job))
    target = 'APPLY '+job.s['serial']
    return input(f'输入 {target} 继续，直接回车取消 > ').strip()==target


def main(argv=None):
    args = parser().parse_args(argv)
    action = args.action
    require(not args.android_kernel or action in ('install','migrate'),
            '--android-kernel 仅用于首次安装或旧双槽迁移，维护任务保留原 Android 内核')
    require(action=='install' or (args.username is None and not args.no_pin),'账户选项仅适用于 install')
    require(not args.from_android or action=='twrp-install','--from-android 仅用于 twrp-install')
    require(not args.twrp or (not args.offline and (action in (*TITLES,'fdt') or (action=='fastboot-esp' and args.apply))),
            '--twrp 仅用于已进入 TWRP 的在线任务，不会刷入 TWRP')
    if action=='fdt':
        defaults = vars(parser().parse_args([action]))
        require(all(k in ('serial','dry_run','twrp','json') or v==defaults[k] for k,v in vars(args).items()),
                '核心表检测仅支持 --serial、--twrp、--dry-run 和 --json，不接受刷写或离线参数')
        result = read_fdt(args.serial,twrp=args.twrp,log=(lambda _:None) if args.json else print)
        if args.json:
            print(json.dumps(result,ensure_ascii=False,indent=2))
        return result
    if action=='twrp-install':
        import twrp
        defaults = vars(parser().parse_args([action]))
        allowed = {'serial','apply','dry_run','from_android','json'}
        require(all(k in allowed or v==defaults[k] for k,v in vars(args).items()),
                'TWRP 准备不能混用安装、签名、分区、ESP 或离线参数')
        def authorize(message,serial):
            print(message, file=sys.stderr)
            target = 'TWRP '+serial
            print(f'输入 {target} 继续，回车取消 > ',end='',flush=True,file=sys.stderr)
            return input().strip()==target
        device = twrp.prepare(args.serial,apply=args.apply,from_android=args.from_android,confirm=authorize,
                              log=(lambda _:None) if args.json else print)
        result = dict(dry_run=not args.apply,from_android=args.from_android,sha256=twrp.IMAGE_SHA,
                      recovery_verified=device is not None)
        if device:
            hw = device.hardware()
            result.update(mpidrs=list(hw.mpidrs),ram_gib=hw.ram_gib,cpu_source='/sys/firmware/fdt')
        if args.json:
            print(json.dumps(result,ensure_ascii=False,indent=2))
        return result
    if action=='gui':
        require(not args.apply and not args.dry_run, '图形界面请直接运行，无需执行参数')
        from desktop import launch
        return launch()
    if action=='assets':
        from release import inspect_assets
        require(not args.apply,'资源检查不支持写入')
        r = inspect_assets(args.firmware,log=(lambda _:None) if args.json else print,
                           official=args.firmware.resolve()==PROFILE.resolve())
        if args.json:
            print(json.dumps(r,indent=2))
        return r
    if action=='verify-package':
        import release
        require(not args.apply and (PROFILE.parent/'manifest.json').is_file(),
                '请在完整解压的便携包内执行 verify-package')
        n = release.verify_folder()
        print(json.dumps(dict(verified=n)) if args.json else f'发布包 {n} 个文件校验通过')
        return n
    if action=='fastboot-esp':
        from fastboot_esp import maintain
        require(args.mode=='free' and args.gib is None and args.esp_mib is None and
                not (args.output or args.offline or args.reset_macos or args.avb_key or args.signed_boot or
                     args.root or args.charging or args.stock_zip or args.ram or args.mpidrs) and args.firmware==PROFILE,
                'Fastboot 仅接受 --serial、--source-esp、--backup 和 --include-kernel 等 ESP 维护参数')
        def ask(message,serial):
            print(message)
            target = 'ESP '+serial
            return input(f'输入 {target} 继续，回车取消 > ').strip()==target
        result = maintain(args.serial,twrp=args.twrp,source=args.source_esp,backup=args.backup,
                        kernel=args.include_kernel,kernel_only=args.kernel_only,apply=args.apply,
                        confirm=ask,log=(lambda _:None) if args.json else print)
        if args.json:
            print(json.dumps(result,indent=2,ensure_ascii=False))
        return result
    if action=='patch-esp':
        require(args.source_esp and args.output and args.ram and not args.apply and not args.dry_run,
                '本地生成需 --source-esp、--output 和 --ram，不接受写入设备参数')
        result = patch_esp(args.source_esp,args.output,args.ram,profile=args.firmware,
                           kernel=args.include_kernel,kernel_only=args.kernel_only)
        print(json.dumps(result,indent=2,ensure_ascii=False) if args.json else f'已生成 {args.output}，未连接平板')
        return result
    require(not (args.source_esp or args.output or args.include_kernel or args.kernel_only), '请使用离线或 Fastboot 维护入口')
    require(not args.apply or action not in ('check','plan'), '检查和容量预览始终只读')
    require(args.offline or not (args.mpidrs or args.stock_zip), '在线模式自动检测 CPU 和 Android 来源')
    require(not args.offline or not args.apply or action=='export-boot', '离线备份不能用于设备写入')
    require(not args.avb_key or not args.signed_boot, '签名输入二选一')
    require(not args.no_android_reboot or args.mode!='rebuild', '重建 Android 必须进入 9008 并重启')
    require(not args.backup or action=='restore-esp','仅 restore-esp 接受 --backup')
    opt = Options(action,args.mode,args.gib,args.esp_mib,args.root,args.firmware,args.signed_boot,
                  args.avb_key,args.charging,args.backup,args.ram,args.reset_macos,
                  not args.no_android_reboot,not args.apply,android_kernel=args.android_kernel)
    def log(line):
        if not args.json:
            print(line,flush=True)
    if args.offline and action=='plan':
        result = choose_plan(offline_gpt(args.offline),opt)
        describe_plan(result,log)
    else:
        if args.offline:
            require(action!='resume' and args.serial and args.ram and args.mpidrs,
                    '离线检查需 --serial、--ram 和 --mpidrs。中断续跑只适用于原设备')
            ids = parse_mpidrs_arg(args.mpidrs)
            hw = HardwareInfo(args.ram,'离线',ids,disabled_for_mpidrs(ids),'offline')
            d = Offline(args.offline,hw,args.serial,args.stock_zip)
            log('仅验证本地文件，未连接设备。没有验证解锁状态、实时核心表和设备写入条件。')
        else:
            d = Device(args.serial,twrp=args.twrp)
        password = pin = None
        if action=='install':
            opt.username = enrollment.validate_name(args.username if args.username is not None else 'tb710fu')
            opt.enable_pin = not args.no_pin
            if args.apply:
                require(sys.stdin.isatty(), '请在交互终端运行，系统密码和 PIN 不接受管道或命令行参数')
                if args.username is None:
                    opt.username = enrollment.validate_name(input('管理员用户名 [tb710fu] > ').strip() or 'tb710fu')
                password = getpass.getpass('设置系统密码，至少 10 个字符 > ')
                require(password==getpass.getpass('再次输入系统密码 > '),'两次密码不一致')
                if not args.no_pin:
                    answer = input('使用 OPD 触控 PIN 登录和解锁？系统密码将加密保存 [Y/n] > ').strip().lower()
                    require(answer in ('','y','yes','是','n','no','否'),'请输入 Y 或 N')
                    opt.enable_pin = answer not in ('n','no','否')
                if opt.enable_pin:
                    pin = getpass.getpass('设置 4–8 位数字 PIN > ')
                    require(pin==getpass.getpass('再次输入 PIN > '),'两次 PIN 不一致')
        result = run_action(d,opt,password=password,pin=pin,confirm=_confirm,log=log)
    if args.json:
        if action=='plan':
            result = dict(partitions=result.describe(), formats_android=result.formats_android,
                          mode=result.mode,reserve_mib=result.reserve_mib)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    return result


if __name__=='__main__':
    try:
        main()
    except (Exception,KeyboardInterrupt) as error:
        raise SystemExit(f'已停止。{error or "操作已取消"}') from None
