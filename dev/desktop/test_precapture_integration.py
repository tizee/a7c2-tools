"""Integration tests for shared A7_FIXED arena, single-source-of-truth parity, and official 2.01 compose."""
import io
import math
import os
import stat
import struct
import subprocess
import sys
import tarfile
import wave
from pathlib import Path
import pytest

from desktopapp import firmwarefeatures, firmwarelocal, firmwarewbi
from looktool import fixedarena, fixedbankcode, fixedlayout, fixedregion
from precapture import apply_ap, apply_cp, build_native, compile_precapture, initial_state_bytes


def test_fixedarena_bounds_and_veneer_validation():
    code, meta = fixedarena.compose_code({'fixed_looks': b'\x01' * 64, 'precapture': b'\x02' * 128})
    assert meta['fixed_looks']['va'] == fixedlayout.CODE_START
    assert meta['precapture']['va'] == fixedlayout.CODE_START + 0x1000
    assert code[:64] == b'\x01' * 64
    assert code[0x1000:0x1080] == b'\x02' * 128

    with pytest.raises(ValueError):
        fixedarena.compose_code({})
    with pytest.raises(ValueError):
        fixedarena.compose_code({'unknown': b'\x01'})
    with pytest.raises(ValueError):
        fixedarena.compose_code({'fixed_looks': b'\x01' * 0x1001})

    base, blob, addrs = fixedarena.compose_veneers([('a', 0x02701000), ('b', 0x02701120)])
    assert base == fixedarena.PRECAPTURE_VENEER_START
    assert len(blob) == 16
    assert addrs == {'a': base, 'b': base + 8}
    assert fixedarena.is_valid_veneer_slice(blob + fixedarena.THUMB_NOP * 4)
    # Reject jump outside A7_FIXED RX range
    bad = fixedarena.THUMB_LDR_PC_IMM0 + struct.pack('<I', 0x00400001)
    assert not fixedarena.is_valid_veneer_slice(bad)
    # Reject non-Thumb target
    bad2 = fixedarena.THUMB_LDR_PC_IMM0 + struct.pack('<I', 0x02701000)
    assert not fixedarena.is_valid_veneer_slice(bad2)


def test_fixedregion_standalone_state_init_roundtrip():
    cp = bytearray(0x1140B80)
    # Populate minimum stock segment headers & SOLID/STACK table records expected by fixedregion.prepare
    struct.pack_into('<3I', cp, 0x20124, 0, fixedarena.STOCK_TEXT_LEN, fixedarena.TEXT_BASE_VA)
    struct.pack_into('<3I', cp, 0x20130, 0xB08000, 0x496B84, 0xC30000)
    struct.pack_into('<3I', cp, 0x2013C, 0xF9F000, 0x141B80, 0x10C7000)
    struct.pack_into('<3I', cp, 0x20148, 0x10E2000, 0x97BF5C, 0x120A000)
    struct.pack_into('<3I', cp, 0x20154, 0, 0x4000, 0x1B88000)
    struct.pack_into('<3I', cp, 0x20160, 0, 0x8000, 0x1B8C000)
    # Stock boot/getter instructions expected by fixedregion.prepare
    asm = fixedregion._assembler()
    cp[0x1083A0 - fixedregion.BASE:0x1083A4 - fixedregion.BASE] = asm(['bl 0x108974'], 0x1083A0)
    cp[0x108520 - fixedregion.BASE:0x108524 - fixedregion.BASE] = asm(['bl 0x108768'], 0x108520)
    cp[0x6314A8 - fixedregion.BASE:0x6314C0 - fixedregion.BASE] = asm(
        fixedregion._value('r2', fixedregion.TABLE_SOURCE_VA) + ['str r2,[r0]', 'mov r0,#19', 'str r0,[r1]', 'bx lr'],
        0x6314A8,
    )
    cp[0x6314C0 - fixedregion.BASE:0x6314D0 - fixedregion.BASE] = asm(
        ['mov r2,#0', 'str r2,[r0]', 'str r2,[r1]', 'bx lr'],
        0x6314C0,
    )
    struct.pack_into('<5I', cp, fixedregion.TABLE_SOURCE_VA - fixedregion.BASE + 20 * 4, 0x128000, 0x29D8000, 2, 0, 0x128000)
    struct.pack_into('<5I', cp, fixedregion.TABLE_SOURCE_VA - fixedregion.BASE + 20 * 5, fixedlayout.REGION_END, 0x900000, 0, 0, 0)

    staged, text_w = fixedarena.ensure_retained_text(bytes(cp))
    assert len(text_w) == 1
    assert fixedarena.ensure_retained_text(staged)[1] == []
    state_init = initial_state_bytes()
    assert len(state_init) == 64
    code, _ = fixedarena.compose_code({'precapture': b'\x00\xbf' * 64})
    out, report = fixedregion.prepare(staged, code, b'', state_init=state_init)
    assert report['exact_inverse'] is True
    # Confirm state_init was placed in the source code prefix right after code
    state_off = (len(code) + 3) & ~3
    assert out[fixedregion.SOURCE_CODE_START + state_off:fixedregion.SOURCE_CODE_START + state_off + 64] == state_init


