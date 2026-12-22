"""File-level ILCE-7CM2 2.01 AP and CP patcher for precapture over A7_FIXED.

All edits carry exact preimage guards and reversible inverse checks.
No full firmware images, WBI hibernation patches, or CP segment-header data
expansions are used.
"""
import struct

from keystone import KS_ARCH_ARM, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN, KS_MODE_THUMB, Ks

from .build_native import AP_CODE_BASE_VA, AP_CODE_MAX_BYTES

CP_BASE_VA = 0x00108000
AP_PT_LOAD0_ORIG_SIZE = 0x051A6CFF

# Initial 64-byte pc_ctx_t placed at A7_FIXED STATE_START (0x02880000) during
# single-core early CP boot: magic='CPB1', ready=1, default 500ms window,
# active_enabled=0 (disabled until AP menu enables it in still mode).
PC_CTX_MAGIC = 0x43504231
PC_TRIGGER_DEFAULT_MASK = 0x10
PC_DEFAULT_WINDOW_MS = 500

# Exact AP (appFw.so) availability-gate instructions -> mov w20, wzr (0x2a1f03f4).
AP_GATE_EDITS = (
    (0x01BCFC34, bytes.fromhex('14504039'), bytes.fromhex('f4031f2a')),
    (0x01BCFC6C, bytes.fromhex('14584039'), bytes.fromhex('f4031f2a')),
    (0x01BCFCA4, bytes.fromhex('14544039'), bytes.fromhex('f4031f2a')),
)

# Exact AP menu-visibility flags in appFw.so .data (0x00 -> 0x01).
AP_DATA_FLAGS = (
    (0x059D4146, b'\x00', b'\x01'),
    (0x05A40EF2, b'\x00', b'\x01'),
    (0x05A40FAA, b'\x00', b'\x01'),
    (0x05A7895C, b'\x00', b'\x01'),
)

# Exact AP branch hooks (file_offset == VA inside PT_LOAD #0).
AP_BRANCH_HOOKS = (
    (0x0338DB78, bytes.fromhex('ff4321d1'), 'bridge_exit_still'),
    (0x0352D564, bytes.fromhex('3f0000b9'), 'bridge_setting'),
    (0x0352D56C, bytes.fromhex('3f0000b9'), 'bridge_shooting'),
)

# Exact CP (cpapp-b.bin) Thumb-2 branch hooks: (file_offset, preimage, kind, symbol, extra_nops).
# Each hook branches to its 8-byte veneer in PRECAPTURE_VENEER_START..PRECAPTURE_VENEER_END.
CP_BRANCH_HOOKS = (
    (0x0350AC4, bytes.fromhex('8bf201f1'), 'bl', 'pair_mark', 0),
    (0x0350E7C, bytes.fromhex('16b14ff00008'), 'b.w', 'pair_fallback', 1),
    (0x0350EE2, bytes.fromhex('8af2f2f6'), 'bl', 'pair_stop_bypass', 0),
    (0x036D01A, bytes.fromhex('9cf213f6'), 'bl', 'cp_release_clear', 0),
    (0x0372140, bytes.fromhex('97f2dcb6'), 'b.w', 'cp_worker_done', 0),
    (0x0379B52, bytes.fromhex('15f09dbc'), 'b.w', 'cp_prequeue_prepare', 0),
    (0x0379B66, bytes.fromhex('95f230b6'), 'b.w', 'cp_prequeue_no_alias', 0),
    (0x0379B76, bytes.fromhex('94f2c1b1'), 'b.w', 'cp_prequeue_finish', 0),
    (0x03AD1D0, bytes.fromhex('43f2a436c0f2a516'), 'b.w', 'cp_event_entry', 2),
    (0x03AD55A, bytes.fromhex('90f8f100'), 'bl', 'cp_stop_f1', 0),
    (0x03AD5B4, bytes.fromhex('6df2a3f3'), 'bl', 'cp_event_done', 0),
    (0x09DA3DA, bytes.fromhex('01f076fc'), 'bl', 'pair_stop_normal', 0),
    (0x0A0189C, bytes.fromhex('e8f6eee6'), 'b.w', 'cp_pool_allocate_clear', 0),
    (0x0A09B78, bytes.fromhex('68f526b2'), 'b.w', 'cp_frame_epoch', 0),
    (0x0A09D32, bytes.fromhex('c16951b1'), 'b.w', 'cp_time_config', 0),
    (0x0A09F46, bytes.fromhex('68f5d9b1'), 'b.w', 'raw_pressure_owner', 0),
    (0x0A0DEA0, bytes.fromhex('d0b502af'), 'b.w', 'cp_capture_done_token', 0),
    (0x0A0F422, bytes.fromhex('f0b503af'), 'b.w', 'precache_exposure_filter', 0),
    (0x036D11C, bytes.fromhex('d6f85801'), 'b.w', 'cp_capmode_fold', 0),
    (0x03983E4, bytes.fromhex('4cf61c60'), 'b.w', 'cp_lo_interval', 0),
    (0x0398436, bytes.fromhex('4ff2e850'), 'b.w', 'cp_lo_interval_alt', 0),
)

