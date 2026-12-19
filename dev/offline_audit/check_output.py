"""Characterize host cleanup with synthetic files and no firmware decoder."""
import json
from unittest.mock import Mock, patch

import pytest

from desktopapp import backup, firmwarefactory


def test_interrupted_voice_archive_is_not_published(tmp_path):
    checkpoint = tmp_path / 'checkpoint.private.zip'
    checkpoint.write_bytes(b'project')
    destination = tmp_path / 'voice-resources.private.zip'
    camera = Mock()
    camera.read.side_effect = [b'first resource', TimeoutError('offline fault')]
    with pytest.raises(TimeoutError, match='offline fault'):
        backup.voice_archive(camera, destination, {})
    assert not destination.exists()
    assert checkpoint.read_bytes() == b'project'


def test_recovery_output_survives_decode_failure(tmp_path):
    source = tmp_path / 'source.dat'
    source.write_bytes(b'input')
    out = tmp_path / 'out'
    out.mkdir()
    previous = out / 'BODYDATA.DAT'
    previous.write_bytes(b'previous')
    unrelated = out / 'api' / 'notes.txt'
    unrelated.parent.mkdir()
    unrelated.write_bytes(b'notes')
    args = dict(workspace=str(out), sony_firmware=str(source))
    with patch.object(firmwarefactory, 'decode', side_effect=ValueError('offline fault')):
        with pytest.raises(ValueError, match='offline fault'):
            firmwarefactory.build(args, tmp_path / 'job')
    status, = out.glob('.a7c2-build-*/build.private.json')
    report = json.loads(status.read_text(encoding='utf-8'))
    assert report['phase'] == 'FAILED' and not report['camera_io']
    assert source.read_bytes() == b'input'
    missing = [p.name for p in (previous, unrelated) if not p.exists()]
    assert not missing, f'Lost after failed build: {missing}'
    assert previous.read_bytes() == b'previous' and unrelated.read_bytes() == b'notes'
