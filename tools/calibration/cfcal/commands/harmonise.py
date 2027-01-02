"""cfcal harmonise: one image size for a folder that holds one frame at several scales (README.md, "cfcal run"; #230).

`cfcal run` calls it before detect. The larger photos are downscaled by the exact factor (INTER_AREA) to lossless PNG in
--out, the others linked there, and the record written as JSON; the originals are never touched. Sizes that are not one
frame scaled are refused (exit 2) with the workflow's advice (cfcal/harmonise.py).
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from cfcal import harmonise

NAME = 'harmonise'
HELP = ('Downscale the larger photos of a folder that holds one frame at several scales to the smallest size (exact factor, '
        'INTER_AREA, lossless PNG in --out; the originals untouched), or refuse sizes that are not one frame scaled.')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('images', nargs='+', type=Path, help='the photos (JPEG or PNG)')
    parser.add_argument('-o', '--out', type=Path, required=True,
                        help='the directory for the harmonised set (the re-saved PNGs and links to the others)')
    parser.add_argument('--record', type=Path, required=True, help='the JSON record of what was re-saved (cfcal run: WORK/harmonise.json)')
    parser.add_argument('--force', action='store_true', help='replace an existing --out and --record')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    missing = [str(p) for p in args.images if not p.is_file()]
    if missing:
        raise FileNotFoundError(f'No such image: {", ".join(missing)}')
    for target in (args.out, args.record):
        if (target.exists() or target.is_symlink()) and not args.force:
            raise FileExistsError(f'{target} exists; pass --force to replace it.')
    if args.out.is_dir() and not args.out.is_symlink():
        shutil.rmtree(args.out)
    elif args.out.exists() or args.out.is_symlink():
        args.out.unlink()
    args.record.unlink(missing_ok=True)
    try:
        record = harmonise.write(list(args.images), args.out)
    except harmonise.HarmoniseError as error:
        raise ValueError(str(error)) from None
    record['directory'] = args.out.name if record['harmonised'] else None
    args.record.parent.mkdir(parents=True, exist_ok=True)
    args.record.write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print(harmonise.summary(record))
    for r in record['resaved']:
        print(f'  {r["file"]}: {r["fromSize"][0]}×{r["fromSize"][1]} → {r["toSize"][0]}×{r["toSize"][1]} as {r["as"]}'
              + ('' if r['exifCopied'] else ' (no EXIF to copy)'))
    print(f'{args.record}: written')
    return 0