# Exact CP 32-bit Thumb function-pointer table entries (jump directly into A7_FIXED, no veneer).
CP_TABLE_POINTERS = (
    (0x0D6FB5C, 0x004B57B1, 'cp_busy_reject'),
    (0x0FF4670, 0x008DAA9D, 'cp_setting'),
    (0x0FF4684, 0x008DAAA1, 'cp_fastoff'),
)

THUMB_NOP = bytes.fromhex('00bf')

# Stock CP shutter-sound pre-buffer mute guard at VA 0x0049B54E..0x0049B562
# (file offset 0x39354E..0x393562):
#   movw r0,#0x66e8; ldr r0,[r4,r0]; cmp r0,#2; bne +8;
#   movw r0,#0x66ec; ldr r0,[r4,r0]; adds r0,#1; beq 0x0049B60E
CP_PREBUFFER_MUTE_GUARD_OFFSET = 0x39354E
CP_PREBUFFER_MUTE_GUARD_BYTES = bytes.fromhex('46f2e8602058022804d146f2ec602058013055d0')


def verify_sound_mute_guard(cp_bytes):
    """Fail-fast check that stock CP pre-buffer shutter-sound mute guard is intact."""
    end = CP_PREBUFFER_MUTE_GUARD_OFFSET + len(CP_PREBUFFER_MUTE_GUARD_BYTES)
    if len(cp_bytes) < end:
        raise ValueError('CP image truncated before pre-buffer shutter-sound mute guard')
    actual = bytes(cp_bytes[CP_PREBUFFER_MUTE_GUARD_OFFSET:end])
    if actual != CP_PREBUFFER_MUTE_GUARD_BYTES:
        raise ValueError(
            f'Stock CP pre-buffer shutter-sound mute guard altered at {hex(CP_PREBUFFER_MUTE_GUARD_OFFSET)}: '
            f'got {actual.hex()}, expected {CP_PREBUFFER_MUTE_GUARD_BYTES.hex()}'
        )


def initial_state_bytes():
    """Return the exact 64-byte initial pc_ctx_t copied to A7_FIXED STATE_START at boot."""
    return struct.pack(
        '<16I',
        PC_CTX_MAGIC,            # magic
        1,                       # ready
        0,                       # pending (IDLE)
        0,                       # generation
        0,                       # seq
        0,                       # route
        0,                       # pid
        PC_TRIGGER_DEFAULT_MASK, # staged_trigger
        PC_DEFAULT_WINDOW_MS,    # staged_ms (500ms)
        0,                       # target_enabled
        0,                       # target_trigger
        0,                       # target_ms
        0,                       # active_enabled (disabled at boot)
        PC_TRIGGER_DEFAULT_MASK, # active_trigger
        PC_DEFAULT_WINDOW_MS,    # active_ms (500ms)
        0,                       # error
    )


def _asm_arm64(line, addr):
    ks = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN)
    raw = bytes(ks.asm(line, addr=addr)[0])
    if len(raw) != 4:
        raise ValueError(f'Unexpected ARM64 instruction length at {hex(addr)}: {len(raw)}')
    return raw


def _asm_thumb(line, addr):
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    raw = bytes(ks.asm(line, addr=addr)[0])
    if len(raw) != 4:
        raise ValueError(f'Unexpected Thumb-2 instruction length at {hex(addr)}: {len(raw)}')
    return raw


def _checked_patch(buf, offset, expected, replacement, label):
    if offset < 0 or offset + len(expected) > len(buf) or len(expected) != len(replacement):
        raise ValueError(f'Invalid precapture patch span for {label} at {hex(offset)}')
    actual = bytes(buf[offset:offset + len(expected)])
    if actual != expected:
        raise ValueError(f'Precapture preimage mismatch for {label} at {hex(offset)}: got {actual.hex()}, expected {expected.hex()}')
    buf[offset:offset + len(replacement)] = replacement
    return dict(label=label, offset=offset, before_hex=expected.hex(), after_hex=replacement.hex())


