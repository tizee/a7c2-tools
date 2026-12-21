"""Shared A7_FIXED CP code, state, and low-address veneer allocator.

Centralizes fixed CP memory ownership so custom_looks and precapture can be
composed together or independently without touching CP data segment headers
or overlapping low-address text windows.
"""
import struct

from .fixedlayout import CODE_START, DATA_START, REGION_END, REGION_START, STATE_START
from .fixedregion import BASE, SOURCE_CODE_END, SOURCE_CODE_START

# Fixed RX code arena slots inside CODE_START (0x02700000), backed by cp[0xA400..0x20000].
CODE_SLOTS = {
    'fixed_looks': (0x0000, 0x1000),
    'precapture': (0x1000, 0x4000),
}

# Fixed RW/XN runtime state slots inside STATE_START (0x02880000), zeroed at CP boot.
STATE_SLOTS = {
    'precapture': (0x0000, 0x2000),
}

# Low-address Thumb-2 veneer slice inside retained CP text (0x00C2F590..0x00C2FF0E).
# fixedbankcode places consumer veneers at 0x00C2F590..0x00C2F5D8 and
# PROFILE_CHANGE_VENEER at 0x00C2FEF0; 0x00C2FD00..0x00C2FEE0 (480 B) is reserved
# for precapture's 8-byte absolute-jump veneers.
PRECAPTURE_VENEER_START = 0x00C2FD00
PRECAPTURE_VENEER_END = 0x00C2FEE0
VENEER_BYTES = 8
THUMB_LDR_PC_IMM0 = bytes.fromhex('dff800f0')
THUMB_NOP = bytes.fromhex('00bf')

STOCK_TEXT_LEN = 0xB07490
RETAINED_TEXT_LEN = 0xB07FB0
TEXT_BASE_VA = 0x00128000


def slot_code_va(name):
    if name not in CODE_SLOTS:
        raise ValueError('Unknown A7_FIXED code slot: ' + str(name))
    offset, capacity = CODE_SLOTS[name]
    return CODE_START + offset, capacity


def slot_state_va(name):
    if name not in STATE_SLOTS:
        raise ValueError('Unknown A7_FIXED state slot: ' + str(name))
    offset, capacity = STATE_SLOTS[name]
    return STATE_START + offset, capacity


def compose_code(blobs):
    """Pack declared feature code blobs into a single A7_FIXED code image."""
    if not blobs:
        raise ValueError('At least one A7_FIXED code blob is required')
    max_bytes = SOURCE_CODE_END - SOURCE_CODE_START
    used = []
    total_end = 0
    for name, raw in blobs.items():
        if name not in CODE_SLOTS:
            raise ValueError('Unknown A7_FIXED code slot: ' + str(name))
        data = bytes(raw)
        offset, capacity = CODE_SLOTS[name]
        if not data or len(data) > capacity:
            raise ValueError(f'A7_FIXED code blob {name} size {len(data)} exceeds capacity {capacity}')
        if offset & 3:
            raise ValueError(f'A7_FIXED code slot {name} is not 4-byte aligned')
        used.append((offset, offset + len(data), name))
        total_end = max(total_end, (offset + len(data) + 3) & ~3)
    used.sort()
    for (a0, a1, n0), (b0, b1, n1) in zip(used, used[1:]):
        if a1 > b0:
            raise ValueError(f'A7_FIXED code slots overlap: {n0} and {n1}')
    if total_end > max_bytes:
        raise ValueError(f'Combined A7_FIXED code ({total_end} B) exceeds source window ({max_bytes} B)')
    image = bytearray(total_end)
    meta = {}
    for name, raw in blobs.items():
        offset, capacity = CODE_SLOTS[name]
        data = bytes(raw)
        image[offset:offset + len(data)] = data
        meta[name] = dict(va=CODE_START + offset, offset=offset, bytes=len(data), capacity=capacity)
    return bytes(image), meta


def make_veneer(target_va):
    """Build an 8-byte Thumb-2 register/LR-preserving absolute jump to Thumb target_va."""
    if not (CODE_START <= target_va < STATE_START):
        raise ValueError('Veneer target outside A7_FIXED RX code range: ' + hex(target_va))
    return THUMB_LDR_PC_IMM0 + struct.pack('<I', target_va | 1)


def is_valid_veneer_slice(raw):
    """Check that every 8-byte slot in a veneer window is either NOPs or an A7_FIXED RX jump."""
    if len(raw) % VENEER_BYTES != 0:
        return False
    for off in range(0, len(raw), VENEER_BYTES):
        chunk = raw[off:off + VENEER_BYTES]
        if chunk == THUMB_NOP * 4:
            continue
        if chunk[:4] != THUMB_LDR_PC_IMM0:
            return False
        target = struct.unpack_from('<I', chunk, 4)[0]
        if not (target & 1):
            return False
        va = target & ~1
        if not (CODE_START <= va < STATE_START):
            return False
    return True


def compose_veneers(targets):
    """Lay out 8-byte Thumb-2 veneers in PRECAPTURE_VENEER_START..PRECAPTURE_VENEER_END."""
    capacity = (PRECAPTURE_VENEER_END - PRECAPTURE_VENEER_START) // VENEER_BYTES
    if len(targets) > capacity:
        raise ValueError(f'Precapture veneers ({len(targets)}) exceed capacity ({capacity})')
    buf = bytearray()
    addresses = {}
    for name, target_va in targets:
        if name in addresses:
            raise ValueError('Duplicate veneer name: ' + name)
        va = PRECAPTURE_VENEER_START + len(buf)
        buf.extend(make_veneer(target_va))
        addresses[name] = va
    return PRECAPTURE_VENEER_START, bytes(buf), addresses


def ensure_retained_text(cp):
    """Expand stock CP text header to RETAINED_TEXT_LEN when no look runtime expanded it yet."""
    text_fields = struct.unpack_from('<3I', cp, 0x20124)
    if text_fields == (0, RETAINED_TEXT_LEN, TEXT_BASE_VA):
        return cp, []
    if text_fields != (0, STOCK_TEXT_LEN, TEXT_BASE_VA):
        raise ValueError('Unexpected CP text segment header: ' + repr(text_fields))
    out = bytearray(cp)
    before = cp[0x20128:0x2012C]
    after = struct.pack('<I', RETAINED_TEXT_LEN)
    out[0x20128:0x2012C] = after
    return bytes(out), [dict(offset=0x20128, before_hex=before.hex(), after_hex=after.hex())]
