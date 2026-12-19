"""CLI wrapper for offline C2 updater trust policy generation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from desktopapp.trust_image import LIBRARIES, VERIFY_KEY, VERIFY_SIGNATURE, pin_library


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--original-root', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from Cryptodome.PublicKey import RSA
    public = args.public_key.read_bytes()
    key = RSA.import_key(public)
    if key.has_private() or key.size_in_bits() != 2048:
        raise ValueError('Select an RSA-2048 public key, not a private key')
    args.output.mkdir(parents=True, exist_ok=False)
    report = dict(
        camera_io=False,
        trust_policy='owner-public-key-pin',
        factory_trust_enrollment=False,
        device_ready=False,
        libraries={},
    )
    for name in LIBRARIES:
        patched, row = pin_library((args.original_root / 'usr/lib' / name).read_bytes(), public)
        dest = args.output / 'usr/lib' / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(patched)
        report['libraries'][name] = row
    dest = args.output / 'etc/VerificationKey.pem'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(public)
    (args.output / 'trust-policy.private.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
