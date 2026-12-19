"""Inventory tracked native files and isolate reviewed, host-only memory helpers."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
HELPERS = {
    'src/shutter_sound/native/sound_files.c': ('equal',),
    'src/shutter_sound/native/sound_probe.c': ('equal',),
    'src/vertical/native/aliases.c': ('rs_same', 'rs_len'),
    'src/vertical/native/portrait_frames.c': ('pf_same', 'pf_len'),
    'src/looks/native/names.c': ('same',),
}


def extract(source, name):
    # Only accept the reviewed leaf shapes, never the surrounding worker code.
    pattern = rf'^static (?:int|u32) {name}\([^()]*\) *\{{[^{{}}#]*\}}'
    matches = re.findall(pattern, source, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError(f'Expected one standalone definition of {name}')
    return matches[0]


def inventory(destination):
    paths = subprocess.check_output(
        ['git', 'ls-files', '-z', '--', '*.c', '*.h', '*.so'], cwd=ROOT
    ).decode().rstrip('\0').split('\0')
    counts = Counter()
    objects = set()
    for path in paths:
        file = ROOT / path
        counts[file.suffix] += 1
        if file.suffix == '.so':
            digest = sha256(file.read_bytes()).hexdigest()
            objects.add(digest)
            print(f'{path}\tbinary only; provenance unverified\t{digest}')
            continue
        source = file.read_text(encoding='utf-8')
        flags = [tag for tag in ('PATCH_MANIFEST', '__asm__') if tag in source]
        if re.search(r'#include\s+"[^"\n]+\.c"', source):
            flags.append('includes C')
        names = HELPERS.get(path, ())
        status = 'isolated: ' + ', '.join(names) if names else 'not exercised'
        print(f'{path}\t{len(source.splitlines())} lines\t{status}\t{", ".join(flags)}')
        if names and destination:
            definitions = [extract(source, name) for name in names]
            header = destination / (file.stem + '.h')
            header.write_text('\n'.join(definitions) + '\n', encoding='utf-8')
    missing = HELPERS.keys() - set(paths)
    if missing:
        raise ValueError(f'Missing sources: {sorted(missing)}')
    print(f'{counts[".c"]} C, {counts[".h"]} headers, {counts[".so"]} libraries '
          f'({len(objects)} unique); no complete translation units run')


if __name__ == '__main__':
    inventory(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
