"""Import local build outputs. Never copy a personal ESP, Android boot or Data seed."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil

from espfs import volume
from firmware import (PROFILE, KERNEL, ANDROID, ADSP, DTB, ZUXOS_470, BUILD_470, Firmware,
                      charging, load_kernel, sha, require)
from layout import digest


def import_assets(reference, artifacts, output, *, include_charging=False):
    reference, artifacts, output = map(Path, (reference, artifacts, output))
    manifest = json.loads((reference/'verification.json').read_bytes())
    require(digest(reference/'esp.img') == manifest['esp_sha256'] and manifest['slot'] == 'a',
            '需要同次构建的完整 ESP 验证回执')
    with volume(reference/'esp.img') as esp:
        # The allowlist excludes serialized ADTs, seeds, custom accounts and device files.
        kernel = esp.read(KERNEL)
        require(sha(kernel) == manifest['files'][KERNEL]['sha256'], '内核与回执不一致')
        stock = esp.read(ANDROID) if include_charging else None
        pair = {k:esp.read(k) for k in (ADSP, DTB)} if stock else {}
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        for size in (8,12):
            name = f'macos-esp-{size}gb'
            dest = stage/name
            dest.mkdir()
            for f in ('profile.json','BootShim.bin','SILICIUM_UEFI.fd','MENU.EFI','TBMEM.EFI'):
                shutil.copyfile(artifacts/name/f, dest/f)
            Firmware.load(size, stage)
        (stage/'kernel.macho.lzma').write_bytes(kernel)
        fields = ('tag','board','tree','slot','layout','prelink_sha256','kernel_uuid')
        report = {**{k:manifest[k] for k in fields}, 'files':{KERNEL:manifest['files'][KERNEL]}}
        (stage/'kernel.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf8')
        load_kernel(stage)
        if pair:
            require(sha(stock) == ZUXOS_470, '只自动匹配已复核的 .470 关机充电文件')
            target = stage/'charging'/ZUXOS_470
            target.mkdir(parents=True)
            for path, raw in pair.items():
                (target/Path(path).name.lower()).write_bytes(raw)
            charging(stock, target, version=BUILD_470)
        paths = [p.relative_to(stage) for p in stage.rglob('*') if p.is_file()]
        for p in paths:
            require(not (output/p).exists() or digest(output/p) == digest(stage/p),
                    f'已有不同版本 {output/p}，请另选 --output 目录')
        for p in paths:
            if not (output/p).exists():
                (output/p).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(stage/p, output/p)
    return len(paths)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--reference', required=True, type=Path, help='esp.img + verification.json 目录')
    cli.add_argument('--artifacts', required=True, type=Path, help='包含两套 macos-esp-*gb 的目录')
    cli.add_argument('--output', type=Path, default=PROFILE)
    cli.add_argument('--charging', action='store_true', help='同时导入与 .470 原厂 Image 匹配的 ADSP 两件套')
    options = cli.parse_args()
    print('已核验文件数', import_assets(options.reference, options.artifacts, options.output,
                                      include_charging=options.charging))
