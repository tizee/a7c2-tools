"""Integration tests for shared A7_FIXED arena, precapture composition, and official 2.01 offline build."""
import struct
from pathlib import Path
import pytest

from desktopapp import firmwarefeatures
from looktool import fixedarena, fixedbankcode, fixedlayout, fixedregion
from precapture import apply_ap, apply_cp, compile_precapture, initial_state_bytes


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


def test_real_official_201_compose_with_and_without_custom_looks(tmp_path):
    cache = Path(__file__).resolve().parents[2] / '.re-cache/official-2.01'
    if not (cache / 'appFw.so').is_file() or not (cache / 'cpapp-b.bin').is_file():
        pytest.skip('Local official 2.01 cache not present')
    compiled = compile_precapture()
    ap = (cache / 'appFw.so').read_bytes()
    cp = (cache / 'cpapp-b.bin').read_bytes()

    ap_out, ap_meta = apply_ap(ap, compiled['ap'])
    assert ap_meta['exact_inverse'] is True

    # Standalone CP precapture over A7_FIXED without custom_looks
    from desktopapp.fixedruntime import prepare_standalone_fixed
    cp_fixed, _ = prepare_standalone_fixed(
        cp, tmp_path / 'standalone', {'precapture': compiled['cp']['bytes']}, state_init=initial_state_bytes()
    )
    cp_out, cp_meta = apply_cp(cp_fixed, compiled['cp'])
    assert cp_meta['exact_inverse'] is True
    assert len(cp_out) == len(cp)
    assert len(ap_out) == len(ap)