def apply_ap(ap_bytes, compiled_ap):
    """Apply precapture bridge and menu gates to appFw.so with exact inverse verification."""
    source = bytes(ap_bytes)
    payload = bytes(compiled_ap['bytes'])
    symbols = compiled_ap['symbols']
    if len(payload) > AP_CODE_MAX_BYTES:
        raise ValueError(f'AP precapture payload ({len(payload)} B) exceeds RX tail ({AP_CODE_MAX_BYTES} B)')
    aligned_end = (AP_CODE_BASE_VA + len(payload) + 7) & ~7
    if aligned_end > AP_CODE_BASE_VA + AP_CODE_MAX_BYTES:
        raise ValueError('Aligned AP precapture payload exceeds PT_LOAD #0 padding')

    out = bytearray(source)
    windows = []
    # Extend PT_LOAD #0 p_filesz (0x60) and p_memsz (0x68) cleanly over the RX tail payload.
    orig_qword = struct.pack('<Q', AP_PT_LOAD0_ORIG_SIZE)
    new_qword = struct.pack('<Q', aligned_end)
    windows.append(_checked_patch(out, 0x60, orig_qword, new_qword, 'pt_load0_filesz'))
    windows.append(_checked_patch(out, 0x68, orig_qword, new_qword, 'pt_load0_memsz'))

    for off, before, after in AP_GATE_EDITS:
        windows.append(_checked_patch(out, off, before, after, f'ap_gate_{hex(off)}'))
    for off, before, after in AP_DATA_FLAGS:
        windows.append(_checked_patch(out, off, before, after, f'ap_flag_{hex(off)}'))
    for off, before, sym in AP_BRANCH_HOOKS:
        insn = _asm_arm64(f'b 0x{symbols[sym]:x}', off)
        windows.append(_checked_patch(out, off, before, insn, f'ap_hook_{sym}'))

    windows.append(_checked_patch(out, AP_CODE_BASE_VA, bytes(len(payload)), payload, 'ap_bridge_payload'))

    restored = bytearray(out)
    for w in reversed(windows):
        b = bytes.fromhex(w['before_hex'])
        restored[w['offset']:w['offset'] + len(b)] = b
    if bytes(restored) != source or len(out) != len(source):
        raise ValueError('AP precapture patch failed exact inverse check')
    return bytes(out), dict(
        ap_code_va=AP_CODE_BASE_VA,
        ap_code_bytes=len(payload),
        pt_load0_end=aligned_end,
        symbols=dict(symbols),
        windows=windows,
        exact_inverse=True,
    )


def apply_cp(cp_bytes, compiled_cp):
    """Apply CP precapture hook sites and low-address A7_FIXED veneers to cpapp-b.bin.

    Note: The compiled CP code itself (at 0x02701000) and initial_state_bytes()
    (at 0x02880000) are installed by the shared A7_FIXED region builder
    (`fixedruntime.prepare_source` or `fixedruntime.prepare_standalone_fixed`).
    """
    from looktool import fixedarena

    source = bytes(cp_bytes)
    symbols = compiled_cp['symbols']
    veneer_targets = [(sym, symbols[sym]) for _, _, _, sym, _ in CP_BRANCH_HOOKS]
    veneer_base, veneer_blob, veneer_map = fixedarena.compose_veneers(veneer_targets)
    veneer_file_off = veneer_base - CP_BASE_VA

    out = bytearray(source)
    windows = []

    # Low veneer slot may currently hold zeros (standalone) or Thumb NOPs (after fixedbankcode).
    cur_veneer_slot = bytes(out[veneer_file_off:veneer_file_off + len(veneer_blob)])
    if cur_veneer_slot not in (bytes(len(veneer_blob)), THUMB_NOP * (len(veneer_blob) // 2)):
        raise ValueError('CP precapture veneer slot is unexpectedly occupied at ' + hex(veneer_base))
    windows.append(_checked_patch(out, veneer_file_off, cur_veneer_slot, veneer_blob, 'cp_precapture_veneers'))

    for off, preimage, kind, sym, extra_nops in CP_BRANCH_HOOKS:
        va = CP_BASE_VA + off
        target_va = veneer_map[sym]
        replacement = _asm_thumb(f'{kind} 0x{target_va:x}', va) + THUMB_NOP * extra_nops
        windows.append(_checked_patch(out, off, preimage, replacement, f'cp_hook_{sym}'))

    for off, orig_ptr, sym in CP_TABLE_POINTERS:
        before = struct.pack('<I', orig_ptr)
        after = struct.pack('<I', symbols[sym] | 1)
        windows.append(_checked_patch(out, off, before, after, f'cp_table_{sym}'))

    restored = bytearray(out)
    for w in reversed(windows):
        b = bytes.fromhex(w['before_hex'])
        restored[w['offset']:w['offset'] + len(b)] = b
    if bytes(restored) != source or len(out) != len(source):
        raise ValueError('CP precapture patch failed exact inverse check')
    return bytes(out), dict(
        cp_code_va=compiled_cp['va'],
        cp_code_bytes=len(compiled_cp['bytes']),
        veneer_base=veneer_base,
        veneer_bytes=len(veneer_blob),
        veneers=veneer_map,
        symbols=dict(symbols),
        windows=windows,
        exact_inverse=True,
    )
