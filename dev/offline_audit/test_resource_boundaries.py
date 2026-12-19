"""Synthetic host-side audio and image data; no camera I/O or firmware fixtures."""
from pathlib import Path
import struct
import sys

import pytest

from native_codec import decode, encode_filter0

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src/vertical'))
from verticaltool import imagebank


@pytest.mark.parametrize('count', [1, 30, 31, 32, 61, 62, 63])
def test_audio_frame_and_padding_boundaries(count):
    pcm = [32512 if i % 2 else -32512 for i in range(count)]
    data = encode_filter0(pcm)
    assert len(data) == ((count + 61) // 62) * 64
    samples = decode(data)
    assert samples[:count] == pcm
    assert samples[count:] == [0] * (len(data) // 32 * 31 - count)


@pytest.mark.parametrize('size', [1, 30, 31, 33, 63, 65])
def test_reject_partial_audio_block(size):
    with pytest.raises(ValueError, match='complete 32-byte blocks'):
        decode(bytes(size))


@pytest.mark.parametrize('value', [-32513, 32513])
def test_reject_pcm_without_headroom(value):
    with pytest.raises(ValueError, match='headroom'):
        encode_filter0([value])


def test_image_payload_must_fit_exactly_or_be_rejected():
    header = struct.pack('<8sHHIHH', imagebank.MAGIC, 8, 0, 2 | (2 << 12), 0, 65535)
    record = struct.pack('<IIHHII', 0x1a000000, 0x40000000, 8, 4, 64, 16)
    source = header + record + bytes(64)
    row = imagebank.inspect(source, 0)['records'][0]
    assert row['start'] + row['size'] == len(source)
    for size in (0, 1, 63):
        with pytest.raises(ValueError, match='outside bank'):
            imagebank.inspect(header + record + bytes(size), 0)


@pytest.mark.parametrize('size', [0, 1, 7])
def test_reject_incomplete_image_magic(size):
    with pytest.raises(ValueError, match='Unsupported image-bank header'):
        imagebank.inspect(imagebank.MAGIC[:size], 0)
