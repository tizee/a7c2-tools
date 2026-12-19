"""CLI wrapper for embedding a repacked C2 updater into a FAT12 partition copy."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from desktopapp.embed_updater import embed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--partition-image', type=Path, required=True)
    parser.add_argument('--initrd', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    original = args.partition_image.read_bytes()
    candidate, report = embed(original, args.initrd.read_bytes())
    # Independent pre-existing reader verifies the actual file contents.
    sys.path.insert(0, str(ROOT / 'src/desktopapp/vendor'))
    from fwtool.archive import fat
    actual = {
        e.path: e.contents.read()
        for e in fat.readFat(io.BytesIO(candidate))
        if e.path in ('/boot/initrd.img', '/p1chksum')
    }
    if not actual['/boot/initrd.img'].startswith(args.initrd.read_bytes()):
        raise ValueError('FAT readback of embedded initrd differs')
    with args.output.open('xb') as out:
        out.write(candidate)
    report.update(
        source_sha256=hashlib.sha256(original).hexdigest(),
        candidate_sha256=hashlib.sha256(candidate).hexdigest(),
    )
    args.output.with_suffix('.private.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'changed_sectors'}, indent=2))


if __name__ == '__main__':
    main()