def test_single_source_of_truth_state_init_and_allocator_relink(tmp_path, monkeypatch):
    """Finding 5: Python initial_state_bytes() matches C pc_ctx_init(), and ELF follows fixedarena."""
    zig_bin = build_native.find_zig()
    dump_c = tmp_path / 'dump_ctx.c'
    dump_c.write_text(
        '#include <stdio.h>\n'
        '#include "pc_core.h"\n'
        'int main(void) {\n'
        '    pc_ctx_t ctx;\n'
        '    if (pc_ctx_init(&ctx) != PC_STATUS_OK) return 1;\n'
        '    return fwrite(&ctx, 1, sizeof ctx, stdout) == sizeof ctx ? 0 : 2;\n'
        '}\n',
        encoding='utf-8',
    )
    exe = tmp_path / 'dump_ctx'
    env = os.environ.copy()
    env['ZIG_GLOBAL_CACHE_DIR'] = str(tmp_path / 'zig-global')
    env['ZIG_LOCAL_CACHE_DIR'] = str(tmp_path / 'zig-local')
    subprocess.run(
        [
            zig_bin, 'cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
            '-I', str(build_native.NATIVE_DIR),
            str(build_native.NATIVE_DIR / 'pc_core.c'),
            str(dump_c),
            '-o', str(exe),
        ],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    c_bytes = subprocess.check_output([str(exe)])
    assert len(c_bytes) == 64
    assert c_bytes == initial_state_bytes(), 'Python initial_state_bytes() diverged from C pc_ctx_init()'

    # Shifting fixedarena.CODE_SLOTS['precapture'] must relink CP ELF at the new allocator VA.
    monkeypatch.setitem(fixedarena.CODE_SLOTS, 'precapture', (0x2000, 0x4000))
    compile_precapture.cache_clear()
    try:
        relinked = compile_precapture()
        expected_va, expected_cap = fixedarena.slot_code_va('precapture')
        assert expected_va == fixedlayout.CODE_START + 0x2000
        assert relinked['cp']['va'] == expected_va
        assert len(relinked['cp']['bytes']) <= expected_cap
        assert all(expected_va <= va < expected_va + len(relinked['cp']['bytes'])
                   for va in relinked['cp']['symbols'].values())
    finally:
        monkeypatch.undo()
        compile_precapture.cache_clear()


def _official_201_cache_dir():
    override = os.environ.get('A7C2_OFFICIAL_201_CACHE')
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / '.re-cache/official-2.01'


@pytest.fixture(scope='module')
def official_201_bundle(tmp_path_factory):
    """Extract real official 2.01 current programs, settings, resources, and WBI once per module."""
    cache = _official_201_cache_dir()
    fdat_path = cache / 'original.FDAT.bin'
    if not fdat_path.is_file():
        pytest.skip('Local official 2.01 FDAT cache not present')

    from desktopapp.worker import setup_runtime
    setup_runtime()
    from looktool.devicesession import modules
    from looktool.nameworker import filenames

    work = tmp_path_factory.mktemp('official-201')
    fdat_mod, _, ext2_mod, fat_mod = firmwarelocal.tools()
    current = {}
    with fdat_path.open('rb') as stream:
        fdat_mod.FdatHeader.unpack(stream)
        contents = fdat_mod.readFdat(stream)
        with tarfile.open(fileobj=contents.firmware, mode='r:') as archive:
            for role, member_name in firmwarelocal.IMAGE_NAMES.items():
                if role in ('usr', 'cp'):
                    with (work / f'{role}.img').open('wb') as dst:
                        dst.write(archive.extractfile(archive.getmember(member_name)).read())
            wbi_member = archive.getmember(firmwarewbi.IMAGE_NAME)
            # Read first 4 KiB header slice for fast WBI invalidation check without copying 267 MiB
            wbi_head = archive.extractfile(wbi_member).read(4096)
            for member in archive.getmembers():
                if member.isfile() and member.name.endswith('/CX89700_ALLLANG.bin'):
                    raw = archive.extractfile(member).read()
                    current['settings-ram.bin'] = current['settings-saved.bin'] = raw
                    break

    name_set = set(filenames())
    img_set = {f'image_{i:02d}_32_IPSX.uxc' for i in range(3)}
    for role, reader in (('usr', ext2_mod.readExt2), ('cp', fat_mod.readFat)):
        with (work / f'{role}.img').open('rb') as image:
            for entry in reader(image):
                if not stat.S_ISREG(entry.mode):
                    continue
                name = entry.path.lstrip('/')
                if name == 'lib/appFw.so':
                    current['appFw.so'] = firmwarelocal.stream_bytes(entry.contents)
                elif name == 'cpapp-b.bin':
                    current['cpapp-b.bin'] = firmwarelocal.stream_bytes(entry.contents)
                elif name.startswith('share/app/'):
                    base = name.rsplit('/', 1)[-1]
                    if base in name_set:
                        current['resources/' + base] = entry.contents.read()
                    if base in img_set:
                        current['images/' + base] = firmwarelocal.stream_bytes(entry.contents)

    source_records = modules()[1].backup_records(current['settings-ram.bin'])
    return dict(current=current, records=source_records, wbi_head=wbi_head)


def _write_tone_wav(path):
    rate = 24000
    frames = int(rate * 0.1)
    pcm = bytearray()
    for i in range(frames):
        sample = int(12000 * math.sin(2.0 * math.pi * 440.0 * i / rate))
        pcm.extend(struct.pack('<h', sample))
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(pcm))
    return path


@pytest.mark.parametrize('combo_name,extra_args', [
    ('standalone_precapture', dict(precapture=True, custom_looks=False, fl23=False, vertical=False, whitebalance=False, sound=False)),
    ('looks_fl23_precapture', dict(precapture=True, custom_looks=True, fl23=True, vertical=False, whitebalance=False, sound=False)),
    ('full_coexistence_wb_mech_sound', dict(precapture=True, custom_looks=True, fl23=True, vertical=True, whitebalance=True, sound=True)),
])
def test_real_official_201_production_compose_matrix(tmp_path, official_201_bundle, combo_name, extra_args):
    """Finding 4: Exercise production firmwarefeatures.compose(), fixedbankcode.inspect(), and WBI."""
    repo_root = Path(__file__).resolve().parents[2]
    portrait_dir = repo_root / 'src/desktopapp/assets/m4-602-portrait'
    if (extra_args['custom_looks'] or extra_args['vertical']) and not portrait_dir.is_dir():
        pytest.skip('External m4-602-portrait assets not present (run ./setup.sh)')

    shutter_src = str(repo_root / 'src/shutter_sound')
    if extra_args['sound'] and shutter_src not in sys.path:
        sys.path.insert(0, shutter_src)

    args = dict(workspace=str(tmp_path / combo_name), **extra_args)
    if extra_args['sound']:
        wav = _write_tone_wav(tmp_path / 'mech.wav')
        args['custom_sound'] = dict(source=str(wav), selection='mechanical')

    current = official_201_bundle['current']
    records = official_201_bundle['records']
    target, wanted, selected, resource_files, meta = firmwarefeatures.compose(current, records, args)

    assert len(target['appFw.so']) == len(current['appFw.so'])
    assert len(target['cpapp-b.bin']) == len(current['cpapp-b.bin'])
    assert meta['features']['precapture'] is True
    assert meta['precapture']['ap']['exact_inverse'] is True
    assert meta['precapture']['cp']['exact_inverse'] is True
    expected_code_va, expected_code_cap = fixedarena.slot_code_va('precapture')
    assert meta['precapture']['cp']['cp_code_va'] == expected_code_va
    assert meta['precapture']['cp']['cp_code_bytes'] <= expected_code_cap

    if extra_args['custom_looks']:
        fixedbankcode.inspect(target['cpapp-b.bin'])
        assert meta['fixed_look_storage']['exact_inverse'] is True
        assert meta['fixed_look_storage']['arena']['precapture']['va'] == expected_code_va
    else:
        assert meta['fixed_look_storage']['exact_inverse'] is True
        assert meta['fixed_look_storage']['arena']['precapture']['va'] == expected_code_va

    # Verify WBI single-byte invalidation and TAR audit pipeline (WBI2 -> WBI3 only).
    wbi_src = tmp_path / f'{combo_name}_wbi_orig.img'
    wbi_dst = tmp_path / f'{combo_name}_wbi_new.img'
    wbi_src.write_bytes(official_201_bundle['wbi_head'])
    wbi_report = firmwarewbi.invalidate_packaged_wbi(wbi_src, wbi_dst)
    assert wbi_report['source_magic'] == 'WBI2'
    assert wbi_report['output_magic'] == 'WBI3'
    assert wbi_report['changed_offsets'] == [3]
    assert wbi_report['all_other_bytes_preserved'] is True
    assert wbi_report['full_readback_verified'] is True

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode='w:') as writer:
        wbi_bytes = wbi_dst.read_bytes()
        info = tarfile.TarInfo(firmwarewbi.IMAGE_NAME)
        info.size = len(wbi_bytes)
        writer.addfile(info, io.BytesIO(wbi_bytes))
        sum_row = f"0,{wbi_report['output_crc32']},{len(wbi_bytes):x},0,0,0,0,0,0,0,dev/nflasha5\n".encode('ascii')
        sinfo = tarfile.TarInfo(firmwarewbi.SUM_NAME)
        sinfo.size = len(sum_row)
        writer.addfile(sinfo, io.BytesIO(sum_row))
    tar_buf.seek(0)
    with tarfile.open(fileobj=tar_buf, mode='r:') as reader:
        audit = firmwarewbi.audit_packaged_wbi(reader, wbi_src)
        assert audit['phase'] == 'R5_ONE_BYTE_RECIPE_AND_CRC_VERIFIED'
        assert audit['changed_offsets'] == [3]
